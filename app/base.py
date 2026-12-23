"""PDFApps – BasePage: standard page layout (header + scroll + action bar)."""

import os
import re
import subprocess
import sys
import tempfile
import shutil
from typing import Callable, Iterable

from PySide6.QtCore import Qt, QTimer, Signal
from shiboken6 import isValid
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout,
                               QPushButton, QLabel, QMessageBox)

from app import _exe_paths
from app import pdf_io
from app.constants import DESKTOP, ACCENT, TOOL_PANEL_MIN_WIDTH
from app.i18n import t
from app.utils import (ToolHeader, ActionBar, scrolled, _paint_bg,
                       WrongPasswordError, ask_output_folder, ask_save_path,
                       refuse_own_input)

# Iterable and Callable are referenced via string-typed annotations in
# _atomic_pdf_write / _check_not_same_path; keep them importable so
# tooling that resolves forward refs (e.g. typing.get_type_hints)
# finds the symbols.
__all__ = ["BasePage", "Callable", "Iterable"]


def _breakable(text: str) -> str:
    """Add zero-width spaces where a word-wrapped QLabel may break *text*.

    Qt wraps at spaces, so a long path stays in one piece: it is clipped, and
    its width pushes every other widget in the layout out of the panel.
    """
    with_separators = re.sub(r"([\\/])", "\\1\u200b", text)
    return re.sub(r"[^\s\u200b]{25}", "\\g<0>\u200b", with_separators)


# The toast's own side margins and spacing between buttons.
_TOAST_MARGIN = 8
_TOAST_BUTTON_SPACING = 8


def _toast_row(*buttons) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(_TOAST_BUTTON_SPACING)
    for button in buttons:
        row.addWidget(button)
    row.addStretch(1)
    return row


def _reveal_file(path: str) -> None:
    """Open the OS file manager and highlight the given file when possible.
    Falls back to opening the parent folder on Linux (xdg-open can't select)."""
    try:
        if sys.platform == "win32":
            subprocess.Popen([_exe_paths.windows_path("explorer.exe"),
                              "/select,", os.path.normpath(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path) or "."])
    except OSError:
        pass


