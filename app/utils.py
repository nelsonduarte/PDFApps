"""PDFApps – utility functions and reusable UI factory helpers."""

import contextlib
import logging
import logging.handlers
import os
import sys

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QPalette, QColor, QPainter
from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLabel, QPushButton,
    QScrollArea, QFrame, QFileDialog, QMessageBox,
)
import qtawesome as qta

from app import _exe_paths
from app.i18n import t
from app._shading_patterns import has_shading_pattern
from app.page_geometry import PdfSafetyError
from app.pdf_io import check_not_same_path, is_file_in_use_error, is_unwritable_folder_error
from app.portal import (
    portal_free_suggestion, portal_rejects_folder, portal_rejects_saved_file,
)
from app.constants import (
    ACCENT, DESKTOP, dialog_start,
    BG_BASE, BG_CARD, BG_INPUT,
    TEXT_PRI,
    SUCCESS_DARK, SUCCESS_LIGHT,
    _LA, _LB, _LC, _LI, _LN, _LO, _LP,
)


def resource_path(rel):
    """Returns the correct path both in dev and in PyInstaller exe."""
    base = getattr(sys, '_MEIPASS',
                   os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, rel)


def format_size_localized(value: float, decimals: int = 1) -> str:
    """Format a numeric value using the system locale's decimal separator.

    DE/FR/IT/ES typically use comma; EN/PT use period. Falls back to a plain
    ``f"{value:.{decimals}f}"`` (period) if QLocale is unavailable, e.g. in
    headless test environments where the Qt plugin failed to load.
    """
    try:
        from PySide6.QtCore import QLocale
        return QLocale.system().toString(float(value), 'f', decimals)
    except Exception:
        return f"{value:.{decimals}f}"


def _make_palette(dark: bool) -> QPalette:
    p = QPalette()
    if dark:
        p.setColor(QPalette.ColorRole.Window,          QColor(BG_BASE))
        p.setColor(QPalette.ColorRole.WindowText,      QColor(TEXT_PRI))
        p.setColor(QPalette.ColorRole.Base,            QColor(BG_INPUT))
        p.setColor(QPalette.ColorRole.AlternateBase,   QColor(BG_CARD))
        p.setColor(QPalette.ColorRole.Text,            QColor(TEXT_PRI))
        p.setColor(QPalette.ColorRole.Button,          QColor("#1E2235"))
        p.setColor(QPalette.ColorRole.ButtonText,      QColor(TEXT_PRI))
        p.setColor(QPalette.ColorRole.Highlight,       QColor(ACCENT))
        p.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    else:
        p.setColor(QPalette.ColorRole.Window,          QColor(_LB))
        p.setColor(QPalette.ColorRole.WindowText,      QColor(_LP))
        p.setColor(QPalette.ColorRole.Base,            QColor(_LI))
        p.setColor(QPalette.ColorRole.AlternateBase,   QColor(_LN))
        p.setColor(QPalette.ColorRole.Text,            QColor(_LP))
        p.setColor(QPalette.ColorRole.Button,          QColor(_LC))
        p.setColor(QPalette.ColorRole.ButtonText,      QColor(_LP))
        p.setColor(QPalette.ColorRole.Highlight,       QColor(_LA))
        p.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    return p


def _paint_bg(widget: QWidget) -> None:
    """Makes QWidget subclasses honour 'background:' in the stylesheet."""
    from PySide6.QtWidgets import QStyleOption, QStyle
    opt = QStyleOption()
    opt.initFrom(widget)
    p = QPainter(widget)
    widget.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, opt, p, widget)


def parse_pages(text: str, total: int) -> list:
    _MAX_PAGES = 100_000
    pages: list = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        # R7 E5 follow-up: accept open-ended ranges so '3-' means
        # 'from page 3 to the end' and '-5' means 'from page 1 to
        # page 5'. Without this, '3-' raised ValueError because
        # int('') failed. Reject '-' alone (no bounds at all);
        # otherwise default the missing side to the document's
        # extreme. Matches the pdftk-style 1- range syntax.
        if "-" in part:
            a, b = part.split("-", 1)
            a = a.strip(); b = b.strip()
            if not a and not b:
                raise ValueError(
                    t("tool.err.bad_page_input", text=part))
            try:
                a_int = int(a) if a else 1
                b_int = int(b) if b else total
            except ValueError as exc:
                raise ValueError(
                    t("tool.err.bad_page_input", text=part)) from exc
        else:
            try:
                a_int = b_int = int(part)
            except ValueError as exc:
                # int() raised "invalid literal for int() with base 10" —
                # re-raise with a translated, user-actionable message so
                # show_error() surfaces something useful instead of the
                # raw Python error.
                raise ValueError(
                    t("tool.err.bad_page_input", text=part)) from exc
        if "-" in part:
            if b_int - a_int + 1 > _MAX_PAGES:
                raise ValueError(
                    f"Range too large: {a_int}-{b_int} (max {_MAX_PAGES})")
            pages.extend(range(a_int - 1, b_int))
        else:
            pages.append(a_int - 1)
        if len(pages) > _MAX_PAGES:
            raise ValueError(f"Too many pages selected (max {_MAX_PAGES})")
    invalid = [p for p in pages if p < 0 or p >= total]
    if invalid:
        # p is the 0-based internal index. Convert to the 1-based number the
        # user actually typed, and be explicit about the valid range so
        # entering 0 doesn't produce a confusing "[0]" message.
        bad = sorted({(p + 1) if p >= 0 else 0 for p in invalid})
        raise ValueError(
            f"Pages out of range: {bad}  (valid: 1-{total})")
    # Dedupe + sort: callers like rotate.py would otherwise rotate the
    # same page twice (compounding angles), extract.py would emit
    # duplicate pages, and watermark.py / page_numbers.py would do
    # double work. Input like "3,1,2,3" now returns [0, 1, 2] instead
    # of [2, 0, 1, 2].
    return sorted(set(pages))


#: Megapixel hard limit applied to user-supplied raster images before
#: they reach QPixmap / PyMuPDF. A 100MP cap rejects gigapixel scans
#: (e.g. a malicious or accidentally-saved 50000x50000 TIFF) that would
#: otherwise allocate multi-GB pixmaps and crash the process, while
#: still admitting every realistic phone-camera / scanner output (the
#: largest current consumer cameras top out around 200MP — at that
#: point the warning is intentional and the user knows to downscale).
_IMAGE_PIXEL_LIMIT = 100_000_000


