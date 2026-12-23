"""PDFApps – pdf_io: low-level atomic PDF write helpers.

Extracted from :class:`app.base.BasePage` (R3) so the same safe-write
logic is shared by BOTH the tool pages (via
``BasePage._atomic_pdf_write``) and the visual editor
(``TabEditar._run``) WITHOUT either side re-implementing the tempfile +
``os.replace`` dance, the same-source guard, or the PyMuPDF/pypdf writer
dispatch.

This module is deliberately pure and low-level: it imports only stdlib
at load time (``app.i18n`` is imported lazily inside the one function
that needs a translated message). It pulls in no Qt and no other app
module, so it sits at the bottom of the dependency graph and is safe to
import from ``app.base`` and ``app.editor.tab`` alike with no import
cycle.
"""

import contextlib
import os
import sys
import tempfile
from typing import Callable, Iterable, TypeGuard

__all__ = ["atomic_pdf_write", "check_not_same_path",
           "delete_pipeline_results", "in_pipeline_folder",
           "is_file_in_use_error", "is_inside", "is_same_file",
           "is_unwritable_folder_error", "make_pipeline_folder",
           "remove_pipeline_result", "resolves_to_any"]

# How a tool page's pipeline temp folder is named, and how
# in_pipeline_folder knows one.
_PIPELINE_FOLDER_PREFIX = "pdfapps_"

# Destination -> temporary file of each atomic_pdf_write under way.
# delete_pipeline_results needs its name: nothing else tells it from a file
# the user saved in the same folder.
_being_written: dict[str, str] = {}


def _same_by_path(a: str, b: str) -> bool:
    return (os.path.normcase(os.path.realpath(a))
            == os.path.normcase(os.path.realpath(b)))


def is_same_file(a: str, b: str) -> bool:
    """Are ``a`` and ``b`` the same file, also through another hard link?

    False when either does not exist. ``os.path.samefile`` compares only
    ``st_ino`` and ``st_dev``; a file system with no file id reports 0
    there (on Windows, some virtual and network drives), and then every
    file on it would be the same file, so only the paths can tell.
    """
    try:
        sa, sb = os.stat(a), os.stat(b)
    except OSError:
        return False
    if 0 in (sa.st_ino, sa.st_dev, sb.st_ino, sb.st_dev):
        return _same_by_path(a, b)
    return os.path.samestat(sa, sb)


def resolves_to_any(dst: str,
                    sources: "Iterable[str] | None" = None) -> bool:
    """Would writing ``dst`` replace one of ``sources``?

    :func:`is_same_file` catches what ``realpath`` cannot: another hard
    link to the same file.
    """
    try:
        dst_real = os.path.realpath(dst)
    except OSError:
        return False
    for src in (sources or ()):
        if not src:
            continue
        try:
            if os.path.realpath(src) == dst_real or is_same_file(src, dst):
                return True
        except OSError:
            continue
    return False


def check_not_same_path(dst: str,
                        sources: "Iterable[str] | None" = None) -> None:
    """Raise RuntimeError if ``dst`` resolves to any of ``sources``
    (:func:`resolves_to_any`).

    Shared invariant for every tool that takes a PDF in and writes
    a result back to disk: if the user picks the same path for
    input and output, opening the output for writing truncates the
    input before the writer's lazy stream reads complete and we
    get silent dataloss + corrupted output.
    """
    from app.i18n import t
    if resolves_to_any(dst, sources):
        raise RuntimeError(t("tool.err.same_source_output"))


# ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION.
# Measured on Windows 11 with PyMuPDF 1.28.2 holding the file open:
# os.replace onto it fails with 5 and os.unlink with 32; os.replace onto a
# read-only file fails with 5 too. Python maps all three to PermissionError.
_WIN_FILE_IN_USE = frozenset({5, 32, 33})
# ERROR_USER_MAPPED_FILE: measured, shutil.copy2 onto a file another
# handle has memory-mapped fails with it as an OSError (errno 22), with
# no file name. Only an existing, open file can be mapped.
_WIN_USER_MAPPED_FILE = 1224


def is_file_in_use_error(exc: BaseException,
                         platform: "str | None" = None) -> TypeGuard[OSError]:
    """Did Windows refuse to let us read or write an existing file, because
    a program holds it open (the viewer included) or it is read-only?

    The file named is ``filename2`` for ``os.replace`` (its destination),
    ``filename`` otherwise. One that does not exist, such as a temp file
    in a folder that cannot be written, is another problem, which closing
    a file would not solve.
    """
    if platform is None:
        platform = sys.platform
    if platform != "win32" or not isinstance(exc, OSError):
        return False
    winerror = getattr(exc, "winerror", None)
    if winerror == _WIN_USER_MAPPED_FILE:
        return True
    if not isinstance(exc, PermissionError):
        return False
    if winerror is not None and winerror not in _WIN_FILE_IN_USE:
        return False
    target = exc.filename2 or exc.filename
    if not isinstance(target, (str, os.PathLike)):
        return False
    return os.path.isfile(target)


