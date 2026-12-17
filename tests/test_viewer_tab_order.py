"""Viewer tabs keep their order, and each shows and closes its own document.

A tab's index in ``MainWindow._tab_bar`` is also its index in
``_viewers`` and ``_viewer_stack``, which code across ``MainWindow``
relies on (for example ``_on_tab_changed`` and ``_close_tab``), and
nothing handles ``tabMoved``, so a tab dragged elsewhere would show, and
close, another tab's document. Dragging stays off until tab reordering is
supported (redesign step I10).

Closing a tab keeps the highlighted tab on the panel shown, which is the
one ``_viewer`` gives, Ctrl+S saves and the zoom bar zooms. ``_close_tab``
took the tab out of the bar before the panel out of the stack, and closing
a tab two or more places left of the current one left the stack one tab
left of the bar.

The window is built by ``_window`` from ``test_overwrite_characterization``:
the config in ``tmp_path``, no update check and no single-instance server.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStyle, QTabBar
from test_overwrite_characterization import (  # noqa: F401
    _close_window,
    _make_pdf,
    _window,
    env,
)
from test_portal_phantom import _dialogs
from test_replace_own_input import (
    _answer_close_prompt,
    _assert_kept,
    _has_result,
    _pending,
)

from app.i18n import t

_ALFA = "Alfa ç.pdf"
_BRAVO = "Bravo ü.pdf"
_CHARLIE = "Charlie õ.pdf"


def _key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _doc(path: str) -> str:
    """``_key``, and "" for the empty placeholder's tab."""
    return _key(path) if path else ""


def _open_two_tabs(win, qtbot, tmp_path) -> QTabBar:
    win._load_and_track(_make_pdf(tmp_path / _ALFA, "ALFA", 1))
    win._load_and_track(_make_pdf(tmp_path / _BRAVO, "BRAVO", 1))  # 2nd tab
    qtbot.wait(50)
    bar = win._tab_bar
    assert len(win._viewers) == win._viewer_stack.count() == bar.count() == 2
    assert bar.isVisible()
    return bar


def _drag_first_tab_past_second(bar: QTabBar) -> None:
    # With the bar movable, Qt swaps the two during the moves, before the
    # release (measured with PySide6 6.11.3, offscreen), so no wait is
    # needed after it.
    start = bar.tabRect(0).center()
    end = QPoint(bar.tabRect(1).right() + 20, start.y())
    QTest.mousePress(bar, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, start)
    for x in range(start.x(), end.x(), 4):
        QTest.mouseMove(bar, QPoint(x, start.y()))
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier, end)


def _tab_of(bar: QTabBar, name: str) -> int:
    names = [os.path.basename(bar.tabToolTip(i)) for i in range(bar.count())]
    assert names.count(name) == 1, names
    return names.index(name)


def _click_close_button(bar: QTabBar, index: int) -> None:
    side = QTabBar.ButtonPosition(bar.style().styleHint(
        QStyle.StyleHint.SH_TabBar_CloseButtonPosition, None, bar))
    button = bar.tabButton(index, side)
    assert button is not None
    assert button.isVisible()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)


def _click_tab(bar: QTabBar, index: int) -> None:
    QTest.mouseClick(bar, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, bar.tabRect(index).center())
    assert bar.currentIndex() == index


def _same_panels(got, expected) -> bool:
    return len(got) == len(expected) and all(
        g is e for g, e in zip(got, expected, strict=True))


def _assert_in_step(win, *, zoom: bool = True) -> None:
    """The highlighted tab is the panel shown and the one ``_viewer``
    gives, which Ctrl+S and the tools read. With ``zoom``, the zoom bar's
    (+) zooms that panel and no other, and its reset brings it back; with
    no document left, the bar is hidden. Nothing else on the top bar is
    checked."""
    bar, stack = win._tab_bar, win._viewer_stack
    assert len(win._viewers) == stack.count() == bar.count()
    assert bar.currentIndex() == stack.currentIndex()
    assert win._viewer is win._viewers[bar.currentIndex()]
    assert stack.currentWidget() is win._viewer
    assert _same_panels([stack.widget(i) for i in range(stack.count())],
                        win._viewers)
    assert [_doc(bar.tabToolTip(i)) for i in range(bar.count())] == [
        _doc(v.current_path()) for v in win._viewers]
    if zoom:
        _assert_zoom_on_viewer(win)