def check_image_size(path: str) -> tuple[bool, int, int]:
    """Return ``(ok, width, height)`` for the image at ``path``.

    ``ok`` is ``False`` when the image exceeds :data:`_IMAGE_PIXEL_LIMIT`
    (width * height > 100 megapixels). Used by the editor signature
    picker and the PDF import-images path to short-circuit before
    allocating a giant pixmap. On any read error returns ``(True, 0, 0)``
    so callers fall back to their existing failure path (a missing /
    corrupted image is the existing tool's responsibility to surface).
    """
    try:
        from PIL import Image
        with Image.open(path) as img:
            w, h = img.size
    except Exception:
        return True, 0, 0
    return (w * h) <= _IMAGE_PIXEL_LIMIT, w, h


def pick_pdfs(parent: QWidget) -> list:
    paths, _ = QFileDialog.getOpenFileNames(
        parent, t("btn.select_pdfs"), DESKTOP, t("file_filter.pdf"))
    return paths


def ask_save_path(parent: QWidget, caption: str, suggested: str,
                  file_filter: str, inputs=()) -> str:
    """Save dialog for an output, returning "" on cancel and also on an
    answer that would report success and leave nothing on the host. See
    :mod:`app.portal`; ``inputs`` are the files the output derives from.
    Every Save dialog goes through here, so a caller can trust the answer."""
    path, _ = QFileDialog.getSaveFileName(
        parent, caption, portal_free_suggestion(suggested), file_filter)
    if path and portal_rejects_saved_file(path, inputs):
        QMessageBox.warning(parent, t("msg.warning"), t("tool.err.portal_output"))
        return ""
    return path or ""


def ask_output_folder(parent: QWidget, caption: str, start: str = "") -> str:
    """Folder picker for an output: ``ask_save_path`` for folders."""
    path = QFileDialog.getExistingDirectory(parent, caption, start)
    if path and portal_rejects_folder(path):
        QMessageBox.warning(parent, t("msg.warning"), t("tool.err.portal_output"))
        return ""
    return path or ""


def refuse_own_input(parent: QWidget, out: str, inputs) -> bool:
    """Warn and return True when writing ``out`` would replace one of
    ``inputs``. A tool that reads an input and writes elsewhere has no reason
    to do that, and it replaces a PDF with whatever the tool produces."""
    try:
        check_not_same_path(out, inputs)
    except RuntimeError as exc:
        QMessageBox.warning(parent, t("msg.warning"), str(exc))
        return True
    return False


def pick_folder(parent: QWidget) -> str:
    return ask_output_folder(parent, t("btn.select_folder"), dialog_start())


# Per-object password dictionaries that must die with ``_pdf_password``:
# TabJuntar._pwd_map (one password per merge input) and
# TabEncriptar._written_pwd (output path -> on-disk spelling).
_SECONDARY_PWD_ATTRS = ("_pwd_map", "_written_pwd")


def wipe_pdf_password(obj) -> None:
    """Best-effort wipe of the cached PDF password attribute on ``obj``.

    Python ``str`` is immutable, so we cannot scrub the original bytes —
    the interpreter may keep the original buffer alive via interning or
    constant tables. What we *can* do is drop the only reachable
    reference so the password no longer surfaces in the live object
    graph. That is the whole guarantee, for the scalar attribute and for
    the dictionaries below alike.

    There used to be a ctypes step here that allocated a *separate*
    zeroed buffer the size of the password and memset it. It never
    touched the PyUnicode storage (its own docstring said so), so it
    zeroed an unrelated allocation and returned; and it ran only for
    ``_pdf_password``, which made the dictionary values look less
    protected than the scalar when in fact both get exactly the same
    treatment. Removed rather than duplicated onto the dict values: a
    no-op applied consistently is still a no-op, and it advertised a
    protection this code cannot provide.

    Centralised here so BasePage, EditorTab and PdfViewerPanel share a
    single implementation (used to be three near-identical copies — the
    review for PR-B flagged the duplication as DRY rot).

    Always assigns ``obj._pdf_password = ""``, so callers can rely on
    the attribute being defined for the rest of the object's lifecycle
    even if it was never set.

    Also empties the secondary password dictionaries listed in
    :data:`_SECONDARY_PWD_ATTRS` when the object has them. ``_pdf_password``
    is not the only live reference any more: merge keeps one password per
    input file and the encrypt tool remembers the on-disk spelling of the
    files it writes, and both used to survive every close/reload path.
    """
    obj._pdf_password = ""
    for name in _SECONDARY_PWD_ATTRS:
        cache = getattr(obj, name, None)
        if isinstance(cache, dict):
            cache.clear()


def prompt_pdf_password(path: str, parent=None) -> tuple[bool, str]:
    """Open the PDF and, if encrypted, prompt the user for a password.

    Returns:
        (True, "")          → PDF is not encrypted, just open normally
        (True, "<pwd>")     → PDF is encrypted and the password authenticated
        (False, "")         → user cancelled the dialog (silent abort)

    The returned string is the *candidate spelling that actually
    authenticated*, not necessarily the one the user typed and never a
    canonicalised form — see :mod:`app.pdf_password`. Callers must cache
    it verbatim: normalising it afterwards is exactly the bug this
    returns a winner to avoid.

    Detects encryption with PyMuPDF (handles all PDF flavours). The caller
    opens the file with whatever library (pypdf, PyMuPDF) using the returned
    password.

    On any unexpected error during detection the function returns
    `(True, "")` so the caller can still try to open and surface its own
    library-specific error message — i.e. password prompting is best-effort,
    never a hard gate.
    """
    try:
        import pymupdf  # PyMuPDF
        doc = pymupdf.open(path)
    except Exception:
        return True, ""
    try:
        if not doc.needs_pass:
            return True, ""
        from app.editor.dialogs import _PdfPasswordDialog
        from app.pdf_password import authenticate_pymupdf
        from PySide6.QtWidgets import QDialog
        wrong = False
        while True:
            dlg = _PdfPasswordDialog(os.path.basename(path), wrong=wrong, parent=parent)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False, ""
            winner = authenticate_pymupdf(doc, dlg.password())
            if winner is not None:
                return True, winner
            wrong = True
    finally:
        doc.close()


# ── UI factory helpers ────────────────────────────────────────────────────────

