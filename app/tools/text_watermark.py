"""PDFApps – TabTextWatermark: tile a text watermark over every page.

While the tool is open the viewer draws the watermark over its pages
(``MainWindow._sync_watermark_preview``); nothing is written to the PDF
it shows. Export flattens every page, watermark included, into a new
file the user names (``app.text_watermark_core.flatten``).
"""

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QGroupBox, QFormLayout, QPlainTextEdit,
                               QFontComboBox, QSpinBox, QLabel, QMessageBox)

from app.base import BasePage
from app.i18n import t
from app.text_watermark_core import WatermarkSpec, flatten
from app.utils import refuse_own_input
from app.widgets import ColorPickerButton


class TabTextWatermark(BasePage):
    spec_changed = Signal()  # the preview must be redrawn

    def __init__(self, status_fn):
        super().__init__("fa5s.tint", t("tool.text_watermark.name"),
                         t("tool.text_watermark.desc"),
                         t("tool.text_watermark.btn"), status_fn)
        f = self._form
        grp = QGroupBox(t("tool.text_watermark.options"))
        form = QFormLayout(grp)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.edit_text = QPlainTextEdit()
        self.edit_text.setPlaceholderText(t("tool.text_watermark.text_hint"))
        self.edit_text.setFixedHeight(80)
        form.addRow(t("tool.text_watermark.text"), self.edit_text)

        self.cmb_font = QFontComboBox()
        form.addRow(t("tool.text_watermark.font"), self.cmb_font)

        self.spin_size = QSpinBox()
        self.spin_size.setRange(8, 300); self.spin_size.setValue(48)
        self.spin_size.setSuffix(" pt")
        form.addRow(t("tool.text_watermark.size"), self.spin_size)

        self.btn_color = ColorPickerButton((0.5, 0.5, 0.5))
        form.addRow(t("tool.text_watermark.color"), self.btn_color)

        self.spin_opacity = QSpinBox()
        self.spin_opacity.setRange(5, 100); self.spin_opacity.setValue(30)
        self.spin_opacity.setSuffix(" %")
        form.addRow(t("tool.text_watermark.opacity"), self.spin_opacity)

        self.spin_gap = QSpinBox()
        self.spin_gap.setRange(0, 500); self.spin_gap.setValue(20)
        self.spin_gap.setSuffix(" pt")
        form.addRow(t("tool.text_watermark.spacing"), self.spin_gap)

        # Export only: file size against sharpness of the flattened pages.
        self.spin_dpi = QSpinBox()
        self.spin_dpi.setRange(72, 600); self.spin_dpi.setValue(150)
        self.spin_dpi.setSuffix(" DPI")
        form.addRow(t("tool.text_watermark.dpi"), self.spin_dpi)
        f.addWidget(grp)

        note = QLabel(t("tool.text_watermark.flatten_note"))
        note.setObjectName("info_lbl"); note.setWordWrap(True)
        f.addWidget(note); f.addStretch()

        for sig in (self.edit_text.textChanged,
                    self.cmb_font.currentFontChanged,
                    self.spin_size.valueChanged,
                    self.btn_color.color_changed,
                    self.spin_opacity.valueChanged,
                    self.spin_gap.valueChanged):
            sig.connect(self.spec_changed)

    def spec(self) -> WatermarkSpec | None:
        """The watermark as set now, or None while there is no text."""
        text = self.edit_text.toPlainText().strip("\n")
        if not text.strip():
            return None
        return WatermarkSpec(text, self.cmb_font.currentFont().family(),
                             self.spin_size.value(),
                             self.btn_color.color_tuple(),
                             self.spin_opacity.value() / 100,
                             self.spin_gap.value())

    def set_compact_mode(self, active: bool, path: str = "") -> None:
        """Nothing to hide: the tool has no source field, it always works
        on the PDF the viewer shows (read at export)."""

    def _run(self):
        viewer = getattr(self.window(), "_viewer", None)
        pdf_path = viewer.current_path() if viewer is not None else ""
        if not pdf_path or not os.path.isfile(pdf_path):
            QMessageBox.warning(self, t("msg.warning"),
                                t("tool.text_watermark.no_doc")); return
        spec = self.spec()
        if spec is None:
            QMessageBox.warning(self, t("msg.warning"),
                                t("tool.text_watermark.no_text")); return
        self._pdf_password = getattr(viewer, "_pdf_password", "")
        # Always asked: the user names every export.
        base = os.path.splitext(os.path.basename(pdf_path))[0]
        out_path = self._prompt_save_as(base + "_watermarked.pdf",
                                        os.path.dirname(pdf_path),
                                        inputs=(pdf_path,))
        if not out_path or refuse_own_input(self, out_path, (pdf_path,)):
            return
        dpi = self.spin_dpi.value()

        def do_work(worker):
            doc = self._open_pymupdf(pdf_path)
            try:
                n = doc.page_count

                def report(done):
                    worker.progress.emit(
                        int(done / n * 100),
                        t("progress.text_watermark.page",
                          current=done, total=n))
                out = flatten(doc, spec, dpi, report, worker.is_cancelled)
                if out is None:
                    return None
                try:
                    self._atomic_pdf_write(out, out_path, sources=[pdf_path],
                                           save_opts={"garbage": 4,
                                                      "deflate": True})
                finally:
                    out.close()
            finally:
                doc.close()
            return out_path

        def on_done(saved):
            self._status(t("tool.text_watermark.status.done",
                           name=os.path.basename(saved)))
            QMessageBox.information(self, t("msg.done"),
                                    t("tool.text_watermark.done", path=saved))

        self._run_background(do_work, total=100,
                             label=t("progress.text_watermark.applying"),
                             on_done=on_done)
