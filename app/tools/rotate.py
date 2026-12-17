"""PDFApps – TabRotar: rotate PDF pages tool.

Rotate works only on the document open in the viewer, never on a file of
its own: the window binds a document source (``bind_document_source``)
that the page reads at every click, so a click acts on the active tab as
it is then, and the result goes back with the viewer that asked for it
(``rotation_done``). A path kept in the page went stale when the active
tab or its document changed: the next click rotated another tab's PDF,
or, after a Save had deleted the working copy it named, refused to run.

Rotate shows no toast: the status bar says what happened. The window turns
the Rotate button on and off as the active tab gains or loses a document
(``on_document_state``); a click still reads the tab itself.
"""

from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QGroupBox, QFormLayout, QLineEdit, QComboBox, QMessageBox,
)
from pypdf import PdfReader, PdfWriter

from app.base import BasePage
from app.i18n import t
from app.pdf_password import decrypt_pypdf
from app.utils import WrongPasswordError, parse_pages, show_error


@dataclass(frozen=True)
class RotationResult:
    """One click's result: the viewer of the tab that asked, which the
    window shows it in (it may no longer be the current tab), and the new
    working copy."""
    viewer: object
    path: str


def _open_source(path: str, password: str) -> PdfReader:
    """``BasePage._open_reader`` with the password of the viewer read at the
    click, not the page's ``_pdf_password``: the window sets that one only
    when the tool opens, and it is another tab's after a tab change."""
    reader = PdfReader(path)
    # A wrong password leaves a reader with no pages, and the result would
    # be an empty PDF: raise instead, as _open_reader does.
    if reader.is_encrypted and password and decrypt_pypdf(reader, password) is None:
        raise WrongPasswordError(t("tool.err.wrong_password"))
    return reader


class TabRotar(BasePage):
    rotation_done = Signal(object)  # a RotationResult
    # MainWindow does not open this page without a document in the active
    # tab (MainWindow._may_open_tool).
    requires_document = True

    def __init__(self, status_fn):
        super().__init__("fa5s.sync-alt", t("tool.rotate.name"),
                         t("tool.rotate.desc"),
                         t("tool.rotate.btn"), status_fn)
        self._pipeline_supported = True
        self._doc_source = None
        f = self._form
        grp = QGroupBox(t("tool.rotate.options"))
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.edit_pages = QLineEdit()
        self.edit_pages.setPlaceholderText(t("tool.rotate.pages_hint"))
        self.cmb_angle = QComboBox()
        self.cmb_angle.addItems([t("tool.rotate.90"), t("tool.rotate.180"), t("tool.rotate.270")])
        form.addRow(t("tool.rotate.pages_label"), self.edit_pages)
        form.addRow(t("tool.rotate.angle_label"), self.cmb_angle)
        f.addWidget(grp); f.addStretch()

    def on_document_state(self, has_document: bool) -> None:
        """Whether the active tab has a document, from the window
        (``MainWindow._refresh_tool_document_state``): Rotate needs one.
        Only the button follows it."""
        self.action_btn.setEnabled(has_document)

    def bind_document_source(self, source) -> None:
        """``source()`` answers the active tab's document, or None when the
        tab has none. Called at every click, never cached."""
        self._doc_source = source

    def set_compact_mode(self, active: bool, path: str = "") -> None:
        # Not BasePage's: there is no source field to fill or hide, and no
        # "Change source" link to offer, since the source is always the
        # active tab's document.
        self._compact_active = bool(active and path)
        self._pipeline_active = self._compact_active and self._pipeline_supported

    def _run(self):
        ref = self._doc_source() if self._doc_source is not None else None
        if ref is None:
            QMessageBox.warning(self, t("msg.warning"), t("msg.open_pdf_first")); return
        angle = {0: 90, 1: 180, 2: 270}[self.cmb_angle.currentIndex()]
        # The pages are counted by the reader whose pages the writer below
        # copies, before any temp folder is made. Not the viewer's count:
        # that is MuPDF's, which differs from pypdf's on a page tree whose
        # /Count is wrong; with it, "all" would leave pages unrotated and a
        # page the file has would be refused.
        try:
            reader = _open_source(ref.path, ref.password)
            total = len(reader.pages)
            txt = self.edit_pages.text().strip()
            pages = parse_pages(txt, total) if txt else list(range(total))
        except Exception as e:
            show_error(self, e); return
        # Named after the original, not after the working copy the tab
        # shows: named after the copy, the name grew at every click.
        try:
            out_path = self._make_pipeline_temp(ref.original)
        except OSError as exc:
            show_error(self, exc); return
        try:
            w = PdfWriter()
            for i, page in enumerate(reader.pages):
                if i in pages: page.rotate(angle)
                w.add_page(page)
            self._atomic_pdf_write(w, out_path, sources=[ref.path])
            self.rotation_done.emit(RotationResult(ref.viewer, out_path))
        except Exception as e: show_error(self, e)
