"""PDFApps – the dialog of the one-time redaction notice.

A thin shell over ``app/redaction_notice.py``, which decides whether it
opens and stores that it was closed.
"""

from __future__ import annotations

import logging

import qtawesome as qta
from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
from shiboken6 import isValid

from app import _browser, redaction_notice
from app.i18n import t

_log = logging.getLogger(__name__)

_LEARN_MORE_ICON = "fa5s.external-link-alt"


class RedactionNoticeDialog(QDialog):
    """Title, text, "Learn more" and "Close". Any way of closing it
    (either button, Esc, the title bar) marks the notice as seen."""

    def __init__(self, parent=None):
        super().__init__(parent)
        version = redaction_notice.FIXED_IN
        title = t("notice.redaction.title", version=version)
        body = t("notice.redaction.body", version=version)
        self.setWindowTitle(t("app.name"))
        self.setWindowFlags(
            self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)
        self.setModal(True)
        # Read out when the dialog opens; the title bar only says PDFApps.
        self.setAccessibleName(title)
        self.setAccessibleDescription(body)
        self.setMinimumWidth(480)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(12)

        self.title_label = QLabel(title)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setWordWrap(True)
        # No colour here: the palette and the QDialog rule of each theme
        # give it, so a theme change needs nothing from this dialog.
        self.title_label.setStyleSheet("font-size: 13pt; font-weight: 700;")
        lay.addWidget(self.title_label)

        self.body_label = QLabel(body)
        self.body_label.setTextFormat(Qt.TextFormat.PlainText)
        self.body_label.setWordWrap(True)
        self.body_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.body_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch()
        learn = t("notice.redaction.learn_more")
        tip = t("notice.redaction.learn_more_tip")
        self.learn_more_btn = QPushButton(learn)
        self.learn_more_btn.setAccessibleName(learn)
        self.learn_more_btn.setAccessibleDescription(tip)
        self.learn_more_btn.setToolTip(tip)
        self.learn_more_btn.setIconSize(QSize(14, 14))
        self.learn_more_btn.clicked.connect(self._learn_more)
        close = t("notice.redaction.close")
        self.close_btn = QPushButton(close)
        self.close_btn.setAccessibleName(close)
        # Enter closes; opening the browser takes a deliberate choice.
        self.close_btn.setDefault(True)
        self.close_btn.clicked.connect(self.accept)
        row.addWidget(self.learn_more_btn)
        row.addWidget(self.close_btn)
        lay.addLayout(row)
        self.setTabOrder(self.learn_more_btn, self.close_btn)
        self.close_btn.setFocus()
        self._refresh_icons()

    def _refresh_icons(self) -> None:
        # The button's own text colour, which each theme's palette sets.
        color = self.palette().color(QPalette.ColorRole.ButtonText)
        self.learn_more_btn.setIcon(qta.icon(_LEARN_MORE_ICON, color=color))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # Qt sizes a window once, from its size hint, then narrows it to
        # two thirds of the screen without asking the wrapped labels for
        # their height again: on a small or scaled screen the end of the
        # text was cut off. Measured offscreen (800 px wide): pt and de.
        need = self.heightForWidth(self.width())
        if need > self.height():
            self.resize(self.width(), need)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.PaletteChange:
            self._refresh_icons()
        super().changeEvent(event)

    def _learn_more(self) -> None:
        url = redaction_notice.LEARN_MORE_URL
        try:
            opened = _browser.open(url)
        except Exception:
            # Learn more closes the notice whatever the browser does: an
            # error here would otherwise leave it open and reach the
            # excepthook's "Unexpected error" box.
            _log.warning("redaction notice: could not open %s", url,
                         exc_info=True)
        else:
            if not opened:
                _log.warning("redaction notice: no browser opened %s", url)
        self.accept()

    def done(self, result: int) -> None:
        # Every way out ends here (accept, reject, Esc, the title bar's
        # close button), and only a notice the user closed counts as seen.
        redaction_notice.mark_seen()
        super().done(result)


def open_notice(parent) -> RedactionNoticeDialog:
    dialog = RedactionNoticeDialog(parent)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    dialog.open()
    return dialog


def open_when_idle(window) -> None:
    """Open the notice over *window* once the event loop runs, so after the
    window is on screen and the files given at startup are open."""
    QTimer.singleShot(
        0, lambda: open_notice(window) if isValid(window) else None)