def ToolHeader(icon_name: str, title: str, desc: str) -> QWidget:
    """Fixed header at the top of each tool."""
    w = QWidget(); w.setObjectName("tool_header")
    h = QHBoxLayout(w); h.setContentsMargins(24, 14, 24, 14); h.setSpacing(12)
    ico = QPushButton()
    ico.setIcon(qta.icon(icon_name, color=ACCENT))
    ico.setIconSize(QSize(22, 22))
    ico.setFixedSize(36, 36)
    ico.setObjectName("th_icon")
    ico.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    col = QVBoxLayout(); col.setSpacing(3)
    t = QLabel(title); t.setObjectName("th_title")
    t.setWordWrap(True)
    d = QLabel(desc);  d.setObjectName("th_desc")
    d.setWordWrap(True)
    col.addWidget(t); col.addWidget(d)
    h.addWidget(ico, 0); h.addLayout(col, 1)
    w.setMinimumWidth(0)
    return w


def _action_progress_stylesheet(dark: bool) -> str:
    """Theme-aware stylesheet for the ActionBar's thin progress strip."""
    if dark:
        # Track = BG_INPUT (matches surrounding cards); chunk = accent teal.
        return (
            f"QProgressBar {{ background: {BG_INPUT}; border-radius: 3px; }}"
            f"QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}"
        )
    # Light theme: track = subtle off-white card, chunk = light-mode accent.
    return (
        f"QProgressBar {{ background: {_LO}; border-radius: 3px; }}"
        f"QProgressBar::chunk {{ background: {_LA}; border-radius: 3px; }}"
    )


def ActionBar(btn_text: str, slot) -> tuple:
    """Bottom bar with primary action button and optional progress bar.

    Returns ``(bar_widget, button)`` for backwards compatibility. The
    returned ``bar_widget`` carries an ``update_theme(dark)`` method so
    MainWindow's theme-walker can re-skin the progress strip on dark /
    light toggle (the old version hardcoded slate + emerald, which made
    the strip look out of place in light mode).
    """
    from PySide6.QtWidgets import QProgressBar
    bar = QWidget(); bar.setObjectName("action_bar")
    v = QVBoxLayout(bar); v.setContentsMargins(20, 8, 20, 8); v.setSpacing(6)
    progress = QProgressBar(); progress.setVisible(False)
    progress.setFixedHeight(6); progress.setTextVisible(False)
    progress.setObjectName("action_progress")
    progress.setStyleSheet(_action_progress_stylesheet(is_dark()))
    v.addWidget(progress)
    h = QHBoxLayout(); h.setContentsMargins(0, 0, 0, 0)
    h.addStretch()
    btn = QPushButton(btn_text); btn.setObjectName("btn_primary")
    btn.setMinimumWidth(200); btn.setFixedHeight(42)
    btn.clicked.connect(slot)
    h.addWidget(btn)
    v.addLayout(h)
    bar.progress = progress  # accessible by tools

    def _update_theme(dark: bool) -> None:
        try:
            progress.setStyleSheet(_action_progress_stylesheet(dark))
        except RuntimeError:
            pass  # widget destroyed
    # Attach as a bound attribute so MainWindow.findChildren-style theme
    # walking (or BasePage subclasses that explicitly forward) can call
    # it without a class change.
    bar.update_theme = _update_theme  # type: ignore[attr-defined]
    return bar, btn


def section(text: str) -> QLabel:
    lbl = QLabel(text.upper()); lbl.setObjectName("section_lbl")
    return lbl


def info_lbl() -> QLabel:
    lbl = QLabel(""); lbl.setObjectName("info_lbl")
    return lbl


def primary_btn(text: str) -> QPushButton:
    b = QPushButton(text); b.setObjectName("btn_primary")
    b.setFixedHeight(38); return b


def danger_btn(text: str) -> QPushButton:
    b = QPushButton(text); b.setObjectName("btn_danger"); return b


def scrolled(widget: QWidget) -> QScrollArea:
    sa = QScrollArea(); sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame); sa.setWidget(widget)
    return sa


# ── Compression helper ────────────────────────────────────────────────────────

class CancelledError(Exception):
    """Raised when the user cancels a long-running operation."""


class WrongPasswordError(Exception):
    """Raised when an encrypted PDF cannot be unlocked with the supplied
    password (missing or wrong).

    Deliberately NOT a subclass of ``ValueError``: the compress tool
    treats ``ValueError`` from ``_compress_pdf`` as the friendly
    "no size gain" outcome, so a password failure must be a distinct
    type to reach the real error path instead of being reported as
    "no gain". Carries the translated ``tool.err.wrong_password``
    message so callers can surface it directly.
    """

# Compression presets — DPI + JPEG quality
_COMPRESS_LEVELS = {
    "extreme":     {"dpi": 72,  "quality": 40},
    "recommended": {"dpi": 150, "quality": 65},
    "low":         {"dpi": 300, "quality": 80},
}


# Off: Compress does not use Ghostscript in this version. Change it together
# with OFFER_GHOSTSCRIPT in installer.py, a script that cannot import this.
USE_GHOSTSCRIPT = False

_GS_CACHE: tuple[bool, str | None] = (False, None)  # (resolved, path)


def _find_gs():
    """Find Ghostscript executable. Cached at module level — the lookup
    runs `glob.glob` over `C:\\Program Files\\gs\\...` on Windows, which
    stutters on slow disks and was being repeated on every compress run
    plus once per `_on_done` callback."""
    global _GS_CACHE
    if _GS_CACHE[0]:
        return _GS_CACHE[1]
    import shutil as _sh, platform as _pl
    windows = _pl.system() == "Windows"
    names = ["gswin64c", "gswin32c", "gs"] if windows else ["gs"]
    for n in names:
        p = _sh.which(n)
        # Checked before abspath, which would hide where p came from. On
        # Windows which() looks in the current folder before PATH and
        # answers a file there as the relative ".\gswin64c.EXE", refused
        # here. The cost: a gswin64c.exe in the current folder also hides
        # one that is only on PATH, as which() stops at the first match;
        # the search goes on with the next name and the install folders.
        if _exe_paths.is_usable_executable(p, windows=windows):
            _GS_CACHE = (True, os.path.abspath(p))
            return _GS_CACHE[1]
    # Windows: check common install paths
    if windows:
        import glob
        for pattern in [r"C:\Program Files\gs\gs*\bin\gswin64c.exe",
                        r"C:\Program Files\gs\gs*\bin\gswin32c.exe",
                        r"C:\Program Files (x86)\gs\gs*\bin\gswin32c.exe"]:
            matches = sorted(glob.glob(pattern), reverse=True)
            for p in matches:
                if os.path.isfile(p):
                    _GS_CACHE = (True, os.path.abspath(p))
                    return _GS_CACHE[1]
    _GS_CACHE = (True, None)
    return None