def _assert_zoom_on_viewer(win) -> None:
    if not win._viewer.current_path():
        assert win._zoom_widget.isHidden()
        return
    zoom_in = win._zp_btn
    assert zoom_in.isVisible() and zoom_in.isEnabled()
    before = [v._canvas._zoom_factor for v in win._viewers]
    QTest.mouseClick(zoom_in, Qt.MouseButton.LeftButton)
    changed = [v for v, z in zip(win._viewers, before, strict=True)
               if v._canvas._zoom_factor != z]
    assert _same_panels(changed, [win._viewer])
    # Back to 100%: every check zooms in once, and 400% is the cap.
    QTest.mouseClick(win._z0_btn, Qt.MouseButton.LeftButton)
    assert win._viewer._canvas._zoom_factor == 1.0


def _open_three_tabs(win, qtbot, folder: Path) -> list:
    """Alfa's, Bravo's and Charlie's tabs, in that order; Charlie's is
    the current one."""
    names = (_ALFA, _BRAVO, _CHARLIE)
    for name in names:
        win._load_and_track(_make_pdf(folder / name, name.split()[0].upper(), 1))
    qtbot.wait(50)
    panels = list(win._viewers)
    assert [_key(p.current_path()) for p in panels] == [
        _key(str(folder / n)) for n in names]
    assert win._tab_bar.currentIndex() == 2
    _assert_in_step(win)
    return panels


def _pipeline_dirs_in(monkeypatch, folder: Path) -> None:
    """The tool pages make their temp dirs with ``mkdtemp`` and no
    ``dir``: here in the test's own folder, not in TEMP."""
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))


def _result(folder: Path, name: str, word: str) -> bytes:
    return Path(_make_pdf(folder / name, word, 2)).read_bytes()


def test_viewer_tabs_cannot_be_dragged(monkeypatch, qtbot, tmp_path):
    """Until tab reordering is supported, the bar cannot move a tab."""
    win = _window(monkeypatch, tmp_path)
    try:
        bar = _open_two_tabs(win, qtbot, tmp_path)
        assert bar.isMovable() is False
        with qtbot.assertNotEmitted(bar.tabMoved):
            _drag_first_tab_past_second(bar)
    finally:
        _close_window(win, qtbot, tmp_path)


def test_dragging_a_tab_keeps_each_tab_on_its_own_document(
        monkeypatch, qtbot, tmp_path):
    """What the user sees after a drag: holds with or without reordering."""
    win = _window(monkeypatch, tmp_path)
    try:
        bar = _open_two_tabs(win, qtbot, tmp_path)
        _drag_first_tab_past_second(bar)

        # Ends on Alfa's tab, so the close button clicked below is on a tab
        # that is not the current one.
        for name in (_BRAVO, _ALFA, _BRAVO, _ALFA):
            i = _tab_of(bar, name)
            QTest.mouseClick(bar, Qt.MouseButton.LeftButton,
                             Qt.KeyboardModifier.NoModifier,
                             bar.tabRect(i).center())
            assert bar.currentIndex() == i
            shown = win._viewer_stack.currentWidget()
            assert shown is win._viewer
            assert _key(shown.current_path()) == _key(bar.tabToolTip(i))

        _click_close_button(bar, _tab_of(bar, _BRAVO))

        alfa = _key(str(tmp_path / _ALFA))
        assert len(win._viewers) == win._viewer_stack.count() == bar.count() == 1
        assert _key(win._viewers[0].current_path()) == alfa
        assert _key(bar.tabToolTip(0)) == alfa
    finally:
        _close_window(win, qtbot, tmp_path)


# (current tab, tab closed): left of the current one, two places and one
# place away; right of it; and the current one, at each position.
@pytest.mark.parametrize(("current", "closed"), [
    (2, 0), (2, 1), (1, 0), (0, 1), (0, 2), (1, 2), (0, 0), (1, 1), (2, 2)])
