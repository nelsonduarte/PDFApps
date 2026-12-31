"""The explanation under the level list of Compress is never cut.

``QFormLayout`` can place its rows with the heights they have at its natural
width. In a panel narrower than that a text needs more lines, and going from a
level with a short text to one with a longer text left the last lines out.
"""

from __future__ import annotations

import os
from itertools import permutations

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QScrollBar

from app.constants import TOOL_PANEL_MIN_WIDTH
from app.styles import STYLE
from app.tools.compress import TabComprimir

# How many words explain each level, in the order of the list. With the texts
# of the app, whether one needs more lines than another depends on the font.
WORDS = (80, 40, 1)


def _settle() -> None:
    for _ in range(6):
        QApplication.processEvents()


def _needed(label: QLabel) -> int:
    return label.heightForWidth(label.width())


def _scroll_bar(page: TabComprimir) -> QScrollBar:
    return next(area.verticalScrollBar() for area in page.findChildren(QScrollArea)
                if area.widget() is page._inner)


@pytest.fixture
def page(qtbot) -> TabComprimir:
    """Compress as in the smallest window: it scrolls, and is only as wide as
    its content needs. Wider than its viewport, the text was not cut."""
    page = TabComprimir(lambda *_: None)
    qtbot.addWidget(page)
    page._level_full = [f"{name} — {' '.join(['palavra'] * words)}" for name, words
                        in zip(page._level_short, WORDS, strict=True)]
    page.setStyleSheet(STYLE)
    page.show()
    room = page._inner.minimumSizeHint().width() + 2 * _scroll_bar(page).width()
    page.resize(max(TOOL_PANEL_MIN_WIDTH, room), 400)
    _settle()
    return page


@pytest.mark.parametrize("before, after", list(permutations(range(len(WORDS)), 2)))
def test_the_text_is_whole_after_each_change_of_level(page, before, after):
    hint = page._lbl_level_hint
    page.cmb_level.setCurrentIndex(before)
    _settle()
    needed_before = _needed(hint)
    assert _scroll_bar(page).isVisible()

    page.cmb_level.setCurrentIndex(after)
    _settle()

    assert (_needed(hint) > needed_before) is (WORDS[after] > WORDS[before])
    assert hint.height() >= _needed(hint)
    assert hint.geometry().bottom() <= hint.parentWidget().contentsRect().bottom()


def test_the_box_leaves_the_free_space_of_the_page_alone(page):
    page.cmb_level.setCurrentIndex(WORDS.index(1))
    page.resize(page.width(), 780)
    _settle()

    box = page._lbl_level_hint.parentWidget()
    assert not _scroll_bar(page).isVisible()
    assert page._inner.height() > page._inner.sizeHint().height()
    assert box.height() == box.heightForWidth(box.width())