def should_suggest_ghostscript() -> bool:
    """Whether Compress should suggest installing Ghostscript. With
    USE_GHOSTSCRIPT off, it does not even look for an installed one."""
    return USE_GHOSTSCRIPT and not _find_gs()


def _win_short_path(path: str) -> str:
    """On Windows, try to map ``path`` to its 8.3 short form.

    The 1.5 GB Ghostscript binary still uses the legacy ANSI process
    locale on Windows when reading the command line, so paths under
    user profiles with non-ASCII characters (e.g. ``C:\\Users\\José``)
    get mangled by the time ``-sOutputFile=...`` reaches the engine —
    causing a misleading "could not open output file" error. Convert
    to the 8.3 short alias which is always ASCII when the volume has
    short names enabled (default on NTFS).

    On non-Windows, or if the conversion fails (short names disabled,
    path does not exist yet), returns ``path`` unchanged.
    """
    if sys.platform != "win32" or not path:
        return path
    if not os.path.exists(path):
        return path  # GetShortPathNameW requires the file to exist
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(512)
        n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, 512)
        if n and buf.value:
            return buf.value
    except Exception:
        pass
    return path


def _is_valid_pdf(path: str) -> bool:
    """Return True if ``path`` is a readable, non-empty PDF with pages.

    Guards against a compression pass silently emitting a zero-page or
    otherwise corrupt file (e.g. saving a still-locked encrypted doc)
    and having it accepted as a successful result. Any parse error or
    a page count of zero is treated as invalid.
    """
    try:
        if not path or not os.path.isfile(path) or os.path.getsize(path) <= 0:
            return False
    except OSError:
        return False
    try:
        import pymupdf
        doc = pymupdf.open(path)
        try:
            # A still-encrypted doc reports needs_pass and 0 readable
            # pages; treat that as invalid so it is never accepted.
            if doc.needs_pass:
                return False
            return doc.page_count > 0
        finally:
            doc.close()
    except Exception:
        pass  # PyMuPDF probe failed/unavailable — fall through to the pypdf fallback below.
    # PyMuPDF unavailable — fall back to pypdf (a guaranteed dependency).
    try:
        from pypdf import PdfReader
        r = PdfReader(path)
        if r.is_encrypted:
            return False
        return len(r.pages) > 0
    except Exception:
        return False


def _compress_pdf(src: str, dst: str, level: str = "recommended",
                  progress_fn=None, password: str | None = None) -> tuple:
    """
    3-pass compression pipeline (keeps the smallest result):

      Pass A — Ghostscript, if installed (off in this version: see
      USE_GHOSTSCRIPT)
        · Full PDF re-render with image downsampling + JPEG recompression
        · Colours converted to RGB on every level
        · Best overall compression — same engine used by iLovePDF / SmallPDF

      Pass B — PyMuPDF (keeps every piece of content: text, including an
      invisible OCR layer, drawings, annotations and replies, links, form
      values, attachments, metadata, JavaScript, layers, thumbnails and
      pending redactions)
        · subset_fonts()  →  keep only used glyphs, in a child process
          (app/_font_subset.py): it can crash natively. On a failure the
          pipeline carries on without it. If the file delivered in the end
          is one of those without a subset, progress_fn gets the stage
          "passB_fonts_skipped" just before it is written, so the UI can
          tell the user
        · shrink_images()  →  DPI downsampling + JPEG re-encode, each new
          JPEG in the colour space of its pixels
          (app/pdf_ops/image_rewrite.py). A scan in black and white is not
          made a JPEG, nor brought below dpi_for_bitonal(), as asked of pass A,
          so that its text can be read. The images that the glyphs of a
          Type 3 font draw, such as an emoji in colour, stay as they are.
          Skipped when the PDF has a shading pattern, whose gradient it
          would lose. When it says that the document is not good to save
          (what the page shows would change, an error, an image that came
          out damaged), the file it came from is opened again and saved
          with the images as they were
        · save() with garbage=4 + deflate + deflate_fonts + use_objstms,
          and clean=False (see the comment at the save call)

      Pass C — pikepdf (if installed)
        · recompress_flate  →  re-encode all Flate streams at optimal level
        · object_stream_mode=generate  →  group small objects for compression
        · Best structural optimization

    Falls back gracefully if pass A is off, or if Ghostscript or pikepdf
    are not available.
    Raises ValueError if no pass reduced the file.

    Every temporary file of the pipeline, Ghostscript's scratch files
    included, lives in one folder made by mkdtemp for this call and removed
    when it returns or raises, unless something still uses it (say, a
    Ghostscript that outlived being stopped): then it stays, with a
    warning in the log. A decrypted copy of an encrypted source goes
    through it, and that folder is what keeps other users out: on Linux
    PyMuPDF's save turns a 0600 mkstemp file into 0644, and on Windows a
    file made directly in %TEMP% inherits the ACL of %TEMP% (both measured).
    A folder that cannot be made is an error: there is nowhere private left
    to work in.
    """
    import shutil
    import tempfile

    # 0700 on POSIX. On Windows, with Python's fix for CVE-2024-4030 (in
    # 3.13; measured with 3.14), an ACL that lets in only the owner, SYSTEM
    # and Administrators, inherited by what is made in it.
    work_dir = tempfile.mkdtemp(prefix="pdfapps-compress-")
    try:
        return _compress_pdf_in(work_dir, src, dst, level, progress_fn,
                                password)
    finally:
        # Every pass has closed its files by now: Windows cannot delete a
        # file that is still open.
        shutil.rmtree(work_dir, ignore_errors=True)
        # It may hold a decrypted copy of an encrypted source, so a failure
        # here must not pass unnoticed.
        if os.path.exists(work_dir):
            logging.getLogger(__name__).warning(
                "compress: temporary directory not removed: %s", work_dir)


def _open_unlocked(path: str, password: str | None):
    """Open *path* with PyMuPDF for pass B of :func:`_compress_pdf`."""
    import pymupdf

    doc = pymupdf.open(path)
    if doc.needs_pass and not (password and doc.authenticate(password)):
        # The encryption gate has already validated the password, so a
        # failure here means the file changed underneath us — abort loudly
        # instead of saving a locked doc into an empty output that would be
        # reported as success.
        doc.close()
        raise WrongPasswordError(t("tool.err.wrong_password"))
    return doc


