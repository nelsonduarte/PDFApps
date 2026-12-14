"""PDFApps – pdf_ops.rotate: rotate pages without rewriting the PDF.

Pure: no Qt, no ``app.utils`` and no translation. ``pymupdf`` is imported
inside the functions that use it, as everywhere in ``app``, so importing
this module stays cheap. There is no ``report`` / ``should_cancel``: a
rotation is a copy, one save and a reopening, each a single call into the
standard library or MuPDF that can neither report progress nor stop
half-way. Each reads or writes the whole file, so the time grows with it:
up to a few seconds for a hundred megabytes or ten thousand pages,
measured on Windows. The time of a look for a signature does not grow
with the file: it stops at 100 000 field references or 8 000 000
characters read (:func:`_has_signature`). The worst field tree measured
took 3.5 s a look on Windows with little else running. A rotation makes
up to three looks, two in :func:`_has_signature` when MuPDF repairs the
file during the first and one more before a whole write: the worst
measured took 10.3 s to rotate, on the same machine. A busy machine
takes more. The memory of a look can grow past what the budget
suggests: an object is read whole before it counts (see
:data:`_MAX_READ`). A caller with a window runs it off the GUI thread.

The order of :func:`rotate_pages` is what keeps the files safe:

1. ``dst`` is refused if it is ``src``, also through another hard link
   (:func:`app.pdf_io.resolves_to_any`);
2. ``src`` is copied to a temporary file in ``dst``'s folder, and only that
   copy is ever opened for writing: neither ``src`` nor ``dst`` is;
3. the copy is authenticated, each page to rotate gets
   ``(rotation + angle) % 360``, its ``/Rotate`` read raw
   (:func:`app.page_geometry.right_angle_rotation`), and the copy is saved
   incrementally: the outline, labels, forms, attachments, structure tree,
   XMP, the encryption with its permissions and any signed bytes stay as
   the prefix of the file;
4. where MuPDF cannot append (a file it had to repair, on open or when it
   first read a broken object), the copy is written whole to a second
   temporary file with ``PDF_ENCRYPT_KEEP``; a PDF that may hold a
   signature (:func:`_has_signature`, before the rotation or after the
   repair) is refused there instead, because a whole rewrite invalidates
   the signature's ``/ByteRange``;
5. the result is reopened and checked against the source, failing closed:
   the same ``needs_pass``, encryption method and permissions, not
   repaired, the same page count and the expected rotations, and the
   objects the save rewrote read back as they were in memory
   (``is_encrypted`` is not compared: it is false for a PDF with only an
   owner password, and after authentication);
6. only then ``os.replace`` puts it at ``dst``. On any failure, an
   interrupt included, the temporary files are removed and ``dst`` is left
   as it was (:func:`_release_frames` says why that needs more than a
   ``finally``).

The owner's permissions are not consulted: PyMuPDF rotates and saves with
the user password, and the result keeps the source's encryption
dictionary, so it allows no more than the source did. The result is the
source plus one incremental revision: a revision tool shows the source as
it was, with the revisions it already had.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import tempfile
import traceback
from dataclasses import dataclass

from app.page_geometry import right_angle_rotation
from app.pdf_io import resolves_to_any
from app.pdf_password import authenticate_pymupdf

__all__ = ["ANGLES", "RotateError", "RotatePasswordError", "RotateRefused",
           "RotateVerifyError", "RotationOutcome", "rotate_pages"]

_log = logging.getLogger(__name__)

#: The angles :func:`rotate_pages` adds, clockwise, in degrees.
ANGLES = (90, 180, 270)

_REF = re.compile(r"(\d+)\s+(\d+)\s+R")
# The two MuPDF errors the look meets: 5, MuPDF's limits (an object nested
# 256 deep or more: "exception stack overflow"), and 7, a format error (an
# object the table lists that cannot be found). In PyMuPDF 1.28.2
# ``xref_get_key`` raises them as FzErrorLimit and FzErrorFormat, and so
# does ``xref_object`` with PYMUPDF_USE_EXTRA=0; with PyMuPDF's C++ extra,
# the default, ``xref_object`` raises a plain RuntimeError "code=<n>: ...".
_MUPDF_CODE = re.compile(r"code=[57]: ")
# Steps of :meth:`_FieldReader.resolve` along references to references: an
# object may itself be a reference, and such a chain may loop. In PyMuPDF
# 1.28.2 ``xref_object`` follows one such reference itself, so a step can
# cross two: a reference to the first of 15 objects that each hold a
# reference to the next is followed to the end, one to 16 is not.
_MAX_HOPS = 8
# Field references :func:`_has_signature` follows, repeats and parents
# included, before it counts the tree as signed: fields whose /Kids share
# one array grow the walk with the square of their number. On Windows,
# with little else running, 100 000 text fields took 3.0 s, and the worst
# tree measured, with the reads :data:`_MAX_READ` lets through on top,
# 3.5 s; a busy machine takes longer.
_MAX_FIELD_VISITS = 100_000
# Characters :func:`_has_signature` takes from PyMuPDF, every key value and
# object it prints counted, before it counts the tree as signed. Printing
# is the only way PyMuPDF tells what an object is, and it takes time and
# memory with the object's size: 2000 fields naming one 4 MB array, each
# printing it, took 79 s. Field values count too, so a form whose values
# add up to more than this counts as signed as well. It bounds the time,
# not the memory: an object is read and printed whole before its
# characters count, and a compressed one can be far larger than the
# file. Ten fields, each naming an array of a million numbers, all in an
# object stream of 0.02 MB, took the process from 49 MB to 469 MB
# (Windows, PyMuPDF 1.28.2).
_MAX_READ = 8_000_000
# What each object printed counts besides its characters: a call into
# MuPDF whatever its size, and an entry kept for the rest of the look.
# Without it a chain of references, a few characters a step, let the
# entries grow past 100 MB before the characters ran out.
_PRINT_COST = 100


class RotateError(Exception):
    """A rotation the engine refused or could not confirm; ``dst`` was not
    touched.

    ``message_key`` is a translation key with no placeholder: this module
    never translates. ``reason`` says which check failed, for the log; it
    never holds the password or page text, and neither does ``str()``.

    Not a ``ValueError`` (here that is a programming error: an angle or a
    page the panel never offers) and not a ``PdfSafetyError``, whose
    subclasses ``tests/test_i18n_safety_keys.py`` expects in its own
    modules only, each with a ``{page}`` text.
    """

    message_key = ""

    def __init__(self, message_key: str | None = None, reason: str = ""):
        if message_key is not None:
            self.message_key = message_key
        self.reason = reason
        text = self.message_key
        if reason:
            text += ": " + reason
        super().__init__(text)


class RotatePasswordError(RotateError):
    """The PDF is locked and the password given does not open it.

    Takes no argument, so the password cannot end up in it.
    """

    message_key = "tool.err.wrong_password"

    def __init__(self):
        super().__init__()


class RotateRefused(RotateError):
    """The rotation is refused before anything is written."""


class RotateVerifyError(RotateError):
    """The result, reopened, is not what was asked for."""

    message_key = "tool.rotate.err.unverified"


@dataclass(frozen=True)
class RotationOutcome:
    """What a rotation found and wrote.

    ``source_stamp`` is ``(st_mtime_ns, st_size)`` of ``src``, read before
    the copy. The rotations hold every page, 0-based: the pages rotated
    read raw, the others as PyMuPDF reports them (they are not touched).
    ``signed`` is true when a signature field holds a signature, or the
    fields cannot be read well enough to tell (:func:`_has_signature`); an
    empty one does not count, whatever ``/SigFlags`` says.
    ``incremental`` is false when the copy was written whole.
    """

    source_stamp: tuple[int, int]
    rotations_before: tuple[int, ...]
    rotations_after: tuple[int, ...]
    signed: bool
    incremental: bool


def _page_set(pages) -> frozenset[int]:
    wanted = set()
    for index in pages:
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError(f"page index must be an int >= 0, not {index!r}")
        wanted.add(index)
    if not wanted:
        raise ValueError("no page to rotate")
    return frozenset(wanted)


def _new_temp(folder: str, made: list[str]) -> str:
    # No leading dot: the snap's home interface denies dotfiles in ~
    # (tests/test_no_hidden_temp_next_to_output.py).
    fd, path = tempfile.mkstemp(prefix="pdfapps_rot_", suffix=".pdf",
                                dir=folder)
    made.append(path)
    os.close(fd)
    return path


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass  # already gone, which is what removing it was for
    except OSError as exc:
        _log.warning("could not remove the temporary file %s: %s", path, exc)


def _close(doc) -> None:
    """Close ``doc`` on a path that is already failing or done: a second
    error here must neither hide the first nor keep the temporary files."""
    try:
        doc.close()
    except Exception as exc:  # noqa: BLE001 - logged; the caller's outcome stands
        _log.warning("could not close a rotated copy: %s", type(exc).__name__)


def _release_frames(exc: BaseException, outer: BaseException | None) -> None:
    """Clear the locals of the frames that ``exc``, and every error chained
    to it, went through; ``outer``, the error the caller was handling when
    it called :func:`rotate_pages`, and what is chained to it, are the
    caller's and are left alone.

    A failing MuPDF call leaves in those frames what it had open: the
    stream of a copy it could not open, or the ``PdfDocument`` that
    ``Document.save`` holds, which keeps the copy open after
    ``doc.close()``. The ``finally`` that removes the temporary files runs
    while the error is still alive, and Windows does not remove an open
    file (WinError 32): measured with PyMuPDF 1.28.2, the copy stayed next
    to ``dst`` until the caller dropped the error.
    """
    pending, seen = [exc], set()
    while pending:
        current = pending.pop()
        if current is None or current is outer or id(current) in seen:
            continue
        seen.add(id(current))
        traceback.clear_frames(current.__traceback__)
        pending += [current.__cause__, current.__context__]


def _open_copy(path: str):
    """The working copy, opened; :class:`RotateRefused` when MuPDF cannot
    read it (damaged, truncated, empty, gone) or it is not a PDF."""
    import pymupdf
    try:
        doc = pymupdf.open(path)
    except Exception as exc:
        # Mapped, not passed on: FileDataError, EmptyFileError and
        # pymupdf.FileNotFoundError are RuntimeError subclasses, which a
        # caller cannot tell from any other failure. The key reads wrong
        # when the cause is I/O. ``reason`` keeps the class name, which
        # tells a copy that is gone apart (FileNotFoundError) but not one
        # another program holds: on Windows that is a FileDataError, as
        # for a damaged file.
        raise RotateRefused("msg.select_valid_pdf",
                            reason=f"unreadable: {type(exc).__name__}") from exc
    if not doc.is_pdf:
        _close(doc)
        raise RotateRefused("msg.select_valid_pdf", reason="not a PDF")
    return doc


class _Unfollowable(Exception):
    """Raised inside :func:`_has_signature` where the field tree cannot be
    followed, or not within its limits; it then counts as signed."""


class _TableChanged(Exception):
    """Raised inside :func:`_has_signature` when an object the look took to
    be in the cross-reference table is past its end: MuPDF repaired the
    file while the look read it and rebuilt the table shorter."""


_FIELD_KEYS = ("FT", "V", "Kids")


def _read_errors() -> tuple[type[Exception], ...]:
    """FzErrorLimit and FzErrorFormat, those of the two this PyMuPDF has.
    The AUR package takes the system's PyMuPDF, of any version: one that
    lacks either must still rotate. What it raises in their place is not
    caught, and passes on with no key."""
    import pymupdf
    found = (getattr(pymupdf.mupdf, name, None)
             for name in ("FzErrorLimit", "FzErrorFormat"))
    return tuple(error for error in found if error is not None)


def _target(text: str) -> int | None:
    """The object number ``text`` names, when it is a reference."""
    match = _REF.fullmatch(text.strip())
    return int(match.group(1)) if match else None


class _FieldReader:
    """The reads of one look of :func:`_has_signature`: each object is
    printed at most once, and every character PyMuPDF hands back counts
    towards :data:`_MAX_READ`.

    What it keeps (the table's length, the objects printed, and through
    them the walk's fields) holds for the table it was made on. MuPDF
    repairs a damaged file when it first reads a broken object, which can
    be a read of this look, and the repair rebuilds the table: longer,
    shorter, or with other objects under the same numbers. So a reader is
    never used across a repair: :func:`_has_signature` makes a new one."""

    def __init__(self, doc):
        self._doc = doc
        # Read once: PyMuPDF asks MuPDF afresh at each call, and asking at
        # every step, 2.5 million times, took the worst tree measured from
        # 3.5 s to 9.9 s (Windows).
        self._length = doc.xref_length()
        self._left = _MAX_READ
        self._reached = 0
        self._steps: dict[int, tuple[str, str, int]] = {}
        self._unreadable = _read_errors()
        self._errors = (ValueError, RuntimeError, *self._unreadable)

    def _take(self, text: str, cost: int = 0) -> str:
        self._left -= len(text) + cost
        if self._left < 0:
            raise _Unfollowable
        return text

    def reach(self, count: int) -> None:
        """Count ``count`` field references followed towards
        :data:`_MAX_FIELD_VISITS`."""
        self._reached += count
        if self._reached > _MAX_FIELD_VISITS:
            raise _Unfollowable

    def _failed(self, number: int, exc: Exception) -> None:
        """What an error raised reading object ``number`` (-1: the trailer)
        means: :class:`_TableChanged` when the object is now past the
        table, :class:`_Unfollowable` when MuPDF cannot read it (nested
        too deep, or listed and not found). Returns for any other error,
        which the caller raises again."""
        if number >= self._doc.xref_length():
            raise _TableChanged from exc
        if (isinstance(exc, self._unreadable)
                or (type(exc) is RuntimeError
                    and _MUPDF_CODE.match(str(exc)))):
            raise _Unfollowable from exc

    def key(self, xref: int, key: str) -> tuple[str, str]:
        """``xref_get_key``; ``xref`` -1 is the trailer."""
        try:
            kind, value = self._doc.xref_get_key(xref, key)
        except self._errors as exc:
            self._failed(xref, exc)
            raise
        return kind, self._take(value)

    def _step(self, number: int) -> tuple[str, str, int]:
        """Object ``number`` printed, one reference followed (see
        :data:`_MAX_HOPS`): its kind, its text when the kind needs it, and
        the number a reference names."""
        if number not in self._steps:
            try:
                text = self._doc.xref_object(number, compressed=True)
            except self._errors as exc:
                self._failed(number, exc)
                raise
            text = self._take(text, _PRINT_COST).strip()
            target = _target(text)
            if text == "null":
                kind = "null"
            elif target is not None:
                kind = "xref"
            elif text.startswith("<<"):
                kind = "dict"
            else:
                kind = {"[": "array", "/": "name"}.get(text[:1], "other")
            keep = kind in ("array", "name")
            self._steps[number] = (kind, text if keep else "", target or 0)
        return self._steps[number]

    def resolve(self, kind: str, value: str) -> tuple[str, str, int]:
        """``(kind, value)`` as ``xref_get_key`` gives them, with a
        reference followed to the object it names, which comes back as
        ``"null"``, ``"dict"``, ``"array"``, ``"name"`` or ``"other"``, or
        as ``"unresolved"`` when still a reference after :data:`_MAX_HOPS`
        steps (a loop). The number is the object whose print ended the
        chain, which ``xref_get_key`` reads through one reference at most;
        0 for a value that was no reference."""
        if kind != "xref":
            return kind, value, 0
        target = _target(value) or 0
        for _ in range(_MAX_HOPS):
            # Past the table xref_get_key raises ValueError, and xref_object
            # RuntimeError (ValueError with PYMUPDF_USE_EXTRA=0); in a PDF
            # a reference to no object is null.
            if not 0 < target < self._length:
                return "null", "null", 0
            number = target
            kind, value, target = self._step(number)
            if kind != "xref":
                return kind, value, number
        return "unresolved", "", 0

    def refs(self, kind: str, value: str) -> list[int]:
        """The object numbers of an array of references, none for null,
        counted towards :data:`_MAX_FIELD_VISITS` before the list is made;
        anything else cannot be followed."""
        kind, value, _ = self.resolve(kind, value)
        if kind == "null":
            return []
        if kind != "array":
            raise _Unfollowable
        self.reach(value.count("R"))
        if _REF.sub(" ", value.strip()[1:-1]).strip():
            raise _Unfollowable
        return [int(match.group(1)) for match in _REF.finditer(value)]

    def field(self, xref: int) -> tuple[int, list[tuple[str, str]]] | None:
        """``/FT``, ``/V`` and ``/Kids`` of field ``xref`` as
        ``xref_get_key`` gives them, after the number of the object they
        were read at; None when ``xref`` names no dictionary."""
        if not 0 < xref < self._length:
            return None
        values = [self.key(xref, key) for key in _FIELD_KEYS]
        if any(kind != "null" for kind, _ in values):
            return xref, values
        # A widget has none of the three, but a /Parent. A field MuPDF
        # would reach through more than nine references has no key at
        # all: it gives up there (PyMuPDF 1.28.2) and reads each as null.
        if self.key(xref, "Parent")[0] != "null":
            return xref, values
        kind, _, number = self.resolve("xref", f"{xref} 0 R")
        if kind == "unresolved":
            raise _Unfollowable
        if kind != "dict":
            return None
        if number != xref:
            values = [self.key(number, key) for key in _FIELD_KEYS]
        return number, values

    def parent(self, xref: int) -> int | None:
        """The object the ``/Parent`` of field ``xref`` names; None when it
        has none or names no object of the table (null, ISO 32000 7.3.10).
        A ``/Parent`` that is no reference cannot be followed."""
        kind, value = self.key(xref, "Parent")
        if kind == "null":
            return None
        target = _target(value) if kind == "xref" else None
        if target is None:
            raise _Unfollowable
        return target if 0 < target < self._length else None


def _acroform_fields(reader: _FieldReader) -> tuple[str, str]:
    """The AcroForm's ``/Fields`` as ``xref_get_key`` gives it, read from
    the trailer: a catalog written in the trailer has no number."""
    fields = reader.key(-1, "Root/AcroForm/Fields")
    if fields[0] != "null":
        return fields
    # Null too when MuPDF gave up on an AcroForm it would reach through
    # more than nine references, as for a field (see _FieldReader.field).
    kind, _, number = reader.resolve(*reader.key(-1, "Root/AcroForm"))
    if kind == "unresolved":
        raise _Unfollowable
    if kind == "dict" and number:
        return reader.key(number, "Fields")
    return fields


def _is_signature_type(kind: str, value: str, inherited: bool) -> bool:
    """Whether a field whose ``/FT`` resolves to ``(kind, value)`` has the
    signature type, ``inherited`` being its parent's answer; the rules
    are :func:`_has_signature`'s."""
    if kind == "null":
        return inherited
    if kind == "name":
        return value == "/Sig"
    return True


def _passed_down(reader: _FieldReader, values, above: tuple[bool, bool]
                 ) -> tuple[bool, bool]:
    """What a field whose ``/FT``, ``/V`` and ``/Kids`` are ``values``
    passes down to its kids, ``above`` being what it takes from its
    parent: whether it has the signature type, and whether it has a
    ``/V``."""
    ft, v, _ = values
    ft_kind, ft_value, _ = reader.resolve(*ft)
    return (_is_signature_type(ft_kind, ft_value, above[0]),
            above[1] or reader.resolve(*v)[0] != "null")


def _from_parents(reader: _FieldReader, number: int,
                  passed: dict[int, tuple[bool, bool]]) -> tuple[bool, bool]:
    """What field ``number`` takes from the ``/Parent`` chain above it, as
    :func:`_passed_down` folds it from the top. ``passed`` keeps what each
    parent passes down, so one many fields share is read once. Each
    parent counts towards :data:`_MAX_FIELD_VISITS`; one met twice on the
    way up (a cycle) cannot be followed."""
    parent = reader.parent(number)
    if parent is None:
        return False, False
    chain: list[tuple[int, object]] = []
    on_the_way = {number}
    while parent is not None and parent not in passed:
        if parent in on_the_way:
            raise _Unfollowable
        on_the_way.add(parent)
        reader.reach(1)
        node = reader.field(parent)
        chain.append((parent, node))
        parent = None if node is None else reader.parent(node[0])
    above = passed[parent] if parent is not None else (False, False)
    for parent, node in reversed(chain):
        if node is not None:
            above = _passed_down(reader, node[1], above)
        passed[parent] = above
    return above


def _look(doc) -> bool:
    """One walk of the field tree with a new :class:`_FieldReader`; True
    when it finds a signature or cannot follow the tree. Raises
    :class:`_TableChanged` (see :func:`_has_signature`)."""
    reader = _FieldReader(doc)
    try:
        roots = reader.refs(*_acroform_fields(reader))
        # (field, whether the parent has the signature type, whether a /V
        # is inherited, the field whose /Kids listed it): a field is looked
        # at again only with other values. A field /Fields lists starts
        # with None: what it inherits comes from its /Parent chain, read
        # after the field.
        pending = [(xref, None, None, None) for xref in roots]
        seen = set()
        passed: dict[int, tuple[bool, bool]] = {}
        while pending:
            xref, signature_type, valued, lister = pending.pop()
            node = (xref, signature_type, valued)
            if node in seen:
                continue
            seen.add(node)
            field = reader.field(xref)
            if field is None:
                continue
            number, values = field
            if signature_type is None:
                node = (xref, *_from_parents(reader, number, passed))
                if node in seen:
                    continue
                seen.add(node)
                _, signature_type, valued = node
            elif reader.parent(number) not in (None, lister):
                # A kid whose /Parent is another field than the one that
                # listed it: MuPDF reads it through that /Parent chain, so
                # it is looked at that way too, a field reached once more.
                reader.reach(1)
                pending.append((xref, None, None, None))
            signature_type, valued = _passed_down(reader, values,
                                                  (signature_type, valued))
            if signature_type and valued:
                return True
            pending += [(kid, signature_type, valued, number)
                        for kid in reader.refs(*values[2])]
    except _Unfollowable:
        return True
    return False


def _has_signature(doc) -> bool:
    """Whether a field of the AcroForm holds a signature: it has the
    signature type and a ``/V``. Every field is looked at, through
    ``/Fields`` and every ``/Kids``, those with no widget included, and
    one reached from two parents with what each passes down. An empty
    signature field is no signature, whatever ``/SigFlags`` says: PyMuPDF
    writes 3 for one.

    The type is the field's own ``/FT``, or else its parent's. A ``/FT``
    that is null, or a reference to an object that does not exist (null
    as well, ISO 32000 7.3.10), is absent, and the parent's counts. A
    name is that type, ``/Sig`` the signature's. Any other ``/FT`` counts
    as ``/Sig``: a reference this cannot resolve (a loop, or more than
    :data:`_MAX_HOPS` steps), or a value that is no name (a number, a
    string, a dictionary, an array). The ``/V`` is the field's own or
    inherited, and is there unless null or a reference to an object that
    does not exist; one this cannot resolve counts as there. A field
    ``/Fields`` lists inherits both from its ``/Parent`` chain (ISO 32000
    12.7.3.1), which a malformed file may leave out of ``/Fields``; so
    does a kid whose ``/Parent`` is another field than the one whose
    ``/Kids`` listed it, besides what that one passes down.

    A field tree this cannot follow counts as signed: an AcroForm, a
    field, a ``/Fields`` or a ``/Kids`` that is a reference this cannot
    resolve, a ``/Fields`` or a ``/Kids`` that is neither null nor an
    array of references, a ``/Parent`` that is no reference or comes
    back to a field met on the way up, more than
    :data:`_MAX_FIELD_VISITS` fields reached, repeats and parents
    included, more than :data:`_MAX_READ` characters read, each object
    printed counting :data:`_PRINT_COST` more, or an object MuPDF cannot
    read: nested 256 deep or more, or listed in the table and not found.
    Refusing a repaired file wrongly costs a retry elsewhere; writing a
    signed one whole breaks the signature for good. Only reads keys and
    objects, which leave the key ``authenticate`` found alone (see
    :func:`_needs_pass`).

    MuPDF repairs a damaged file when it first reads a broken object, and
    that can be a read of this look: what the look read before the
    repair then belongs to another table (see :class:`_FieldReader`). A
    look during which MuPDF repaired the file and that found nothing is
    made again, once, on the repaired table; a signature either look
    finds counts. MuPDF repairs a document once: a table that changes
    under the second look too cannot be followed.
    """
    for _ in range(2):
        repaired = doc.is_repaired
        try:
            if _look(doc):
                return True
        except _TableChanged:
            continue
        if repaired or not doc.is_repaired:
            return False
    return True


def _needs_pass(doc) -> bool:
    # Read it once, BEFORE authenticate, never after: in PyMuPDF 1.28.2
    # ``needs_pass`` asks MuPDF to try the empty password again, which
    # replaces the key authenticate found. Reading it after authenticate
    # dropped an owner's permissions to the user's, and the saveIncr that
    # followed wrote the catalog's strings (/Lang, page labels, attachment
    # names) with the wrong key: unreadable in PyMuPDF and in pypdf.
    return bool(doc.needs_pass)


def _protection(doc, needs_pass: bool) -> tuple[bool, str | None, int]:
    """Read after authentication: before it, PyMuPDF reports no metadata
    and permissions 0."""
    return (needs_pass, (doc.metadata or {}).get("encryption"),
            doc.permissions)


def _rotations(doc, wanted: frozenset[int]) -> tuple[int, ...]:
    return tuple(right_angle_rotation(doc[i]) if i in wanted
                 else doc[i].rotation for i in range(doc.page_count))


def _written(doc, wanted: frozenset[int]) -> dict[int, str]:
    """The objects a rotation rewrites, as they are in memory just before
    the save: the pages rotated, and the catalog, which MuPDF also rewrites
    in the incremental section. Reading them back the same proves they
    were written with the right key. :class:`RotateRefused` when the
    catalog is no object of the table."""
    catalog = doc.pdf_catalog()
    if not 0 < catalog < doc.xref_length():
        # ISO 32000-1 7.7.2: the trailer's /Root shall be a reference. A
        # catalog written in the trailer has no object to read back, and
        # xref_object raises ValueError for its number, 0.
        raise RotateRefused("msg.select_valid_pdf",
                            reason="catalog not an object")
    xrefs = {catalog, *(doc[i].xref for i in wanted)}
    return {xref: doc.xref_object(xref, compressed=True) for xref in xrefs}


def _verify(path: str, *, password: str, protection,
            wanted: frozenset[int], expected: tuple[int, ...],
            written: dict[int, str]) -> None:
    """Reopen the result; raise :class:`RotateVerifyError` unless it keeps
    the source's protection, is not repaired, has the expected pages and
    rotations, and reads back the objects as they were written. Anything
    unreadable, an attribute an older PyMuPDF lacks included, fails too.
    Closes the file before returning, or ``os.replace`` fails on
    Windows."""
    import pymupdf
    needs_pass, method, permissions = protection
    try:
        doc = pymupdf.open(path)
    except Exception as exc:
        raise RotateVerifyError(
            reason=f"unreadable: {type(exc).__name__}") from exc
    try:
        if _needs_pass(doc) != needs_pass:
            raise RotateVerifyError(reason="needs_pass")
        if needs_pass and not doc.authenticate(password):
            raise RotateVerifyError(reason="password")
        if (doc.metadata or {}).get("encryption") != method:
            raise RotateVerifyError(reason="encryption method")
        if doc.permissions != permissions:
            raise RotateVerifyError(reason="permissions")
        if doc.is_repaired:
            raise RotateVerifyError(reason="repaired")
        if doc.page_count != len(expected):
            raise RotateVerifyError(reason="page count")
        if _rotations(doc, wanted) != expected:
            raise RotateVerifyError(reason="rotations")
        if any(doc.xref_object(xref, compressed=True) != text
               for xref, text in written.items()):
            raise RotateVerifyError(reason="objects")
    except RotateVerifyError:
        raise
    except Exception as exc:
        raise RotateVerifyError(
            reason=f"unreadable: {type(exc).__name__}") from exc
    finally:
        _close(doc)


def _save(doc, work: str, folder: str, made: list[str], signed: bool) -> str:
    """Save the rotated copy; the path of the file that holds the result."""
    import pymupdf
    if doc.can_save_incrementally():
        doc.saveIncr()
        return work
    # MuPDF repairs the copy when it first reads a broken object, a page
    # to rotate included, which can be after the first look: what the
    # repair found is what gets written whole, so look at it again.
    if signed or _has_signature(doc):
        raise RotateRefused("tool.rotate.err.signed_repaired")
    final = _new_temp(folder, made)
    doc.save(final, encryption=pymupdf.PDF_ENCRYPT_KEEP)
    return final


def rotate_pages(src: str, dst: str, *, pages, angle: int,
                 password: str = "") -> RotationOutcome:
    """Rotate ``pages`` (0-based indices; one listed twice turns once) of
    ``src`` by ``angle`` degrees clockwise, and write the result to ``dst``.

    ``password`` opens a locked ``src`` and is ignored otherwise.

    Raises, with the ``message_key`` of each:
        ValueError: ``angle`` not in :data:`ANGLES`, no page, or a page
            that is not an index of the document: programming errors, the
            panel offers three angles and checks the pages first.
        RotateRefused: ``tool.err.same_source_output``, ``dst`` is ``src``
            (before any write); ``msg.select_valid_pdf``, MuPDF cannot
            open ``src`` (damaged, truncated, empty), it is not a PDF, or
            its catalog is no object of the table (a ``/Root`` written in
            the trailer);
            ``tool.rotate.err.signed_repaired``, it may hold a signature
            (:func:`_has_signature`) and MuPDF could only write it whole.
        RotatePasswordError: ``tool.err.wrong_password``, ``src`` is
            locked and ``password`` does not open it.
        app.page_geometry.UnsupportedPageGeometry:
            ``tool.err.page_geometry_unsupported`` (with ``{page}``), a
            page to rotate has an unreadable ``/Rotate`` or one that is
            not a multiple of 90.
        RotateVerifyError: ``tool.rotate.err.unverified``.
        OSError: from reading ``src``, the temporary files or the replace.

    Anything else (an error MuPDF raises part-way, an interrupt) passes as
    it came, with no key: no ``RuntimeError`` means anything here. Whatever
    is raised, ``dst`` is left as it was and the temporary files next to it
    are removed; one that cannot be (another program holds it) is logged
    and stays.
    """
    if (isinstance(angle, bool) or not isinstance(angle, int)
            or angle not in ANGLES):
        raise ValueError(f"angle must be one of {ANGLES}, not {angle!r}")
    wanted = _page_set(pages)
    if resolves_to_any(dst, [src]):
        raise RotateRefused("tool.err.same_source_output")
    st = os.stat(src)
    source_stamp = (st.st_mtime_ns, st.st_size)
    folder = os.path.dirname(os.path.abspath(dst))
    outer = sys.exc_info()[1]
    made: list[str] = []
    doc = None
    try:
        work = _new_temp(folder, made)
        shutil.copyfile(src, work)
        doc = _open_copy(work)
        needs_pass = _needs_pass(doc)
        winner = ""
        if needs_pass:
            winner = authenticate_pymupdf(doc, password)
            if winner is None:
                raise RotatePasswordError()
        if max(wanted) >= doc.page_count:
            raise ValueError(f"page index {max(wanted)} is not in a "
                             f"document of {doc.page_count} pages")
        protection = _protection(doc, needs_pass)
        signed = _has_signature(doc)
        before = _rotations(doc, wanted)
        after = tuple((rotation + angle) % 360 if i in wanted else rotation
                      for i, rotation in enumerate(before))
        for i in sorted(wanted):
            doc[i].set_rotation(after[i])
        written = _written(doc, wanted)
        final = _save(doc, work, folder, made, signed)
        doc.close()
        doc = None
        _verify(final, password=winner, protection=protection,
                wanted=wanted, expected=after, written=written)
        os.replace(final, dst)
        made.remove(final)
        return RotationOutcome(source_stamp=source_stamp,
                               rotations_before=before, rotations_after=after,
                               signed=signed, incremental=final == work)
    except BaseException as exc:
        _release_frames(exc, outer)
        raise
    finally:
        if doc is not None:
            _close(doc)
        for path in made:
            _remove(path)