def _open_folder(path: str) -> None:
    """Open the folder containing the given file (or the folder itself)."""
    try:
        folder = os.path.dirname(path) if os.path.isfile(path) else path
        if sys.platform == "win32":
            subprocess.Popen([_exe_paths.windows_path("explorer.exe"),
                              os.path.normpath(folder)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
    except OSError:
        pass


class BasePage(QWidget):
    """Standard layout: fixed header + scroll area + action bar."""

    pipeline_done = Signal(str)  # emitted with temp output path
    # A widget's signal that is to re-emit one of this page's signals is
    # connected signal to signal (``button.clicked.connect(self.a_signal)``),
    # never to ``a_signal.emit`` as a Python callable: that wraps it in a
    # hidden QObject whose thread affinity gets garbled on Python 3.14,
    # breaking subsequent signal dispatch from this page (with the toast's
    # former "Save as..." button, pipeline_done.emit appeared to return
    # without invoking any slot).

    def __init__(self, icon, title, desc, action_text, status_fn):
        super().__init__()
        self._status = status_fn
        self.setObjectName("content_area")
        self._pipeline_active = False
        self._pipeline_supported = False  # subclasses set True if they emit pipeline_done
        self._pipeline_tmp_dir: str | None = None
        # Every path _make_pipeline_temp gave in it.
        self._pipeline_results: list[str] = []
        # Password captured by _maybe_prompt_password for the loaded PDF.
        # Persists for the lifetime of one input file so _run can re-open
        # the same PDF (or pymupdf.Document) without re-prompting.
        self._pdf_password: str = ""

        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        page_layout.addWidget(ToolHeader(icon, title, desc))

        # scrollable content
        self._inner = QWidget(); self._inner.setObjectName("scroll_inner")
        self._inner.setMinimumWidth(0)
        self._form  = QVBoxLayout(self._inner)
        self._form.setContentsMargins(24, 20, 24, 20)
        self._form.setSpacing(10)
        scroll_area = scrolled(self._inner)
        scroll_area.setMinimumWidth(0)
        page_layout.addWidget(scroll_area, 1)
        # Allow this page to shrink below its content's natural width — the
        # splitter needs this so the side panel can be made narrow.
        self.setMinimumWidth(0)

        # Widgets hidden when entering "compact mode" (input/output already
        # known from the viewer). Subclasses populate this list during build.
        self._compact_hidden: list = []
        self._compact_active = False
        self._compact_link: QPushButton | None = None

        # fixed action bar
        self._action_bar, self.action_btn = ActionBar(action_text, self._run)
        page_layout.addWidget(self._action_bar)

    def paintEvent(self, event):
        _paint_bg(self)

    def update_theme(self, dark: bool) -> None:
        """Default theme refresh: re-skins the action bar's progress
        strip. Subclasses overriding this should call ``super().update_theme(dark)``
        so the progress strip keeps tracking the theme.
        """
        fn = getattr(self._action_bar, "update_theme", None)
        if callable(fn):
            try: fn(dark)
            except RuntimeError: pass  # widget destroyed

    def _build(self):
        """Subclasses add widgets to self._form here."""

    def _run(self):
        """Main logic called by the action button."""

    def _prompt_save_as(self, default_name: str = "result.pdf",
                        start_dir: str = "", filter_key: str = "file_filter.pdf",
                        inputs=()) -> str:
        """Open a Save File dialog and return the chosen path (or "")."""
        base = start_dir if start_dir and os.path.isdir(start_dir) else DESKTOP
        suggested = os.path.join(base, default_name)
        return ask_save_path(self, t("btn.choose"), suggested, t(filter_key), inputs)

    def _prompt_save_dir(self, start_dir: str = "") -> str:
        """Open a folder picker and return the chosen directory (or "")."""
        base = start_dir if start_dir and os.path.isdir(start_dir) else DESKTOP
        return ask_output_folder(self, t("btn.choose"), base)

    def _resolve_output_file(self, drop_widget, input_path: str = "",
                             filter_key: str = "file_filter.pdf",
                             inputs=None, may_replace_input: bool = False) -> str:
        """Return the output file path, prompting via Save dialog if the
        field is empty or holds a path the document portal would swallow.
        Cancelling that dialog returns "" and leaves the field as it was.
        So does a path that would replace an input: ``inputs``, when the tool
        reads more than ``input_path``. ``may_replace_input`` lifts that for
        a tool whose output is still the same document and that only
        replaces the input once it is done reading it (Compress), and only
        for a path a Save dialog returned (``is_chosen``), which asked
        before replacing it. A field that names an input without that gets
        the Save dialog: the caller resets the field when its input changes,
        so that answer stays the one for the current input.
        In pipeline mode, returns a temp file path instead of prompting, or
        "" once ``show_error`` has said why its folder could not be made."""
        # Pipeline mode: save to temp file, skip dialog
        if self._pipeline_active:
            try:
                return self._make_pipeline_temp(input_path, drop_widget)
            except OSError as exc:
                # The tools call this before their own try, so the error
                # (no space left, a temp dir with no write permission) left
                # _run for sys.excepthook's untranslated crash box. Resolved
                # at call time like _run_background's: one patch target.
                from app.utils import show_error
                show_error(self, exc)
                return ""
        inputs = (input_path,) if inputs is None else tuple(inputs)
        out = drop_widget.path()
        # A phantom stays in the field until the dialog answers: its name is
        # what the next dialog suggests after a Cancel, and what OCR's format
        # switch rewrites.
        phantom = out if drop_widget.is_portal_phantom() else ""
        if out and not phantom:
            if not may_replace_input:
                return "" if refuse_own_input(self, out, inputs) else out
            if drop_widget.is_chosen() or not pdf_io.resolves_to_any(out, inputs):
                return out
            # Not the other tools' warning: it says to choose another name,
            # and Compress's field is hidden, so the run would only end in
            # it again. The dialog is the one place left to choose.
        default_name = getattr(drop_widget, "_default", "") or "result.pdf"
        if input_path:
            base, ext = os.path.splitext(os.path.basename(input_path))
            stem, sfx = os.path.splitext(default_name)
            if sfx:
                default_name = base + "_" + stem + sfx
        start_dir = os.path.dirname(input_path) if input_path else ""
        if phantom:
            # The field's name carries what the tool worked out (suffix,
            # OCR's .txt), unless it is left over from an earlier input.
            if os.path.dirname(phantom) == start_dir:
                default_name = os.path.basename(phantom)
            else:
                default_name = (os.path.splitext(default_name)[0]
                                + os.path.splitext(phantom)[1])
        return self._ask_output_file(drop_widget, default_name, start_dir,
                                     filter_key, inputs, may_replace_input)

    def _ask_output_file(self, drop_widget, default_name: str, start_dir: str,
                         filter_key: str, inputs,
                         may_replace_input: bool = False) -> str:
        """The Save dialog's answer, in the field if it can be written."""
        out = self._prompt_save_as(default_name, start_dir, filter_key, inputs)
        if not out:
            return ""
        if not may_replace_input and refuse_own_input(self, out, inputs):
            return ""
        drop_widget.set_chosen_path(out)
        return out

    def _make_pipeline_temp(self, input_path: str, drop_widget=None) -> str:
        """A new temp file path for a pipeline result, in a folder of its
        own inside this page's temp dir.

        The page's one dir holds the results it makes in every tab, and the
        name comes from the input's: with the file straight in that dir, two
        tabs whose inputs share a name got the same path, and the second run
        wrote over the first tab's unsaved result (on Windows it failed
        instead, the first tab's viewer holding the file open). The folder
        keeps every result's path apart and its name as before: the
        viewer's header, the status bar and the next run's name show it.

        The page's dir is made again when it is gone: it lives until the
        last tab's result is saved or discarded, long enough for something
        outside the app (a temp cleaner) to delete it. It is made anew by
        ``mkdtemp``, as the first time, so owner-only (0o700): ``makedirs``
        at the old path would give it the umask's mode.

        A folder that cannot be made raises OSError, which
        ``_resolve_output_file`` shows.
        """
        if self._pipeline_tmp_dir is None or not os.path.isdir(self._pipeline_tmp_dir):
            self._pipeline_tmp_dir = pdf_io.make_pipeline_folder()
            self._pipeline_results = []
        default_name = (getattr(drop_widget, "_default", "") or "result.pdf") if drop_widget else "result.pdf"
        if input_path:
            base, ext = os.path.splitext(os.path.basename(input_path))
            stem, sfx = os.path.splitext(default_name)
            if sfx:
                default_name = base + "_" + stem + sfx
        folder = tempfile.mkdtemp(prefix="", dir=self._pipeline_tmp_dir)
        self._pipeline_results.append(os.path.join(folder, default_name))
        return self._pipeline_results[-1]

    def _pipeline_success(self, message: str, out_path: str) -> None:
        """Call after a successful tool run in pipeline mode:
        shows a toast that stays (``persistent``) and emits the
        pipeline_done signal. The result is saved through the window's
        Save (the top bar's button, Ctrl+S), not from the toast."""
        self._show_toast(message, out_path, persistent=True)
        self.pipeline_done.emit(out_path)

    def cleanup_pipeline(self) -> "tuple[str, list[str]] | None":
        """Remove temp files created during pipeline. When some would not
        go, returns what ``give_up_pipeline`` does, for the window to try
        again: this page keeps no trace of the folder either way."""
        if self._pipeline_tmp_dir and os.path.isdir(self._pipeline_tmp_dir):
            shutil.rmtree(self._pipeline_tmp_dir, ignore_errors=True)
            left = self.give_up_pipeline()
            if left and os.path.lexists(left[0]):
                return left
        return None

    def give_up_pipeline(self) -> "tuple[str, list[str]] | None":
        """Forget this page's temp folder without deleting it: the next
        result goes in a new one. Returns it with the results made in it,
        or None when there is none."""
        folder, results = self._pipeline_tmp_dir, self._pipeline_results
        self._pipeline_tmp_dir, self._pipeline_results = None, []
        return (folder, results) if folder else None

    def set_compact_mode(self, active: bool, path: str = "") -> None:
        """Hide source/output boilerplate when the input PDF is implicit
        (e.g. coming from the viewer with a loaded document)."""
        # Pre-load the source path if provided
        if active and path:
            fn = getattr(self, "auto_load", None)
            if callable(fn):
                fn(path)

        for w in self._compact_hidden:
            try:
                w.setVisible(not active)
            except RuntimeError:
                pass  # widget destroyed

        # Lazily create the small "Change source..." link the first time we
        # enter compact mode.
        if active and self._compact_link is None:
            link = QPushButton("← " + t("compact.change_source"))
            link.setObjectName("compact_link")
            link.setFlat(True)
            link.setCursor(Qt.CursorShape.PointingHandCursor)
            link.setStyleSheet(
                f"QPushButton#compact_link {{ color:{ACCENT}; border:none; "
                f"background:transparent; padding:2px 4px; text-align:left; }}"
                f"QPushButton#compact_link:hover {{ text-decoration: underline; }}"
            )
            # R6 O2: guard against the page being destroyed between the
            # Qt click queueing and the slot actually running. PySide6
            # has no QPointer, so use shiboken6.isValid() — without it
            # the lambda may touch a dead C++ QWidget and crash with
            # "Internal C++ object already deleted". The lambda is the
            # only callback installed here, so cost is one isValid call
            # per compact-mode exit.
            link.clicked.connect(
                lambda: self.set_compact_mode(False) if isValid(self) else None)
            self._form.insertWidget(0, link)
            self._compact_link = link

        if self._compact_link is not None:
            self._compact_link.setVisible(active)

        self._compact_active = active
        self._pipeline_active = active and self._pipeline_supported

    def _show_toast(self, message: str, file_path: str = "",
                    persistent: bool = False) -> None:
        """Show a success toast above the action bar, with 'Open file' /
        'Open folder' buttons when ``file_path`` exists.

        ``persistent`` (pipeline mode) keeps it until the next toast; any
        other toast hides itself after 8 s. It has no Save: the window's
        Save (the top bar's button, Ctrl+S) is the only one."""
        import os
        # Remove previous toast if any
        old = getattr(self, "_toast_widget", None)
        if old:
            old.setParent(None); old.deleteLater()

        toast = QWidget(); toast.setObjectName("toast")
        toast.setStyleSheet(
            "#toast { background: #065F46; border: 1px solid #10B981; "
            "border-radius: 8px; padding: 8px 12px; }"
            "#toast QLabel { color: white; font-size: 10pt; background: transparent; }"
            "#toast QPushButton { color: #A7F3D0; border: none; background: transparent; "
            "font-size: 10pt; text-decoration: underline; padding: 0 4px; }"
            "#toast QPushButton:hover { color: white; }")
        # A column: the panel is 320 to 600 px wide, so the message wraps on
        # lines of its own above the buttons, and the two buttons share a
        # row only when they fit in it (below).
        col = QVBoxLayout(toast)
        col.setContentsMargins(_TOAST_MARGIN, 4, _TOAST_MARGIN, 4); col.setSpacing(4)
        label = QLabel(_breakable(f"✔ {message}"))
        label.setWordWrap(True)
        col.addWidget(label)
        file_row = None
        if file_path and os.path.exists(file_path):
            btn_file = QPushButton(t("toast.open_file"))
            btn_file.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_file.clicked.connect(lambda: _reveal_file(file_path))
            btn_folder = QPushButton(t("toast.open_folder"))
            btn_folder.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_folder.clicked.connect(lambda: _open_folder(file_path))
            file_row = _toast_row(btn_file, btn_folder)
            col.addLayout(file_row)

        # Insert above action bar
        layout = self.layout()
        idx = layout.indexOf(self._action_bar)
        layout.insertWidget(idx, toast)
        self._toast_widget = toast
        # Only now: the sizes depend on the stylesheet, which reaches the
        # buttons once they are inside the toast. On one line that does not
        # fit, the panel's minimum width would grow to make room.
        if file_row is not None and (
                btn_file.sizeHint().width() + btn_folder.sizeHint().width()
                + _TOAST_BUTTON_SPACING + 2 * _TOAST_MARGIN > TOOL_PANEL_MIN_WIDTH):
            file_row.removeWidget(btn_folder)
            col.addLayout(_toast_row(btn_folder))
        # In pipeline mode (persistent=True) the toast carries what the
        # status bar does not: the tool's own message (Compress's note on
        # fonts it did not optimise), which the window's pipeline.applied
        # replaces there, and the Open buttons. Don't auto-hide it — the
        # user needs time to notice and click. In plain
        # "operation done" mode the toast is just confirmation, so the
        # original 8 s auto-hide is fine. Guard the timer: if a newer
        # toast already deleteLater'd this one, the lambda must not
        # touch the dead C++ object. PySide6 has no QPointer, so use
        # shiboken6.isValid() to check liveness.
        if not persistent:
            QTimer.singleShot(
                8000, lambda t=toast: t.setVisible(False) if isValid(t) else None)

    def _resolve_output_dir(self, drop_widget, input_path: str = "") -> str:
        """Return the output directory, prompting via folder picker if the
        field is empty or holds a folder the document portal would swallow.
        Cancelling the picker returns "" and leaves the field as it was."""
        out = drop_widget.path()
        if out and not drop_widget.is_portal_phantom():
            return out
        start_dir = os.path.dirname(input_path) if input_path else ""
        out = self._prompt_save_dir(start_dir)
        if out:
            drop_widget.set_chosen_path(out)
        return out

    # ── overwrite confirmation ─────────────────────────────────────────────
    #
    # Opt-in: only the tools that call these helpers ask before replacing
    # an existing output. ``_resolve_output_file`` / ``_resolve_output_dir``
    # never ask, so the tools that still call them keep replacing it.

    OVERWRITE_REPLACE = "replace"
    OVERWRITE_RENAME = "rename"
    OVERWRITE_CANCEL = "cancel"

    def _ask_overwrite(self, existing: "list[str]", *,
                       folder: bool = False) -> str:
        """Ask what to do about output file(s) that already exist.

        ``existing`` is the non-empty list of clashing paths; with
        ``folder=True`` they are files inside one output folder and the
        second button offers another folder instead of another name.
        Returns one of ``OVERWRITE_REPLACE`` / ``OVERWRITE_RENAME`` /
        ``OVERWRITE_CANCEL``. Closing the box (Escape, the title-bar X)
        counts as cancel; so does a box that returns without any button
        clicked, so nothing is ever replaced by default.
        """
        first = existing[0]
        name = os.path.basename(first)
        where = os.path.normpath(os.path.dirname(first) or ".")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(t("overwrite.title"))
        if folder:
            box.setText(t("overwrite.folder_text", folder=where,
                          n=len(existing), name=name))
        else:
            box.setText(t("overwrite.file_text", folder=where, name=name))
        replace_btn = box.addButton(t("overwrite.replace"),
                                    QMessageBox.ButtonRole.DestructiveRole)
        other_btn = box.addButton(
            t("overwrite.choose_folder" if folder else "overwrite.choose_name"),
            QMessageBox.ButtonRole.ActionRole)
        cancel_btn = box.addButton(t("btn.cancel"),
                                   QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.setEscapeButton(cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()  # parented to the page: would live as long as it
        if clicked is replace_btn:
            return self.OVERWRITE_REPLACE
        if clicked is other_btn:
            return self.OVERWRITE_RENAME
        return self.OVERWRITE_CANCEL

    def _resolve_output_file_guarded(self, drop_widget, input_path: str = "",
                                     filter_key: str = "file_filter.pdf",
                                     inputs=None) -> str:
        """``_resolve_output_file`` that never replaces a file silently.

        Returns the path to write, or ``""`` to abort the run. Asks
        through ``_ask_overwrite`` when the resolved path already exists,
        unless a Save dialog asked about replacing it for this very run:
        the one this call opens (empty field, or "Choose another name"),
        or the field's own "Save as" button since the previous run. That
        last answer is consumed here, so the run after it asks again: by
        then the file on disk is the one the previous run wrote, or one
        the user has edited since, not the one the dialog asked about.
        Pipeline temp outputs never ask.
        """
        if self._pipeline_active:
            return self._resolve_output_file(drop_widget, input_path, filter_key)
        # A phantom gets the Save dialog below, which asks for itself; the
        # file that would clash with it may not even exist on the host.
        prefilled = bool(drop_widget.path()) and not drop_widget.is_portal_phantom()
        confirmed = self._take_confirmed(drop_widget)
        out = self._resolve_output_file(drop_widget, input_path, filter_key, inputs)
        if not out:
            return ""
        if not prefilled:
            # _resolve_output_file just took it from the Save dialog.
            return out
        if confirmed or not os.path.lexists(out):
            return out
        answer = self._ask_overwrite([out])
        if answer == self.OVERWRITE_REPLACE:
            return out
        if answer != self.OVERWRITE_RENAME:
            return ""
        return self._ask_output_file(
            drop_widget, os.path.basename(out), os.path.dirname(out), filter_key,
            (input_path,) if inputs is None else tuple(inputs))

    def _guard_folder_outputs(self, drop_widget, out_dir: str,
                              names: "Iterable[str]") -> str:
        """Check that writing ``names`` into ``out_dir`` replaces nothing
        the user has not agreed to replace.

        Returns the folder to write into (``out_dir``, or another one
        the user picked), or ``""`` to abort the run. A folder picker
        does not ask about the files inside it, so a newly picked
        folder is checked again.
        """
        names = list(names)
        while True:
            clashes = [os.path.join(out_dir, n) for n in names
                       if os.path.lexists(os.path.join(out_dir, n))]
            if not clashes:
                return out_dir
            answer = self._ask_overwrite(clashes, folder=True)
            if answer == self.OVERWRITE_REPLACE:
                return out_dir
            if answer != self.OVERWRITE_RENAME:
                return ""
            new = self._prompt_save_dir(out_dir)
            if not new:
                return ""
            drop_widget.set_chosen_path(new)
            out_dir = new

    @staticmethod
    def _take_confirmed(drop_widget) -> bool:
        take = getattr(drop_widget, "take_confirmed", None)
        return bool(take()) if callable(take) else False

    # ── encrypted-PDF helpers ──────────────────────────────────────────────

    def _maybe_prompt_password(self, path: str) -> bool:
        """If the PDF at `path` is encrypted, prompt the user; on success
        store the password on `self._pdf_password` and return True. Plain
        PDFs return True with the password cleared. Returns False if the
        user cancelled the prompt — caller should abort the load.

        If a password is already stored (e.g. propagated from the viewer
        in compact mode), it is tried silently first. Only if it fails
        is the user prompted.

        The value stored is the exact candidate spelling that
        authenticated (see :mod:`app.pdf_password`); it is never
        canonicalised. Normalising it here is what used to make every
        tool reject a password the viewer had just accepted.

        Post-condition relied on elsewhere: on ``True``,
        ``self._pdf_password`` is a spelling that opens *this* file, so
        the ~20 bare ``doc.authenticate(self._pdf_password)`` /
        ``reader.decrypt(...)`` calls downstream (convert, ocr, nup,
        page_numbers, the editor and viewer canvases, the thumbnail
        worker, presentation mode) need no candidate expansion of their
        own. That only holds while this method — or an equivalent
        re-anchor such as :func:`app.pdf_password.resolve_file_password`
        — runs upstream of them on the same path. A new load path that
        stores a raw typed password without re-anchoring silently
        reintroduces the original bug at every one of those sites.
        """
        from app.pdf_password import authenticate_pymupdf
        try:
            import pymupdf
            doc = pymupdf.open(path)
        except Exception:
            return True  # let downstream surface its own error
        try:
            if not doc.needs_pass:
                self._pdf_password = ""
                return True
            if self._pdf_password:
                winner = authenticate_pymupdf(doc, self._pdf_password)
                if winner is not None:
                    # Re-anchor the cache on the spelling that worked so
                    # the ~30 raw ``self._pdf_password`` reads under
                    # tools/ and the render jobs all hash the same bytes.
                    self._pdf_password = winner
                    return True
        finally:
            doc.close()
        from app.utils import prompt_pdf_password
        ok, pwd = prompt_pdf_password(path, self)
        if not ok:
            return False
        self._pdf_password = pwd
        return True

    def _open_reader(self, path: str):
        """Open a pypdf PdfReader, decrypting with the stored password if
        the file is encrypted.

        The cached password is expanded into candidate spellings and each
        one is offered to :meth:`pypdf.PdfReader.decrypt` as raw UTF-8
        ``bytes`` first — pypdf's ``bytes`` branch skips its SASLprep /
        Latin-1 encoding, which is what makes this agree byte-for-byte
        with :meth:`_open_pymupdf`. See :mod:`app.pdf_password`.

        Deliberately does *not* write the winning candidate back to
        ``self._pdf_password``: this runs inside ``_run_background``
        workers, and re-expanding a handful of candidates is cheaper than
        making the cache attribute a cross-thread mutable.
        """
        from app.pdf_password import decrypt_pypdf
        from pypdf import PdfReader
        r = PdfReader(path)
        if r.is_encrypted and self._pdf_password:
            # R11-M4: pypdf returns 0 on a wrong password and silently
            # exposes a reader with zero accessible pages — every
            # downstream tool then writes an empty PDF. Raise instead.
            if decrypt_pypdf(r, self._pdf_password) is None:
                raise WrongPasswordError(t("tool.err.wrong_password"))
        return r

    def _open_pymupdf(self, path: str):
        """Open a PyMuPDF Document, authenticating with the stored
        password if needed.

        Same candidate expansion as :meth:`_open_reader`, and the same
        no-writeback rule. MuPDF hashes the raw UTF-8 bytes of the string
        for R>=5, so passing the candidate ``str`` here and its
        ``.encode("utf-8")`` there feeds both engines identical bytes.
        """
        from app.pdf_password import authenticate_pymupdf
        import pymupdf
        doc = pymupdf.open(path)
        if doc.needs_pass and self._pdf_password:
            # PyMuPDF's authenticate() returns a falsy value (0) on a
            # wrong password and leaves the document locked — mirror
            # _open_reader and raise instead of handing back a Document
            # whose pages can't be read.
            if authenticate_pymupdf(doc, self._pdf_password) is None:
                raise WrongPasswordError(t("tool.err.wrong_password"))
        return doc

    def _clear_pdf_password(self) -> None:
        """Best-effort wipe of the cached PDF password from memory.

        Thin wrapper around :func:`app.utils.wipe_pdf_password` so every
        close / reload path (closeEvent, ``_close_pdf``, loading a
        different file) can drop the cached password uniformly. See the
        helper docstring for the immutability caveat.
        """
        from app.utils import wipe_pdf_password
        wipe_pdf_password(self)

    # ── safe PDF writer ────────────────────────────────────────────────────

    @staticmethod
    def _check_not_same_path(dst: str,
                             sources: "Iterable[str] | None" = None) -> None:
        """Raise RuntimeError if ``dst`` resolves to any of ``sources``.

        Shared invariant for every tool that takes a PDF in and writes
        a result back to disk: if the user picks the same path for
        input and output, opening the output for writing truncates the
        input before the writer's lazy stream reads complete and we
        get silent dataloss + corrupted output.

        Thin wrapper around :func:`app.pdf_io.check_not_same_path`
        (R3): the logic now lives in the low-level ``pdf_io`` module so
        the visual editor can reuse the exact same guard without
        importing this Qt-heavy page base. Kept as a ``@staticmethod``
        so ``BasePage._check_not_same_path`` / ``self._check_not_same_path``
        call sites and the unit tests stay unchanged.
        """
        pdf_io.check_not_same_path(dst, sources)

    @staticmethod
    def _atomic_pdf_write(writer, dst: str, *,
                          sources: "Iterable[str] | None" = None,
                          save_opts: "dict | None" = None,
                          verify: "Callable[[str], object] | None" = None,
                          ) -> None:
        """Write a PdfWriter (pypdf) or pymupdf.Document to ``dst`` atomically.

        Thin wrapper around :func:`app.pdf_io.atomic_pdf_write` (R3):
        the tempfile + ``os.replace`` + same-source-guard logic now
        lives in the low-level ``pdf_io`` module so ``TabEditar._run``
        reuses the identical write path instead of duplicating it.
        Kept as a ``@staticmethod`` whose arguments keep their names and
        defaults, so the ~20 ``self._atomic_pdf_write`` /
        ``BasePage._atomic_pdf_write`` call sites and the regression
        tests are untouched. ``verify`` (keyword only, default None) is
        passed through: it checks the temporary file before it replaces
        ``dst`` (see :func:`app.pdf_io.atomic_pdf_write`).

        The two defensive layers are unchanged:

        1. Reject up-front if ``dst`` resolves to any path in
           ``sources`` (via ``os.path.realpath``) — this catches the
           "user picked the same path for input and output" case which
           was producing corrupt output + losing the original.

        2. Write to a same-directory tempfile and atomically rename to
           ``dst`` via :func:`os.replace` (works on POSIX and Windows).

        ``writer`` may be a pypdf ``PdfWriter`` (uses ``writer.write(fh)``)
        or a PyMuPDF ``pymupdf.Document`` (uses ``writer.save(tmp)``).
        Anything else with a ``.write(fh)`` method is accepted. The
        writer is left OPEN (BasePage tools never save back onto the
        input handle); the editor opts into ``close_writer`` directly
        via ``pdf_io.atomic_pdf_write``.

        Raises :class:`RuntimeError` with a translated message when the
        same-source check fails; the caller's existing ``show_error``
        path surfaces it as a friendly dialog.
        """
        pdf_io.atomic_pdf_write(writer, dst, sources=sources,
                                save_opts=save_opts, verify=verify)

    # ── background-task helper ────────────────────────────────────────────

    def _run_background(self, do_work_fn, total: int, label: str,
                        on_done=None, on_err=None,
                        cancelled_status: str = "") -> None:
        """Run `do_work_fn(worker)` in a QThread with a progress dialog.

        do_work_fn receives the TaskRunner so it can emit
        `worker.progress.emit(pct, label)` and check
        `worker.is_cancelled()`. Returning None signals cancel.

        Connections are routed back to the main thread:
            - on_done(result)  → success path
            - on_err(exc)      → exception path (default: show_error friendly dialog)
        Disables the action button while the task is running.
        """
        from PySide6.QtCore import Qt as _Qt
        from PySide6.QtWidgets import QProgressDialog
        from app.worker import TaskRunner, run_task
        from app.utils import show_error

        progress = QProgressDialog(label, t("progress.cancel"), 0, total, self)
        progress.setWindowModality(_Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        class _Run(TaskRunner):
            def do_work(_self):
                return do_work_fn(_self)

        self.action_btn.setEnabled(False)

        def _wrap_done(r):
            self.action_btn.setEnabled(True)
            if r is None:
                self._status(cancelled_status or t("progress.cancelled"))
                return
            if on_done:
                on_done(r)

        def _wrap_err(exc):
            # `exc` is the Exception instance emitted by TaskRunner.run()
            # via Signal(object). Legacy callers may still emit a plain
            # str; wrap that in a RuntimeError so show_error() always
            # receives a BaseException.
            if not isinstance(exc, BaseException):
                exc = RuntimeError(str(exc))
            self.action_btn.setEnabled(True)
            if on_err:
                on_err(exc)
            else:
                # Route the default error path through show_error so
                # users get a friendly translated dialog with collapsible
                # technical details + a file log entry, instead of the
                # raw str(exception) traceback dumped in a QMessageBox.
                show_error(self, exc)

        # Keep the runner + thread alive until they finish — Qt owns them
        # but Python may garbage-collect the wrapping objects otherwise.
        self._bg_runner = _Run()
        self._bg_thread = run_task(self, self._bg_runner, progress,
                                   _wrap_done, _wrap_err)

    def _running_workers(self) -> list:
        """(runner, thread) of each background task still running."""
        running = []
        for runner_attr, thread_attr in (("_runner", "_runner_thread"),
                                          ("_bg_runner", "_bg_thread")):
            runner = getattr(self, runner_attr, None)
            thread = getattr(self, thread_attr, None)
            if thread is None:
                continue
            try:
                if not isValid(thread) or not thread.isRunning():
                    continue
            except RuntimeError:
                continue
            running.append((runner, thread))
        return running

    def has_running_workers(self) -> bool:
        """Whether a task of this page is still running, cancelling none.

        For the self-update, which must not end a task the user started:
        :meth:`wait_for_workers` would cancel it.
        """
        return bool(self._running_workers())

    def wait_for_workers(self, timeout_ms: int = 2000) -> None:
        """Cancel any active background workers and wait for them to
        finish. Called by the main window's closeEvent so QThreads
        are not destroyed while do_work() is still running — Qt
        otherwise emits 'QThread: Destroyed while thread is still
        running' and may crash.

        Implementation note: we don't call `thread.wait()`. The
        runner's `finished` signal is delivered via QueuedConnection
        to a closure on the main thread; if we block here, the
        closure never runs, and Qt then teardown-deletes the runner
        (via `thread.finished -> runner.deleteLater` direct-connected
        on the worker thread) — at which point the main-thread queued
        slot is silently discarded because its sender is gone.
        Instead we cancel + pump events: the normal flow (finished →
        _final → thread.quit) gets to run, the worker exits cleanly,
        and on_done/_drain fire while the page is still valid."""
        from PySide6.QtCore import QCoreApplication, QEventLoop
        import time

        threads = []
        for runner, thread in self._running_workers():
            # cancel() is best-effort — blocking calls inside do_work
            # only honour it at the next checkpoint.
            if runner is not None and isValid(runner):
                try: runner.cancel()
                except Exception: pass
            threads.append(thread)
        if not threads:
            return
        deadline = time.monotonic() + timeout_ms / 1000
        flags = QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents
        while time.monotonic() < deadline:
            still_running = False
            for thread in threads:
                try:
                    if isValid(thread) and thread.isRunning():
                        still_running = True
                        break
                except RuntimeError:
                    pass
            if not still_running:
                break
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                break
            # Pump events for up to 50 ms — gives the queued
            # runner.finished slot a chance to run _final, which
            # calls thread.quit() and lets the worker exit cleanly.
            QCoreApplication.processEvents(flags, min(50, remaining_ms))
        # Out of time, and the app ends all the same. A task that ends
        # after the window closed has nowhere to put its result, and an
        # error box would keep the app running with no window.
        for runner, _thread in self._running_workers():
            if runner is not None:
                runner.abandoned = True