def _compress_pdf_in(work_dir: str, src: str, dst: str, level: str,
                     progress_fn, password: str | None) -> tuple:
    """The passes of :func:`_compress_pdf`, with every temporary in
    *work_dir*, which the caller owns and removes."""
    import tempfile, shutil, subprocess, time

    cfg     = _COMPRESS_LEVELS.get(level, _COMPRESS_LEVELS["recommended"])
    dpi     = cfg["dpi"]
    quality = cfg["quality"]
    before  = os.path.getsize(src)
    temps: list = []
    # Results that went through Ghostscript, which subsets fonts on its own:
    # a failed child costs them nothing, so no warning may mention it.
    # Measured: the same size and fonts with the child failing or working.
    subset_by_gs: set = set()
    subset_failed = False

    # ── Encryption gate ──────────────────────────────────────────────────
    # A previous bug let an encrypted source fall through every pass:
    # Ghostscript exits non-zero (output discarded), pymupdf.open leaves the
    # doc locked (operations swallowed by `except Exception: pass`), and
    # pikepdf.open raises PasswordError (also swallowed) — leaving
    # `temps` empty so the function raised the MISLEADING
    # "deps_missing" error even with every dependency installed. Detect
    # encryption up front and abort with a clear password error when the
    # supplied password is missing or wrong, so downstream passes can
    # authenticate deterministically.
    #
    # Probe with PyMuPDF first: it is a guaranteed dependency and unlocks
    # AES-256 natively, whereas pypdf.decrypt() needs an optional crypto
    # backend and would spuriously report a correct AES password as
    # wrong. pypdf is only the fallback if PyMuPDF is somehow unavailable.
    #
    # The probe resolves the *candidate spelling* that authenticates
    # (see app.pdf_password) and rebinds ``password`` to it, so the
    # Ghostscript / PyMuPDF / pikepdf passes below all hash the same
    # byte sequence the gate just validated.
    encrypted = False
    authed = False
    try:
        import pymupdf
        from app.pdf_password import authenticate_pymupdf
        probe = pymupdf.open(src)
        try:
            encrypted = probe.needs_pass
            if encrypted and password:
                winner = authenticate_pymupdf(probe, password)
                authed = winner is not None
                if winner is not None:
                    password = winner
        finally:
            probe.close()
    except Exception:
        try:
            from app.pdf_password import decrypt_pypdf
            from pypdf import PdfReader
            pr = PdfReader(src)
            encrypted = pr.is_encrypted
            if encrypted and password:
                # decrypt() returns PasswordType.NOT_DECRYPTED (0) on a
                # wrong password; anything else means success.
                winner = decrypt_pypdf(pr, password)
                authed = winner is not None
                if winner is not None:
                    password = winner
        except Exception:
            encrypted = False
    if encrypted and not authed:
        raise WrongPasswordError(t("tool.err.wrong_password"))
    # Password is only meaningful for an encrypted source. Normalise to
    # None otherwise so each pass can pass it through unconditionally
    # without confusing the decrypted intermediate temps in Pass C.
    if not encrypted:
        password = None

    def _abort_cancelled():
        # Loop var is `_p`, not `t` — the module-level `t` from
        # app.i18n is shadowed inside this function otherwise, and
        # any future translated string here would silently call a
        # str path. Best-effort cleanup; the outer try/except at
        # the bottom retries any survivors after each pass's
        # finally has had a chance to release file handles
        # (Windows can't unlink a tempfile while pikepdf/PyMuPDF
        # still has it open).
        for _p in temps:
            try: os.unlink(_p)
            except Exception: pass  # _compress_pdf removes it with work_dir
        raise CancelledError()

    def _prog(stage, cur=0, tot=0):
        if progress_fn and progress_fn(stage, cur, tot) is False:
            _abort_cancelled()

    # ── Pass A : Ghostscript — full re-render ────────────────────────────
    # Reported with the pass off too: it is the first chance to cancel.
    _prog("passA")
    gs = _find_gs() if USE_GHOSTSCRIPT else None
    p = None
    # Imported here and not in the try below, for the reason given on the
    # next import: without these modules pass B, or its images, would
    # vanish in silence.
    from app._font_subset import (
        CHILD_TIMEOUT_S,
        SUBSET_CANCELLED,
        SUBSET_FAILED,
        SUBSET_OK,
        run_subset,
    )
    from app.pdf_ops.image_rewrite import dpi_for_bitonal, shrink_images
    if gs:
        # Imported outside the try: an ImportError (say, a module left out
        # of a bundle) would be swallowed by its `except Exception` and
        # pass A skipped without a word, the failure system_tool_env
        # exists to stop.
        from app._gs_paths import _gs_scratch_env, _gs_subprocess_env, _no_window_flags
        from app._subprocess_env import system_tool_env
        try:
            presets = {
                "extreme":     "/screen",
                "recommended": "/ebook",
                "low":         "/printer",
            }
            fd, p = tempfile.mkstemp(suffix=".pdf", dir=work_dir); os.close(fd)
            # -dAutoRotatePages=/None: /screen and /ebook default to
            # /PageByPage and /All (Resource/Init/gs_pdfwr.ps). /screen
            # (/PageByPage) turns each page to its own dominant text
            # direction; /ebook (/All) applies the rotation of the whole
            # document's dominant direction to every page. Measured with
            # gs 9.55.0, 10.05.0 and 10.06.0 and these arguments: a
            # /Rotate 180 page with upright text came out upside down, a
            # /Rotate 0 page of text at 90 degrees came out landscape, a
            # /Rotate 90 page of horizontal text came out at 270, and
            # under /ebook a page of horizontal text came out turned
            # because the next page held text at 90 degrees. With /None
            # the render matches the source. See "Setting page
            # orientation" in
            # https://ghostscript.readthedocs.io/en/latest/VectorDevices.html
            cmd = [
                gs, "-sDEVICE=pdfwrite",
                "-dCompatibilityLevel=1.4",
                f"-dPDFSETTINGS={presets[level]}",
                "-dAutoRotatePages=/None",
                # The colour conversion is asked for, the same on every
                # level, not left to the preset. It needs no
                # ProcessColorModel (note 6 in the page above), and
                # -dOverrideICC would ignore the source's colour profiles.
                "-sColorConversionStrategy=RGB",
                "-dNOPAUSE", "-dQUIET", "-dBATCH",
                "-dDownsampleColorImages=true",
                "-dDownsampleGrayImages=true",
                "-dDownsampleMonoImages=true",
                f"-dColorImageResolution={dpi}",
                f"-dGrayImageResolution={dpi}",
                f"-dMonoImageResolution={dpi_for_bitonal(dpi)}",
                "-dColorImageDownsampleThreshold=1.0",
                "-dGrayImageDownsampleThreshold=1.0",
                "-dColorImageDownsampleType=/Bicubic",
                "-dGrayImageDownsampleType=/Bicubic",
            ]
            if password:
                # Let Ghostscript open the encrypted source. Without this
                # gs exits non-zero and the pass silently produced nothing.
                cmd += [f"-sPDFPassword={password}"]
            # Short-name conversion (Windows non-ASCII user profile
            # safety). gs reads the command line through the legacy ANSI
            # encoding; the short alias is always ASCII on NTFS volumes
            # with 8.3 names enabled (default). No-op on POSIX.
            _src_for_gs = _win_short_path(src)
            _out_for_gs = _win_short_path(p)
            cmd += [f"-sOutputFile={_out_for_gs}", _src_for_gs]
            # Spawn gs as a polled subprocess so the cancel button works
            # mid-render. subprocess.run(timeout=120) blocks the worker
            # thread for the whole timeout window, leaving Cancel dead
            # for up to two minutes on big PDFs.
            # env: built in two layers, None (inherit) when neither applies.
            # First system_tool_env(): the frozen Linux build inherits an
            # LD_LIBRARY_PATH that points into the bundle, and with it the
            # system gs loads the bundle's older libstdc++ and exits 1
            # (v1.15.1 on Ubuntu 26.04: "GLIBCXX_3.4.32 not found"; the
            # pass was dropped silently and the output came out 3.25x
            # larger). Then GS_LIB pointing at the init files next to the
            # binary (the snap's gs cannot find gs_init.ps otherwise).
            # Working that out may run "gs --version" once per session,
            # with the same environment, before the Cancel loop below
            # (see _gs_paths._VERSION_TIMEOUT_S).
            # stdout/stderr go to DEVNULL: nothing here reads them, and a
            # pipe nobody drains stalls gs once its buffer is full. On one
            # malformed PDF the snap's gs 9.55.0 prints 137,600 bytes to
            # stdout; with PIPE it blocked once the pipe was full and ran
            # until the 120 s deadline below terminated it (rc -15). The
            # native gs 9.55.0 of Ubuntu 22.04 stalled the same way.
            # creationflags: no console window for gswin64c on Windows.
            # Last, gs's own scratch files go to work_dir (_gs_scratch_env).
            # Short path as on the command line, though gs 10.05.0 also
            # follows the long one with non-ASCII characters (measured);
            # older releases were not measured.
            base_env = system_tool_env()
            gs_env = _gs_subprocess_env(gs, environ=base_env)
            if gs_env is None:
                gs_env = base_env
            gs_env = _gs_scratch_env(gs_env, _win_short_path(work_dir))
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    env=gs_env,
                                    creationflags=_no_window_flags())
            deadline = time.monotonic() + CHILD_TIMEOUT_S
            cancelled = False
            try:
                while True:
                    if proc.poll() is not None:
                        break
                    if progress_fn and progress_fn("passA", 0, 0) is False:
                        cancelled = True
                        break
                    if time.monotonic() > deadline:
                        break
                    time.sleep(0.2)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try: proc.wait(timeout=2)
                        except subprocess.TimeoutExpired: pass
            if cancelled:
                try: os.unlink(p)
                except Exception: pass
                raise CancelledError()
            if proc.returncode == 0 and _is_valid_pdf(p):
                temps.append(p)
                subset_by_gs.add(p)
            else:
                try: os.unlink(p)
                except Exception: pass
        except CancelledError:
            raise
        except Exception:
            if p:
                try: os.unlink(p)
                except Exception: pass

    # ── Pass B : PyMuPDF — subset_fonts + rewrite_images ─────────────────
    # Compress must not remove content, so there is deliberately no
    # doc.scrub() here. With its defaults scrub() strips the invisible
    # text of an OCR layer (PyMuPDF 1.28.2 detects it as hidden text),
    # visible text and drawings overlapping it, links, form values,
    # attachments, JavaScript, comment replies and popups, and it applies
    # pending redactions. It can also raise halfway through; the call used
    # to sit in `except Exception: pass`, so a half-cleaned document was
    # saved anyway.
    _prog("passB_setup")
    doc = None
    p = None
    # mkstemp names start with "tmp", so this one cannot clash with them.
    subset_pdf = os.path.join(work_dir, "subset.pdf")
    try:
        import pymupdf
        doc = _open_unlocked(src, password)

        # Cancel checkpoint after open/authenticate, before subset_fonts
        # (slow on font-heavy PDFs).
        _prog("passB_setup")

        # 1. Font subsetting, in a child process: subset_fonts() can crash
        # natively and no except clause here could catch that. Whatever
        # goes wrong with the child, doc is still the untouched source.
        subset_doc = None
        try:
            outcome = run_subset(
                src, subset_pdf, password, doc.page_count,
                should_cancel=lambda: bool(progress_fn) and progress_fn(
                    "passB_setup", 0, 0) is False)
            if outcome == SUBSET_OK:
                subset_doc = pymupdf.open(subset_pdf)
        except Exception as exc:
            # Pass B works without the subset. Left to the handler below,
            # this would drop the whole pass without a word.
            logging.getLogger(__name__).warning(
                "font subset: %s", type(exc).__name__)
            outcome = SUBSET_FAILED
        if outcome == SUBSET_CANCELLED:
            _abort_cancelled()
        if subset_doc is not None:
            doc.close()
            doc = subset_doc
        else:
            subset_failed = True

        # 2. Rewrite all images (replaces the old manual loop)
        _prog("passB_images", 0, 1)
        try:
            # With a shading pattern in the PDF, rewrite_images() leaves a
            # dangling /Shading null in its place, whatever flags it gets,
            # and the gradient vanishes (app/_shading_patterns.py). Skip
            # it: the images keep their size. A detector error skips it
            # too instead of failing pass B.
            rewrite = not has_shading_pattern(doc)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "shading patterns: %s", type(exc).__name__)
            rewrite = False
        if rewrite and not shrink_images(doc, dpi=dpi, quality=quality):
            # doc may be half rewritten: back to the file it came from.
            doc.close()
            doc = _open_unlocked(src if subset_failed else subset_pdf, password)
        _prog("passB_images", 1, 1)

        # 3. Save with the lossless compression flags. clean=False on
        # purpose: clean=True rewrites every content stream, and that
        # rewrite duplicates glyphs drawn over each other ("(f)Tj 0 0 TD
        # (faeces)Tj" comes back as "ffaeces"; PyMuPDF 1.28.0 and 1.28.2).
        _prog("passB_save")
        fd, p = tempfile.mkstemp(suffix=".pdf", dir=work_dir); os.close(fd)
        save_kw = dict(garbage=4, deflate=True, deflate_fonts=True, clean=False)
        try:
            doc.save(p, **save_kw, use_objstms=True)
        except TypeError:
            doc.save(p, **save_kw)
        if _is_valid_pdf(p):
            temps.append(p)
            p = None  # ownership transferred to temps
    except CancelledError:
        # Re-raise so do_work cancels cleanly. The bare `except
        # Exception:` below would otherwise swallow it and the pipeline
        # would silently continue into Pass C.
        raise
    except WrongPasswordError:
        # A locked doc must never be saved into an (empty) output and
        # reported as success — surface the password error instead of
        # being swallowed by `except Exception` below.
        raise
    except Exception:
        pass
    finally:
        if doc is not None:
            try: doc.close()
            except Exception: pass
        if p:
            try: os.unlink(p)
            except Exception: pass
        # After doc.close(): Windows cannot delete a file still open. Only
        # so that the copy does not take disk space through pass C; one
        # left here goes with work_dir.
        with contextlib.suppress(OSError):
            os.unlink(subset_pdf)

    # ── Pass C : pikepdf — structural optimization ───────────────────────
    _prog("passC")
    pdf = None
    p = None
    try:
        import pikepdf
        # Optimize the best result so far (or the original)
        best_so_far = min(temps, key=lambda f: os.path.getsize(f)) if temps else src
        # Pass A/B temps are always decrypted; only the original source
        # (used when no prior pass produced a temp) may still need the
        # password. Passing it there lets pikepdf unlock the source
        # instead of raising PasswordError that the old `except
        # Exception: pass` swallowed.
        open_kw = {"password": password} if (best_so_far == src and password) else {}
        pdf = pikepdf.open(best_so_far, **open_kw)
        fd, p = tempfile.mkstemp(suffix=".pdf", dir=work_dir); os.close(fd)
        # Cancel checkpoint between open and save — pdf.save is the
        # slow part (linearize + recompress_flate). Without this, a
        # cancel during the parse window would still pay the full save
        # cost before honouring the request.
        _prog("passC")
        pdf.save(p,
                 object_stream_mode=pikepdf.ObjectStreamMode.generate,
                 compress_streams=True,
                 recompress_flate=True,
                 linearize=True)
        if _is_valid_pdf(p):
            temps.append(p)
            if best_so_far in subset_by_gs:
                subset_by_gs.add(p)
            p = None  # ownership transferred to temps
    except CancelledError:
        # Close pdf eagerly so any tempfile pikepdf was holding open
        # (Pass A/B's output passed in as `best_so_far`) can be
        # unlinked. Then retry the temps cleanup that _prog attempted
        # but Windows refused while the handle was live.
        if pdf is not None:
            try: pdf.close()
            except Exception: pass
            pdf = None
        for _p in temps:
            try: os.unlink(_p)
            except Exception: pass
        raise
    except Exception:
        pass
    finally:
        if pdf is not None:
            with contextlib.suppress(Exception):
                pdf.close()
        if p:
            with contextlib.suppress(Exception):
                os.unlink(p)

    if not temps:
        raise RuntimeError(t("tool.compress.deps_missing"))

    # ── Choose the best result ──────────────────────────────────────────
    best      = min(temps, key=lambda p: os.path.getsize(p))
    best_size = os.path.getsize(best)

    for _p in temps:
        if _p != best:
            try: os.unlink(_p)
            except Exception: pass

    if best_size >= before:
        with contextlib.suppress(Exception):
            os.unlink(best)
        raise ValueError(t("tool.compress.no_gain_detail",
                           before=f"{before/1024:.0f}",
                           after=f"{best_size/1024:.0f}"))

    if subset_failed and best not in subset_by_gs:
        _prog("passB_fonts_skipped")

    # Atomic write: rename within the same volume, else copy to a temp
    # file next to dst and atomic-rename. shutil.move falls back to a
    # plain copy + unlink across volumes (best lives under %TEMP%, dst
    # usually on the user's disk) — a crash mid-copy would leave dst
    # truncated and overwrite a previous good output. (A crash mid-copy
    # here leaves a tmp*.pdf next to dst instead; any other failure
    # tries to delete it.)
    #
    # On Windows always the copy, never the rename: a file renamed out of
    # the private work folder keeps that folder's ACL, turned into
    # explicit, protected entries (measured: D:P(A;;FA;;;SY)(A;;FA;;;BA)
    # (A;;FA;;;OW)), so it would inherit nothing from dst's folder. A file
    # made next to dst inherits from that folder, as any new file there
    # does. Both replace the ACL of a file they overwrite: after the copy
    # it has the one inherited from dst's folder, its own explicit entries
    # gone, as after atomic_pdf_write (measured). Measured cost of the
    # copy: 6 ms at 5 MB, 32 ms at 50 MB, 205 ms at 300 MB.
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.replace(best, dst)
            return before, best_size
    fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=os.path.dirname(dst) or ".")
    os.close(fd)
    try:
        shutil.copyfile(best, tmp)
        os.replace(tmp, dst)
    except Exception:
        with contextlib.suppress(Exception):
            os.unlink(tmp)
        raise
    with contextlib.suppress(Exception):
        os.unlink(best)
    return before, best_size