def is_unwritable_folder_error(exc: BaseException) -> TypeGuard[PermissionError]:
    """Did a folder that exists refuse a new file in it?

    What ``tempfile.mkstemp`` raises in a folder the user may not create
    files in: a PermissionError naming the temp file it could not create,
    which does not exist, inside a folder that does. A refused
    ``os.replace`` names its destination in ``filename2``, and an existing
    file named alone is a file refused, not the folder: both are another
    problem. The same on every platform (a POSIX folder with no write bit
    gives it too).
    """
    if not isinstance(exc, PermissionError) or exc.filename2 is not None:
        return False
    target = exc.filename
    # A file descriptor, or no name at all: no folder to speak of.
    if not isinstance(target, (str, os.PathLike)):
        return False
    if os.path.lexists(target):
        return False
    return os.path.isdir(os.path.dirname(os.path.abspath(target)))


def atomic_pdf_write(writer, dst: str, *,
                     sources: "Iterable[str] | None" = None,
                     save_opts: "dict | None" = None,
                     close_writer: bool = False,
                     # Unquoted: CodeQL does not count a quoted keyword-only
                     # annotation as a use of the import (py/unused-import).
                     verify: Callable[[str], object] | None = None) -> None:
    """Write a PdfWriter (pypdf) or pymupdf.Document to ``dst`` atomically.

    Two defensive layers fix the silent dataloss bug where opening
    ``open(dst, "wb")`` truncates the input file BEFORE the writer's
    lazy stream reads complete (PdfWriter holds references into
    the PdfReader; same applies to pymupdf.Document.save() with
    incremental flags).

    1. Reject up-front if ``dst`` resolves to any path in
       ``sources`` (via ``os.path.realpath``, or is another hard link to
       one, see :func:`check_not_same_path`). This catches the
       "user picked the same path for input and output" case which
       was producing corrupt output + losing the original.

    2. Write to a same-directory tempfile and atomically rename to
       ``dst`` via :func:`os.replace` (works on POSIX and Windows).

    ``writer`` may be a pypdf ``PdfWriter`` (uses ``writer.write(fh)``)
    or a PyMuPDF ``pymupdf.Document`` (uses ``writer.save(tmp)``).
    Anything else with a ``.write(fh)`` method is accepted.

    ``close_writer`` closes the writer AFTER a successful save but
    BEFORE ``os.replace``. The visual editor needs this: it opens the
    document from the SAME file it may be overwriting, so on Windows
    the handle must be released before the rename or ``os.replace``
    fails with a sharing violation. The tool pages leave the writer
    open (default ``False``) — they never save back onto the input
    handle, and some reuse the writer/doc after the call.

    ``verify``, when given, is called with the temporary file's path
    after the save (and after ``close_writer``) and BEFORE ``os.replace``:
    the order is save, close, verify, replace. Whatever it raises is
    raised from here, after the temporary file is deleted, so ``dst`` is
    never touched by a write that did not verify. A ``verify`` that opens
    the file must close it before returning, or ``os.replace`` fails on
    Windows. With ``verify=None`` the behaviour is unchanged.

    Raises :class:`RuntimeError` with a translated message when the
    same-source check fails; the caller's existing ``show_error``
    path surfaces it as a friendly dialog.
    """
    check_not_same_path(dst, sources)

    dst_dir = os.path.dirname(dst) or os.getcwd()
    # mkstemp returns an OS-level fd; close via os.fdopen so the
    # writer can stream into it. Same-volume placement guarantees
    # os.replace() stays atomic.
    fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=dst_dir)
    _being_written[dst] = tmp
    # Detect pymupdf.Document via its module to avoid importing PyMuPDF
    # here (this module is imported by every page through BasePage).
    # Document reports module="pymupdf" on every PyMuPDF from 1.24.3,
    # the first release where ``import pymupdf`` exists, even when
    # reached through the deprecated ``fitz`` alias, which re-exports the
    # same class; only releases from before the package rename said
    # "fitz". The floor in requirements.txt is not a guarantee here:
    # distribution channels ship older builds (Fedora 44 shipped 1.27.1).
    writer_mod = type(writer).__module__
    is_pymupdf_doc = writer_mod.startswith("pymupdf") and hasattr(writer, "save")
    try:
        if is_pymupdf_doc:
            # pymupdf.Document.save(path, ...) accepts a filesystem
            # path and writes through cleanly. We close the fd
            # we opened first so save() can take exclusive access.
            os.close(fd)
            writer.save(tmp, **(save_opts or {}))
        else:
            # pypdf.PdfWriter (and anything else with .write(fh))
            # streams into the open file handle.
            with os.fdopen(fd, "wb") as fh:
                writer.write(fh)
        # Release the writer's file lock (if any) before the rename —
        # see the ``close_writer`` note in the docstring. Placed
        # between save and replace to preserve the editor's original
        # save→close→replace ordering exactly.
        if close_writer:
            writer.close()
        if verify is not None:
            verify(tmp)
        os.replace(tmp, dst)
    except Exception:
        with contextlib.suppress(Exception):
            if os.path.exists(tmp):
                os.unlink(tmp)
        raise
    finally:
        _being_written.pop(dst, None)


