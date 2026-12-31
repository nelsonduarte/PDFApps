"""PDFApps – TabComprimir: compress PDF tool."""

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGroupBox, QFormLayout, QComboBox, QLabel, QFileDialog, QMessageBox,
    QProgressDialog,
)
from app.base import BasePage
from app.i18n import t
from app.utils import (section, info_lbl, _compress_pdf,
                        should_suggest_ghostscript,
                        show_error, result_label_style,
                        format_size_localized)
from app.worker import TaskRunner, run_task
from app.constants import DESKTOP, TEXT_SEC
from app.widgets import DropFileEdit


class TabComprimir(BasePage):
    _LEVEL_KEYS = ["extreme", "recommended", "low"]

    def __init__(self, status_fn):
        super().__init__("fa5s.compress-arrows-alt", t("tool.compress.name"),
                         t("tool.compress.desc"),
                         t("tool.compress.btn"), status_fn)
        self._pipeline_supported = True
        f = self._form
        sec_src = section(t("tool.compress.source"))
        f.addWidget(sec_src)
        self.drop_in = DropFileEdit(document=True)
        try: self.drop_in.btn.clicked.disconnect()
        except RuntimeError: pass
        self.drop_in.btn.clicked.connect(self._pick_input)
        self.drop_in.path_changed.connect(self._load_input)
        self.lbl_info = info_lbl()
        f.addWidget(self.drop_in); f.addWidget(self.lbl_info)

        grp = QGroupBox(t("tool.compress.section"))
        gl  = QFormLayout(grp)
        gl.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.cmb_level = QComboBox()
        # Show only the short level name in the combo and the full
        # description below it as a hint that updates with the selection.
        self._level_full = [
            t("tool.compress.extreme"),
            t("tool.compress.recommended"),
            t("tool.compress.low"),
        ]
        self._level_short = [s.split("—")[0].strip() for s in self._level_full]
        self.cmb_level.addItems(self._level_short)
        for i, full in enumerate(self._level_full):
            self.cmb_level.setItemData(i, full, Qt.ItemDataRole.ToolTipRole)
        self.cmb_level.setCurrentIndex(1)
        self.cmb_level.setMinimumContentsLength(10)
        from PySide6.QtWidgets import QSizePolicy
        self.cmb_level.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        gl.addRow(t("tool.compress.level_label"), self.cmb_level)
        self._lbl_level_hint = QLabel("")
        # QFormLayout can place its rows with the heights they have at its
        # natural width. In a narrower panel the text needs more lines, and
        # their room stayed blank below it. An expanding label takes it.
        self._lbl_level_hint.setSizePolicy(QSizePolicy.Policy.Preferred,
                                           QSizePolicy.Policy.MinimumExpanding)
        self._lbl_level_hint.setWordWrap(True)
        self._lbl_level_hint.setStyleSheet(f"color:{TEXT_SEC}; font-size:10pt;")
        gl.addRow("", self._lbl_level_hint)
        def _update_hint(i):
            parts = self._level_full[i].split("—", 1)
            self._lbl_level_hint.setText(parts[1].strip() if len(parts) > 1 else "")
        self.cmb_level.currentIndexChanged.connect(_update_hint)
        _update_hint(self.cmb_level.currentIndex())
        # At the top, or the box would grow too, into the page's free space.
        f.addWidget(grp, 0, Qt.AlignmentFlag.AlignTop)

        sec_out = section(t("tool.compress.output"))
        f.addWidget(sec_out)
        self.drop_out = DropFileEdit(save=True, default_name="compressed.pdf")
        f.addWidget(self.drop_out)

        self.lbl_result = QLabel("")
        self.lbl_result.setStyleSheet(result_label_style())
        f.addWidget(self.lbl_result)
        f.addStretch()
        self._compact_hidden = [sec_src, self.drop_in, self.lbl_info]
        sec_out.setVisible(False)
        self.drop_out.setVisible(False)

    def update_theme(self, dark: bool) -> None:
        super().update_theme(dark)
        from app.constants import _LQ
        sec = TEXT_SEC if dark else _LQ
        try: self.lbl_result.setStyleSheet(result_label_style(dark))
        except RuntimeError: pass  # widget destroyed
        try: self._lbl_level_hint.setStyleSheet(f"color:{sec}; font-size:10pt;")
        except RuntimeError: pass  # widget destroyed

    def _pick_input(self):
        p, _ = QFileDialog.getOpenFileName(self, t("btn.open_pdf"), DESKTOP, t("file_filter.pdf"))
        if p: self._load_input(p)

    def _load_input(self, p: str):
        self.drop_in.blockSignals(True)
        self.drop_in.set_path(p)
        self.drop_in.blockSignals(False)
        if not self._maybe_prompt_password(p):
            self.drop_in.blockSignals(True); self.drop_in.set_path("")
            self.drop_in.blockSignals(False); return
        # Every input gets its own output, and a Save dialog's answer for
        # the one before stops counting: that answer is what lets a run
        # replace its input (BasePage._resolve_output_file). Kept while
        # the field was not empty, it replaced the next input unasked.
        # The output field is not a document field, so MainWindow does not
        # load it into the viewer (see DropFileEdit): the previous run's
        # result is not held open and the next run can replace it.
        base, ext = os.path.splitext(p)
        self.drop_out.clear()
        self.drop_out.set_path(base + "_compressed" + ext)
        size = os.path.getsize(p)
        try:
            r = self._open_reader(p)
            self.lbl_info.setText(t("tool.compress.pages_info", n=len(r.pages),
                                    size=format_size_localized(size / 1024)))
        except Exception as e: self.lbl_info.setText(t("tool.split.error_info", e=e))

    def auto_load(self, path: str):
        if path and not self.drop_in.path(): self._load_input(path)

    def _run(self):
        pdf_path = self.drop_in.path()
        if not pdf_path or not os.path.isfile(pdf_path):
            QMessageBox.warning(self, t("msg.warning"), t("msg.select_valid_pdf")); return
        # Compressing a PDF onto itself is safe, as _compress_pdf writes
        # every pass to a temp file and only then os.replace()s the source,
        # but it has to be deliberate: only a Save dialog's answer for this
        # input may name it (see _load_input).
        out_path = self._resolve_output_file(self.drop_out, pdf_path,
                                             may_replace_input=True)
        if not out_path: return
        level = self._LEVEL_KEYS[self.cmb_level.currentIndex()]
        # Propagate the password captured by _maybe_prompt_password so
        # _compress_pdf can unlock an encrypted source in every pass.
        # Without this the file fell through all passes and raised the
        # misleading "deps_missing" error.
        password = self._pdf_password or None

        progress = QProgressDialog(t("progress.compress.passA"),
                                   t("progress.cancel"), 0, 100, self)
        progress.setWindowTitle(t("progress.compress.title"))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        _stage_labels = {
            "passA":        t("progress.compress.passA"),
            "passB_setup":  t("progress.compress.passB_setup"),
            "passB_save":   t("progress.compress.passB_save"),
            "passC":        t("progress.compress.passC"),
        }

        # Written on the worker thread, read in _on_done: run_task delivers
        # that after do_work has returned.
        fonts_skipped = []

        class _CompressRunner(TaskRunner):
            def do_work(_self):
                def progress_fn(stage, cur=0, tot=0):
                    if _self.is_cancelled():
                        return False
                    if stage == "passB_fonts_skipped":
                        # Not a step of the bar: reporting it as one would
                        # fall into the general case below, which resets
                        # the bar to 0 with an empty label.
                        fonts_skipped.append(True)
                        return True
                    if stage == "passB_images":
                        # PyMuPDF's rewrite_images is a single blocking
                        # call with no per-page callback — emit -1
                        # (busy bar) on entry so the dialog doesn't
                        # appear frozen at 25% for 5–30 s, and emit a
                        # real pct once it returns.
                        if cur < tot:
                            pct = -1
                        else:
                            pct = 65
                        label = t("progress.compress.passB_images",
                                  current=cur, total=tot)
                    else:
                        pct = {"passA": 10, "passB_setup": 20,
                               "passB_save": 70, "passC": 85}.get(stage, 0)
                        label = _stage_labels.get(stage, "")
                    _self.progress.emit(pct, label)
                    return True
                try:
                    return _compress_pdf(pdf_path, out_path, level,
                                         progress_fn=progress_fn,
                                         password=password)
                except ValueError as ve:
                    # "no gain" is a friendly outcome, not an error.
                    # WrongPasswordError is deliberately NOT a ValueError
                    # so it propagates to the real error path (_on_err)
                    # instead of being reported here as "no gain".
                    return ("__no_gain__", str(ve))

        self.action_btn.setEnabled(False)

        def _on_done(result):
            self.action_btn.setEnabled(True)
            if result is None:
                self._status(t("progress.cancelled"))
                return
            if isinstance(result, tuple) and result and result[0] == "__no_gain__":
                before_kb = os.path.getsize(pdf_path) / 1024
                self.lbl_result.setText(f"  {before_kb:.0f} KB")
                self._status(f"ℹ  {t('msg.no_gain')}")
                QMessageBox.information(self, t("msg.no_gain"),
                    t("tool.compress.no_gain", e=result[1]))
                return
            before, after = result
            ratio = (1 - after / before) * 100 if before else 0
            msg = t("tool.compress.done",
                    before=f"{before/1024:.0f}",
                    after=f"{after/1024:.0f}",
                    pct=f"{ratio:.0f}")
            self.lbl_result.setText(msg)
            self._status(f"✔  {msg.strip()}")
            fonts_note = (t("tool.compress.fonts_skipped")
                          if fonts_skipped else "")
            if self._pipeline_active:
                self._pipeline_success(
                    f"{msg}\n{fonts_note}" if fonts_note else msg, out_path)
            else:
                gs_hint = ("\n\n" + t("tool.compress.gs_hint")
                           if should_suggest_ghostscript() else "")
                fonts_line = f"\n\n{fonts_note}" if fonts_note else ""
                QMessageBox.information(self, t("msg.done"),
                    t("msg.pdf_saved", path=out_path) + fonts_line + gs_hint)

        def _on_err(exc):
            self.action_btn.setEnabled(True)
            # Accept either Exception (new TaskRunner contract) or str
            # (legacy callers); route through show_error so users see
            # a friendly translated dialog instead of a raw traceback.
            if not isinstance(exc, BaseException):
                exc = RuntimeError(str(exc))
            show_error(self, exc)

        self._runner = _CompressRunner()
        self._runner_thread = run_task(self, self._runner, progress, _on_done, _on_err)