# ─────────────────────────────────────────────────────────────────────────────
# Theme helpers — for places that need to pick a color without dependency
# injection from MainWindow._dark_mode. Reads the user's `dark_mode`
# preference from the config file (always fresh, ~1ms cost).
# ─────────────────────────────────────────────────────────────────────────────

def is_dark() -> bool:
    """Return the user's current dark-mode preference.
    Defaults to True (the original ship default) when config is missing
    or corrupted."""
    try:
        import json
        from app.i18n import _CONFIG_PATH
        with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
            return bool(json.load(f).get("dark_mode", True))
    except Exception:
        return True


def error_color() -> str:
    """Return the right error/red shade for the current theme. Brighter
    on dark backgrounds, darker on light — so the text stays readable."""
    return "#F87171" if is_dark() else "#DC2626"


def success_color(dark: bool | None = None) -> str:
    """Return the right emerald shade for the current theme: brighter on
    dark backgrounds, deeper on light."""
    if dark is None:
        dark = is_dark()
    return SUCCESS_DARK if dark else SUCCESS_LIGHT


def result_label_style(dark: bool | None = None) -> str:
    """Stylesheet for the green 'result' summary label that compress /
    convert / import tools display after a successful run. Theme-aware
    so the label stays legible after a runtime theme toggle (the old
    hardcoded ``#059669`` was emerald-600, fine on light backgrounds
    but visually loud and slightly off on the dark teal theme)."""
    return (f"font-weight:600; font-size:11pt; color:{success_color(dark)}; "
            "background:transparent; padding:10px 4px;")