def _without_long_prefix(key: str) -> str:
    r"""``key``, a path already through ``normcase``, without Windows'
    long-path prefix: ``\\?\c:\x`` is ``c:\x``, ``\\?\unc\host\share\x``
    is ``\\host\share\x``. Text only, for comparing: ``realpath`` keeps
    the prefix on a path given with it (a tab opened by such a path
    shows it that way), and the same file named both ways then compares
    unequal."""
    if key.startswith("\\\\?\\unc\\"):
        return "\\\\" + key[8:]
    if key.startswith("\\\\?\\"):
        return key[4:]
    return key


def _path_key(path: str) -> str:
    return _without_long_prefix(os.path.normcase(os.path.realpath(path)))


def is_inside(path: str, folder: str) -> bool:
    """Is ``path`` below ``folder``, links and spelling aside? Neither has
    to exist."""
    return _path_key(path).startswith(_path_key(folder).rstrip(os.sep) + os.sep)


def make_pipeline_folder() -> str:
    """A new temp folder for a tool page's pipeline results."""
    return tempfile.mkdtemp(prefix=_PIPELINE_FOLDER_PREFIX)


def in_pipeline_folder(path: str) -> bool:
    """Is ``path`` (which need not exist) inside a pipeline temp folder?

    Told by the folder's place and name, not by the folders the tool
    pages hold now, so one a page has already let go of still counts.
    Good for deciding whether to ask, not what to delete: other temp
    folders of the app's, or of the user's, may carry the same prefix.
    """
    if not path:
        return False
    try:
        root = _path_key(tempfile.gettempdir()).rstrip(os.sep) + os.sep
        key = _path_key(path)
    except (OSError, ValueError):
        return False
    if not key.startswith(root):
        return False
    folder, sep, _rest = key[len(root):].partition(os.sep)
    return bool(sep) and folder.startswith(_PIPELINE_FOLDER_PREFIX)


def remove_pipeline_result(path: str,
                           pipeline_dirs: "Iterable[str | None]",
                           keep: "Iterable[str | None]" = ()) -> bool:
    r"""Delete a pipeline result no tab will show, and the folder of its own
    it sits in. True once both are gone; False, with nothing deleted, when
    that folder is not one to delete. A delete refused half way (a file
    in use) also gives False, and what went before it stays gone.

    ``BasePage._make_pipeline_temp`` makes each result a folder directly
    inside the page's pipeline temp folder. Only such a folder goes: its
    resolved path (``realpath``, so a link or a ``..`` is followed first)
    is a direct child of one of ``pipeline_dirs``, also resolved; none of
    ``keep`` (the files the tabs still show) resolves into it; and it
    holds nothing but the result. A path anywhere else, a pipeline folder
    itself and a folder deeper down are left alone. On Windows the paths
    compare without the long-path prefix (``\\?\``, ``\\?\UNC\``).
    """
    name = os.path.basename(path or "")
    if not name:
        return False
    try:
        folder = os.path.realpath(os.path.dirname(os.path.abspath(path)))
        roots = {_path_key(d) for d in pipeline_dirs if d}
        kept = [_path_key(k) for k in keep if k]
        entries = os.listdir(folder)
    except (OSError, ValueError):
        return False
    key = _without_long_prefix(os.path.normcase(folder))
    if key in roots or os.path.dirname(key) not in roots:
        return False
    if any(k == key or k.startswith(key + os.sep) for k in kept):
        return False
    if any(os.path.normcase(e) != os.path.normcase(name) for e in entries):
        return False
    try:
        for entry in entries:
            os.remove(os.path.join(folder, entry))
        os.rmdir(folder)
    except OSError:
        return False
    return True


def delete_pipeline_results(folder: str, results: "Iterable[str]") -> bool:
    """Delete ``results``, files a tool page made in its pipeline temp folder
    ``folder``, then the folder of its own each one sat in, and ``folder``.
    False while any of that is left, to try again later.

    Nothing else is deleted. A file the user saved in there, next to a
    result, stays with the folders above it, and the answer is then True:
    nothing known to be the app's is left. The copy Compress makes next to
    its result on Windows (``_compress_pdf_in``) is not known here, and
    counts as the user's. A result counts only with its folder directly
    inside ``folder``, links followed first (as in
    ``remove_pipeline_result``).

    One that ``atomic_pdf_write`` is still writing goes too, its temporary
    file and all, and that write then fails: only for the end of the app.
    Windows refuses while the file is open, and the answer is False.
    """
    root = _path_key(folder)
    made = [p for p in results
            if os.path.dirname(_path_key(os.path.dirname(p))) == root]
    made += [tmp for tmp in map(_being_written.get, made) if tmp]
    for path in made:
        with contextlib.suppress(OSError):
            os.remove(path)
        with contextlib.suppress(OSError):
            os.rmdir(os.path.dirname(path))
    with contextlib.suppress(OSError):
        os.rmdir(folder)
    if not os.path.lexists(folder):
        return True
    if any(os.path.lexists(p) for p in made):
        return False
    return any(files for _path, _dirs, files in os.walk(folder))