def test_closing_a_tab_keeps_the_highlighted_tab_on_the_document_shown(
        monkeypatch, qtbot, tmp_path, current, closed):
    """(2, 0) was the defect: the bar ended on Charlie and the stack, with
    ``_viewer``, on Bravo. Then the other tabs close one by one, the
    current one first (Ctrl+W), down to the last, which stays as the
    empty placeholder."""
    win = _window(monkeypatch, tmp_path)
    try:
        panels = _open_three_tabs(win, qtbot, tmp_path)
        bar = win._tab_bar
        _click_tab(bar, current)
        _assert_in_step(win)
        if closed != current:
            expected = panels[current]
        elif closed + 1 < len(panels):
            # Qt's default, SelectRightTab: the tab on its right, or on its
            # left when it was the last.
            expected = panels[closed + 1]
        else:
            expected = panels[closed - 1]

        _click_close_button(bar, closed)

        assert _same_panels(win._viewers,
                            [p for i, p in enumerate(panels) if i != closed])
        assert win._viewer is expected
        _assert_in_step(win)
        while bar.count() > 1:
            win._close_current_tab()
            _assert_in_step(win)
        win._close_current_tab()
        _assert_in_step(win)
        assert win._viewer.current_path() == ""
    finally:
        _close_window(win, qtbot, tmp_path)


@pytest.mark.parametrize("with_result", [
    ("charlie",), ("bravo",), ("bravo", "charlie")],
    ids=["highlighted", "other", "both"])
def test_ctrl_s_after_another_tab_closes_saves_the_highlighted_tab(
        env, monkeypatch, qtbot, with_result):
    """Ctrl+S (``_save_current_tool``) saves the result of the tab the
    user sees highlighted, and no other tab's. Closing Alfa's tab, two
    places left of Charlie's, the current one, left the stack on Bravo:
    Ctrl+S saved Bravo's result, or did nothing when only Charlie had
    one."""
    _pipeline_dirs_in(monkeypatch, env.tmp / "temp ç")
    win = _window(monkeypatch, env.tmp)
    try:
        alfa, bravo, charlie = _open_three_tabs(win, qtbot, env.tmp)
        results = {}
        for name, panel in (("bravo", bravo), ("charlie", charlie)):
            if name in with_result:
                data = _result(env.tmp, f"{name} resultado ç.pdf",
                               f"{name.upper()} RESULT")
                results[name] = (_pending(win, panel, panel.current_path(), data),
                                 data)

        _click_close_button(win._tab_bar, 0)  # Alfa's: no result, no question

        assert _same_panels(win._viewers, [bravo, charlie])
        saved = str(env.tmp / "guardado ç.pdf")
        asked = _dialogs(monkeypatch, saved)

        win._save_current_tool()

        if "charlie" in results:
            assert len(asked) == 1
            assert Path(saved).read_bytes() == results["charlie"][1]
            assert not _has_result(win, charlie)
            assert _key(charlie.current_path()) == _key(saved)
        else:
            assert (asked, os.path.exists(saved)) == ([], False)
        if "bravo" in results:
            _assert_kept(win, bravo, results["bravo"][0])
        _assert_in_step(win)
    finally:
        _close_window(win, qtbot, env.tmp)


@pytest.mark.parametrize("answer", ["Discard", "Cancel", "Save"])
def test_the_question_on_closing_a_tab_keeps_the_tabs_in_step(
        env, monkeypatch, qtbot, answer):
    """Alfa's tab has a result and Charlie's is the current one. The
    question comes before anything is removed, so the order of the removal
    counts once Discard closes the tab; Cancel and Save leave the three
    tabs open."""
    _pipeline_dirs_in(monkeypatch, env.tmp / "temp ç")
    win = _window(monkeypatch, env.tmp)
    try:
        alfa, bravo, charlie = _open_three_tabs(win, qtbot, env.tmp)
        data = _result(env.tmp, "alfa resultado ç.pdf", "ALFA RESULT")
        temp = _pending(win, alfa, alfa.current_path(), data)
        asked = _answer_close_prompt(monkeypatch, answer)
        saved = str(env.tmp / "alfa guardado ç.pdf")
        _dialogs(monkeypatch, saved)

        _click_close_button(win._tab_bar, 0)

        assert asked == [t("pipeline.unsaved_prompt")]
        assert _same_panels(win._viewers, [bravo, charlie] if answer == "Discard"
                            else [alfa, bravo, charlie])
        assert win._viewer is charlie
        # Save reloads Alfa's panel, and a load binds the zoom bar to the
        # panel loaded even when it is not the current one: a defect of its
        # own, also there before this fix, so no zoom check after Save.
        _assert_in_step(win, zoom=answer != "Save")
        if answer == "Discard":
            assert not _has_result(win, alfa)
        elif answer == "Cancel":
            assert not os.path.exists(saved)
            _assert_kept(win, alfa, temp)
        else:
            assert Path(saved).read_bytes() == data
            assert not _has_result(win, alfa)
            assert _key(alfa.current_path()) == _key(saved)
    finally:
        _close_window(win, qtbot, env.tmp)