# ─────────────────────────────────────────────────────────────────────────────
# Logging + user-friendly error dialogs
# ─────────────────────────────────────────────────────────────────────────────

_logging_initialised = False


def _log_path() -> str:
    """Return the path to the rotating log file (next to the user config)."""
    from app.i18n import _CONFIG_PATH
    return os.path.join(os.path.dirname(_CONFIG_PATH), "pdfapps.log")


def setup_logging() -> None:
    """Configure a rotating file logger at the user-config dir.
    Idempotent — safe to call multiple times."""
    global _logging_initialised
    if _logging_initialised:
        return
    _logging_initialised = True
    try:
        log_path = _log_path()
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=1_000_000, backupCount=2, encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)s [%(name)s] %(message)s"
        ))
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(handler)
    except Exception:
        # Never let logging setup crash the app
        pass


def _warn_with_details(parent, text: str, exc: BaseException) -> None:
    """A warning that names the remedy, the exception in the details pane."""
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(t("msg.warning"))
    box.setText(text)
    box.setDetailedText(f"{type(exc).__name__}: {exc}")
    box.exec()


def show_error(parent, exc: BaseException) -> None:
    """Show a translated, friendly error dialog with collapsible technical
    details. Logs the full exception (with traceback) to the log file,
    except for the four exceptions below: each is logged as a warning with
    no traceback, a file in use or a folder that refused a file with only
    the OS's error codes and the file names, and a refused write with only
    its class, page and checks, never the exception text.

    Replaces the historical pattern:
        QMessageBox.critical(self, t("msg.error"), str(e))
    which dumped raw Python traceback / paths onto the user. The new dialog
    shows a localized "something went wrong" message; the technical detail
    is in the collapsed "Show Details" pane, and the full traceback is in
    the log file at `pdfapps.log` next to the config.

    Three exceptions are routed differently. One is a file Windows will not
    let us read or write (:func:`app.pdf_io.is_file_in_use_error`): a
    warning that names the remedy, the details pane kept. Another is a
    folder that refused a new file in it
    (:func:`app.pdf_io.is_unwritable_folder_error`): the same shape, with
    its own remedy. The last is :class:`WrongPasswordError`. It is not a
    crash: it is a recoverable, self-inflicted and fully understood
    condition whose message is already translated and already addressed to
    the user. Sending it down the generic path showed
    "something went wrong ... the full traceback has been written to the
    log file" as the primary text and hid the real sentence behind
    "Show Details", prefixed with the Python class name. So it gets a
    warning icon, its own message as the primary text, and no details
    pane -- the same shape as the hand-rolled QMessageBox.warning the
    encrypt tool already uses for the identical situation.

    A fourth, :class:`app.page_geometry.PdfSafetyError` (and its
    subclasses), gets that same shape: a write the app refused because it
    could not prove the result (a redaction it could not verify, a page it
    cannot handle safely). Nothing was saved, and the class's
    ``message_key`` says so and names the page. The log gets the class,
    the page and the failed checks only: the exception's chained cause may
    carry text from the page, and the log never holds text a redaction
    removed.
    """
    from PySide6.QtWidgets import QMessageBox

    if isinstance(exc, PdfSafetyError):
        page = exc.page_index + 1
        logging.warning("PDF write refused: %s on page %d (checks: %s)",
                        type(exc).__name__, page,
                        ", ".join(getattr(exc, "checks", ())) or "-")
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(t("msg.warning"))
        box.setText(t(exc.message_key, page=page))
        box.exec()
        return

    if isinstance(exc, WrongPasswordError):
        # A wrong password is expected user input, not a fault: log at
        # warning level and without the traceback, which would otherwise
        # fill the log with stack dumps of a typo.
        logging.warning("Wrong PDF password: %s", exc)
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(t("msg.warning"))
        # str(exc) only: no `type(exc).__name__` prefix, so the dialog
        # never leaks "WrongPasswordError:" to an end user in 8 locales.
        box.setText(str(exc) or t("tool.err.wrong_password"))
        box.exec()
        return

    if is_file_in_use_error(exc):
        # Not a fault either, and the generic text gave no hint of the
        # remedy: the file is open in the viewer or another program (or
        # read-only), and closing it gets past it. Not "save it under
        # another name": a refused read has no other name to use, and
        # most tools hide their output field.
        # The OS's fields only, never str(exc): CodeQL traces a PDF
        # password into the exceptions that reach show_error, and the
        # remedy needs no more than the error codes and the files named.
        logging.warning(
            "File in use: errno=%s winerror=%s filename=%r filename2=%r",
            exc.errno, getattr(exc, "winerror", None),
            exc.filename, exc.filename2,
        )
        _warn_with_details(parent, t("msg.file_in_use"), exc)
        return

    if is_unwritable_folder_error(exc):
        # The folder lets no new file in (no permission to create one):
        # another folder gets past it. The OS's fields only, as above, for
        # the same CodeQL reason.
        logging.warning(
            "Folder not writable: errno=%s winerror=%s filename=%r",
            exc.errno, getattr(exc, "winerror", None), exc.filename,
        )
        _warn_with_details(parent, t("msg.folder_not_writable"), exc)
        return

    # logging.exception() relies on sys.exc_info() being active, but this
    # helper is typically called from a queued slot on the main thread —
    # by then the originating `except` block has already exited and
    # sys.exc_info() is (None, None, None). Pass the exception instance
    # explicitly via exc_info= so the traceback still lands in the log.
    logging.error(
        "UI error surfaced: %s: %s",
        type(exc).__name__, exc, exc_info=exc,
    )
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Critical)
    box.setWindowTitle(t("msg.error"))
    box.setText(t("msg.unexpected"))
    box.setDetailedText(f"{type(exc).__name__}: {exc}")
    box.exec()
