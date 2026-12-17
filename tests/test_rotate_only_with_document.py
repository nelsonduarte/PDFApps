"""Rotate works only on the document open in the viewer (R4a).

Rotate has no fields of its own any more: no source, no output, no
"Change source" link. The window binds it a document source
(``MainWindow._active_document``) that it reads at every click, so a click
acts on the active tab as it is then, and the result goes back with the
viewer that asked (``rotation_done``), to that viewer's tab
(``_show_pipeline_result`` finds it with ``indexOf``). Without a document
in the active tab Rotate does not open, from a click, Ctrl+N or
``_open_tool_by_name``: it says ``msg.open_pdf_first`` and the sidebar's
selection goes back to where it was. The other tools are unchanged (D13).

The Frequent section of the sidebar is gone with it: the window no longer
counts tool use, and a config that has ``tool_usage`` keeps it untouched.

The harness is ``test_overwrite_characterization``'s (``env``, ``_window``,
``_close_window``): fail-closed modals, warnings and information boxes
recorded in ``env.warnings`` / ``env.infos``, each tool's ``show_error`` in
``env.errors``, the config in ``tmp_path``. Every temp folder a page makes
is pointed into ``tmp_path`` first (``_pipe``).
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path

import pymupdf
import pytest
from pypdf.errors import PdfReadError
from PySide6.QtCore import QEvent, QItemSelectionModel, QPoint, QPointF, Qt
from PySide6.QtGui import QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QMessageBox,
    QPushButton,
    QWidget,
)
from test_overwrite_characterization import (  # noqa: F401
    SPECS,
    _close_window,
    _label,
    _make_pdf,
    _nav_item,
    _open_tool_on,
    _run,
    _same,
    _window,
    env,
)

from app.i18n import t
from app.pdf_io import remove_pipeline_result
from app.tools.extract import TabExtrair
from app.tools.merge import TabJuntar
from app.tools.rotate import RotationResult, TabRotar, _open_source
from app.utils import WrongPasswordError
from app.widgets import DropFileEdit
from app.window import _NAV_GROUPS, NAV_ITEMS

_NO_PDF = (t("msg.warning"), t("msg.open_pdf_first"))
_ROTATE = next(i for i, item in enumerate(NAV_ITEMS) if item[2] is TabRotar)
_USAGE = {"nav.rotate": 5, "nav.compress": 3}


def _rotations(path: str) -> list[int]:
    doc = pymupdf.open(path)
    try:
        return [page.rotation for page in doc]
    finally:
        doc.close()


def _pipe(page, env) -> Path:
    """Point the page's temp folder into tmp_path. A Save's cleanup deletes
    it, so a test that saves points it again before the next click."""
    pipe = env.tmp / "pipeline"
    pipe.mkdir(exist_ok=True)
    page._pipeline_tmp_dir = str(pipe)
    return pipe


def _rotated_copy(page, src: str) -> str:
    """A result as Rotate makes it, in the page's temp folder."""
    out = page._make_pipeline_temp(src)
    doc = pymupdf.open(src)
    try:
        for p in doc:
            p.set_rotation(90)
        doc.save(out)
    finally:
        doc.close()
    return out


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


def _state(win) -> tuple:
    """What a refused tool must leave as it was, the sidebar's current row
    included: a click moves it before the window refuses."""
    return (win.stack.currentIndex(), win.stack.isHidden(), win._current_tool,
            win._breadcrumb.text(), win._tab_container.isHidden(),
            [win.nav.row(it) for it in win.nav.selectedItems()],
            win.nav.currentRow())


def _click_row(win, qtbot, item) -> None:
    """A real click on a sidebar row: press and release on the viewport."""
    win.nav.scrollToItem(item)
    rect = win.nav.visualItemRect(item)
    assert rect.isValid()
    qtbot.mouseClick(win.nav.viewport(), Qt.MouseButton.LeftButton,
                     pos=rect.center())


def _gesture_click(win, qtbot) -> None:
    _click_row(win, qtbot, _nav_item(win, TabRotar)[1])


def _gesture_shortcut(win, qtbot) -> None:
    (shortcut,) = [s for s in win.findChildren(QShortcut)
                   if s.key() == QKeySequence(f"Ctrl+{_ROTATE + 1}")]
    shortcut.activated.emit()


def _gesture_by_name(win, qtbot) -> None:
    win._open_tool_by_name(NAV_ITEMS[_ROTATE][0])


def _gesture_direct_call(win, qtbot) -> None:
    """``_on_nav_clicked`` with no press before it, as the tests call it:
    no scroll of the press to put back."""
    win._on_nav_clicked(_nav_item(win, TabRotar)[1])


_GESTURES = pytest.mark.parametrize(
    "gesture", [_gesture_click, _gesture_shortcut, _gesture_by_name],
    ids=["click", "ctrl_n", "by_name"])


def _shown(win, qtbot):
    """Shown and active, as the window a user clicks in is. Shown only,
    the window became active after the first click, and the focus it then
    gave the sidebar put a list with no current row on its first row (the
    item view's own rule): not what a click in the app does."""
    win.show()
    qtbot.waitExposed(win)
    win.activateWindow()
    qtbot.waitUntil(lambda: QApplication.activeWindow() is win)
    return win


# -- opening -----------------------------------------------------------------


@pytest.mark.parametrize("open_first", [None, TabExtrair],
                         ids=["no_tool_open", "extract_open"])
@_GESTURES
def test_without_a_pdf_rotate_does_not_open(env, monkeypatch, qtbot, gesture,
                                            open_first):
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        assert win._viewer.current_path() == ""
        if open_first is not None:
            index = next(i for i, item in enumerate(NAV_ITEMS)
                         if item[2] is open_first)
            win._activate_tool(index)  # opens: D13
            assert win._current_tool == index
        before = _state(win)
        files = _files(env.tmp)

        gesture(win, qtbot)
        qtbot.wait(20)

        assert _state(win) == before
        assert env.warnings == [_NO_PDF]
        assert env.infos == []
        rotate, _ = _nav_item(win, TabRotar)
        assert rotate._pipeline_tmp_dir is None
        assert _files(env.tmp) == files
    finally:
        _close_window(win, qtbot, env.tmp)


def _open_and_close_extract(win, qtbot):
    """Two real clicks on Extract: it opens, then closes, which leaves the
    current row on it with nothing selected."""
    _, extract = _nav_item(win, TabExtrair)
    _click_row(win, qtbot, extract)
    _click_row(win, qtbot, extract)
    qtbot.wait(20)
    assert win._current_tool == -1
    assert win.nav.currentRow() == win.nav.row(extract)
    assert win.nav.selectedItems() == []
    return extract


def _short_sidebar(win, qtbot, extract: str):
    """A sidebar short enough to scroll, with Extract "open" (opened by a
    click) or "closed" (opened and closed: the current row on it, nothing
    selected). Returns Extract's and Rotate's rows."""
    win.nav.setMaximumHeight(100)
    qtbot.wait(20)
    extract_page, extract_item = _nav_item(win, TabExtrair)
    if extract == "open":
        _click_row(win, qtbot, extract_item)
        qtbot.wait(20)
        assert win.stack.currentWidget() is extract_page
        assert win.nav.selectedItems() == [extract_item]
    else:
        _open_and_close_extract(win, qtbot)
    return extract_item, _nav_item(win, TabRotar)[1]


@pytest.mark.parametrize("extract", ["closed", "open"])
@pytest.mark.parametrize("gesture, rotate_in_view", [
    (_gesture_click, True),
    (_gesture_shortcut, True),
    (_gesture_shortcut, False),
    (_gesture_direct_call, False),
], ids=["click", "ctrl_n", "ctrl_n_rotate_out_of_view",
        "direct_call_rotate_out_of_view"])
def test_a_refused_rotate_puts_the_current_row_back_without_scrolling(
        env, monkeypatch, qtbot, gesture, rotate_in_view, extract):
    """A refusal leaves the sidebar as it was, its scroll included, and
    does not move it even for a moment. Ctrl+N used to move the current row
    to Rotate first, which scrolled the list to it; putting back the open
    tool's row scrolled the list to that. The scroll the press found, put
    back at the end, would hide that last one: the scroll bar's moves are
    counted. A call with no press finds the current row already where it
    goes back, so the auto scroll plays no part there; what those cases
    check is that the call does not reuse the scroll the last click's
    press saw: put back, that older scroll would move the list."""
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        extract_item, rotate_item = _short_sidebar(win, qtbot, extract)
        # Extract (above Rotate) out of view, so putting the current row
        # back on it with the view's auto scroll on would move the list.
        # Rotate in view for a click; for the others also out of view.
        win.nav.scrollToBottom()
        if rotate_in_view:
            win.nav.scrollToItem(rotate_item)
        qtbot.wait(20)
        view = win.nav.viewport().rect()
        assert not win.nav.visualItemRect(extract_item).intersects(view)
        assert win.nav.visualItemRect(rotate_item).intersects(view) is rotate_in_view
        before = _state(win)
        bar = win.nav.verticalScrollBar()
        scroll = bar.value()
        moves = []
        bar.valueChanged.connect(moves.append)

        gesture(win, qtbot)
        qtbot.wait(20)

        assert env.warnings == [_NO_PDF]
        assert _state(win) == before
        assert bar.value() == scroll
        assert moves == []
    finally:
        _close_window(win, qtbot, env.tmp)


@pytest.mark.parametrize("extract", ["closed", "open"])
def test_a_refused_click_turns_the_sidebars_auto_scroll_back_on(
        env, monkeypatch, qtbot, extract):
    """The refusal turns the list's auto scroll off to put the row back;
    left off, the keyboard would move the current row out of view."""
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        _, rotate_item = _short_sidebar(win, qtbot, extract)
        assert win.nav.hasAutoScroll()

        _click_row(win, qtbot, rotate_item)
        qtbot.wait(20)

        assert env.warnings == [_NO_PDF]
        assert win.nav.hasAutoScroll()
        win.nav.setFocus()
        win.nav.setCurrentRow(win.nav.row(rotate_item),
                              QItemSelectionModel.SelectionFlag.NoUpdate)
        for _ in range(6):
            qtbot.keyClick(win.nav, Qt.Key.Key_Down)
        current = win.nav.currentItem()
        assert win.nav.row(current) > win.nav.row(rotate_item)
        assert win.nav.visualItemRect(current).intersects(
            win.nav.viewport().rect())
    finally:
        _close_window(win, qtbot, env.tmp)


def _cut_by_the_bottom_edge(win, qtbot, item):
    """Scroll the list so the bottom edge cuts ``item``'s row, and return
    its rect. The rows' heights come from the platform's fonts: if no
    scroll of a 100 px list cuts it, a few other heights are tried."""
    bar = win.nav.verticalScrollBar()
    for height in range(100, 160, 7):
        win.nav.setMaximumHeight(height)
        qtbot.wait(20)
        bottom = win.nav.viewport().rect().height()
        for value in range(bar.minimum(), bar.maximum() + 1):
            bar.setValue(value)
            rect = win.nav.visualItemRect(item)
            if rect.top() < bottom < rect.bottom():
                qtbot.wait(20)
                return win.nav.visualItemRect(item)
    pytest.fail("no height and scroll of the list cut the row")


@pytest.mark.parametrize("extract", ["closed", "open"])
def test_a_refused_click_on_a_row_partly_in_view_leaves_the_scroll(
        env, monkeypatch, qtbot, extract):
    """The warning box runs its own event loop, unlike the suite's
    recorder. Held open past the double-click interval, it let the view's
    delayed auto scroll, started by the press, bring Rotate's row (cut by
    the list's bottom edge) fully into view: the list stayed scrolled."""
    held = QApplication.doubleClickInterval() + 400

    def _warning(*a, **k):
        env.warnings.append(tuple(a[1:3]))
        qtbot.wait(held)
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(_warning))
    try:
        _, rotate_item = _short_sidebar(win, qtbot, extract)
        bar = win.nav.verticalScrollBar()
        rect = _cut_by_the_bottom_edge(win, qtbot, rotate_item)
        before = _state(win)
        scroll = bar.value()

        qtbot.mouseClick(win.nav.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(rect.center().x(), rect.top() + 2))
        qtbot.wait(held)

        assert env.warnings == [_NO_PDF]
        assert _state(win) == before
        assert bar.value() == scroll
    finally:
        _close_window(win, qtbot, env.tmp)


def _double_click_landing_on(win, item) -> None:
    """The second press of a double click, landing on ``item`` when the
    first one was on another row: the viewport gets it as a double click
    event, which the item view makes a press of; its release is a click."""
    viewport = win.nav.viewport()
    pos = win.nav.visualItemRect(item).center()
    for kind, buttons in (
            (QEvent.Type.MouseButtonDblClick, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
        QApplication.sendEvent(viewport, QMouseEvent(
            kind, QPointF(pos), QPointF(viewport.mapToGlobal(pos)),
            Qt.MouseButton.LeftButton, buttons,
            Qt.KeyboardModifier.NoModifier))


@pytest.mark.parametrize("extract", ["closed", "open"])
def test_a_refused_double_click_from_another_row_leaves_the_sidebar(
        env, monkeypatch, qtbot, extract):
    """A double click begun on Extract and ended on Rotate: no press goes
    by the viewport for the second click, yet the view moves the current
    row to Rotate. With Extract closed, the row the press found was
    unknown and the current row stayed on Rotate."""
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        _, rotate_item = _short_sidebar(win, qtbot, extract)
        win.nav.scrollToItem(rotate_item)
        qtbot.wait(20)
        before = _state(win)
        scroll = win.nav.verticalScrollBar().value()
        clicked = []
        win.nav.itemClicked.connect(clicked.append)

        _double_click_landing_on(win, rotate_item)
        qtbot.wait(20)

        assert clicked == [rotate_item]
        assert env.warnings == [_NO_PDF]
        assert _state(win) == before
        assert win.nav.verticalScrollBar().value() == scroll
    finally:
        _close_window(win, qtbot, env.tmp)


@pytest.mark.parametrize("open_first", [None, TabExtrair],
                         ids=["no_tool_open", "extract_open"])
def test_a_refused_rotate_with_the_search_on(env, monkeypatch, qtbot,
                                            open_first):
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        extract_page, extract = _nav_item(win, TabExtrair)
        if open_first is None:
            _open_and_close_extract(win, qtbot)
        else:
            _click_row(win, qtbot, extract)
            qtbot.wait(20)
            assert win.stack.currentWidget() is extract_page
            assert win.nav.selectedItems() == [extract]
        _, rotate_item = _nav_item(win, TabRotar)
        win._nav_search.setText(rotate_item.text())
        assert extract.isHidden() and not rotate_item.isHidden()
        before = _state(win)

        _gesture_click(win, qtbot)
        qtbot.wait(20)

        assert env.warnings == [_NO_PDF]
        # Extract's row, hidden by the search, keeps the current row (and
        # the selection, when Extract is open).
        assert _state(win) == before
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_refused_direct_call_leaves_the_current_row_it_found(
        env, monkeypatch, qtbot):
    """``_on_nav_clicked`` called with no press before it (as the tests
    call it) puts back the current row it found, not the one the last
    click's press saw: the keyboard may have moved it since."""
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        _open_and_close_extract(win, qtbot)
        moved = win.nav.row(_nav_item(win, TabJuntar)[1])
        win.nav.setCurrentRow(moved, QItemSelectionModel.SelectionFlag.NoUpdate)
        _, rotate_item = _nav_item(win, TabRotar)

        win._on_nav_clicked(rotate_item)

        assert env.warnings == [_NO_PDF]
        assert win.nav.currentRow() == moved
        assert win.nav.selectedItems() == []
        assert win._current_tool == -1
    finally:
        _close_window(win, qtbot, env.tmp)


@_GESTURES
def test_with_a_pdf_rotate_opens(env, monkeypatch, qtbot, gesture):
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        win._load_and_track(env.a)
        qtbot.wait(50)
        gesture(win, qtbot)
        qtbot.wait(20)
        rotate, item = _nav_item(win, TabRotar)
        assert win._current_tool == _ROTATE
        assert win.stack.currentWidget() is rotate
        assert not win.stack.isHidden()
        assert win.nav.selectedItems() == [item]
        assert rotate._compact_active
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_only_rotate_requires_a_document():
    assert [cls for _, _, cls in NAV_ITEMS
            if getattr(cls, "requires_document", False)] == [TabRotar]


def test_d13_every_other_tool_opens_without_a_pdf(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        assert win._viewer.current_path() == ""
        for index, (_, _, cls) in enumerate(NAV_ITEMS):
            if cls is TabRotar:
                continue
            page, item = _nav_item(win, cls)
            win._on_nav_clicked(item)
            assert win._current_tool == index, cls.__name__
            assert win.stack.currentWidget() is page, cls.__name__
            win._on_nav_clicked(item)
            assert win._current_tool == -1, cls.__name__
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_rotate_has_no_file_fields(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate, _ = _nav_item(win, TabRotar)
        for name in ("drop_in", "drop_out", "_pick_input", "_load_input",
                     "auto_load"):
            assert not hasattr(rotate, name), name
        assert rotate.findChildren(DropFileEdit) == []

        assert _open_tool_on(win, qtbot, TabRotar, env.a) is rotate
        assert rotate._compact_link is None
        assert [b for b in rotate.findChildren(QPushButton)
                if b.objectName() == "compact_link"] == []
        assert rotate.findChildren(DropFileEdit) == []
    finally:
        _close_window(win, qtbot, env.tmp)


# -- the click acts on the active tab ----------------------------------------


def test_a_click_rotates_the_active_tab_and_only_it(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        tab_a = win._viewer
        originals = {p: Path(p).read_bytes() for p in (env.a, env.b)}
        win._load_and_track(env.b)  # a second tab, with Rotate open
        qtbot.wait(50)
        tab_b = win._viewer
        assert tab_b is not tab_a and win._tab_bar.currentIndex() == 1

        rotate._run()
        qtbot.wait(50)

        b_temp = tab_b.current_path()
        assert Path(b_temp).name == Path(env.b).stem + "_result.pdf"
        assert _label(b_temp) == "B" and _rotations(b_temp) == [90, 90, 90]
        assert win._tab_bar.tabText(1) == "● " + Path(env.b).name
        assert _same(tab_a.current_path(), env.a)
        assert win._tab_bar.tabText(0) == Path(env.a).name
        assert id(tab_a) not in win._pipeline_state

        win._tab_bar.setCurrentIndex(0)  # back to A, Rotate still open
        qtbot.wait(50)
        rotate._run()
        qtbot.wait(50)

        a_temp = tab_a.current_path()
        assert Path(a_temp).name == Path(env.a).stem + "_result.pdf"
        assert _label(a_temp) == "A" and _rotations(a_temp) == [90]
        assert win._tab_bar.tabText(0) == "● " + Path(env.a).name
        assert tab_b.current_path() == b_temp
        assert _rotations(b_temp) == [90, 90, 90]
        assert win._tab_bar.tabText(1) == "● " + Path(env.b).name
        assert {p: Path(p).read_bytes() for p in originals} == originals
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_after_a_save_the_next_click_rotates_the_saved_file(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        rotate._run()
        qtbot.wait(50)
        saved = str(env.tmp / "gravado ç.pdf")
        monkeypatch.setattr(QFileDialog, "getSaveFileName",
                            staticmethod(lambda *a, **k: (saved, "")))
        assert win._save_pipeline() is True
        qtbot.wait(50)
        assert _same(win._viewer.current_path(), saved)
        assert win._pipeline_state == {}
        saved_bytes = Path(saved).read_bytes()

        _pipe(rotate, env)
        rotate._run()
        qtbot.wait(50)

        temp = win._viewer.current_path()
        assert Path(temp).name == "gravado ç_result.pdf"
        assert _rotations(temp) == [180]
        assert win._tab_bar.tabText(0) == "● gravado ç.pdf"
        assert _same(win._pipeline_state[id(win._viewer)]["original_path"],
                     saved)
        assert Path(saved).read_bytes() == saved_bytes
        assert _rotations(env.a) == [0]
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_s6_a_result_goes_to_the_tab_that_asked_for_it(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        tab_a = win._viewer
        path = _rotated_copy(rotate, env.a)
        win._load_and_track(env.b)
        qtbot.wait(50)
        tab_b = win._viewer

        rotate.rotation_done.emit(RotationResult(tab_a, path))
        qtbot.wait(50)

        assert win._viewer is tab_b and win._tab_bar.currentIndex() == 1
        assert _same(tab_a.current_path(), path)
        assert win._tab_bar.tabText(0) == "● " + Path(env.a).name
        assert _same(tab_b.current_path(), env.b)
        assert win._tab_bar.tabText(1) == Path(env.b).name
        assert set(win._pipeline_state) == {id(tab_a)}
        ps = win._pipeline_state[id(tab_a)]
        assert _same(ps["original_path"], env.a) and ps["tools"] == {"rotate"}
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_result_for_a_closed_tab_is_dropped(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        tab_a = win._viewer
        win._load_and_track(env.b)
        qtbot.wait(50)
        tab_b = win._viewer
        path = _rotated_copy(rotate, env.b)
        win._tab_bar.tabCloseRequested.emit(1)
        qtbot.wait(50)
        assert win._viewers == [tab_a]

        rotate.rotation_done.emit(RotationResult(tab_b, path))
        qtbot.wait(50)

        assert win._pipeline_state == {}
        assert _same(tab_a.current_path(), env.a)
        assert win._tab_bar.count() == 1
        assert win._tab_bar.tabText(0) == Path(env.a).name
        # Nothing else would delete it: the window's close cleans the temp
        # folders up only when a tab still has a result.
        assert not os.path.exists(path)
        assert not os.path.exists(os.path.dirname(path))
        assert os.path.isdir(rotate._pipeline_tmp_dir)
    finally:
        _close_window(win, qtbot, env.tmp)


def _readable_copy(path, word: str) -> bool:
    """Whether ``path`` is a PDF that opens with no password and shows
    ``word``: a decrypted copy of a PDF made with it."""
    try:
        doc = pymupdf.open(str(path))
    except (RuntimeError, OSError):  # a folder, or not a document at all
        return False
    try:
        # MuPDF opens a plain-text file too (a .log): only a PDF counts.
        return (doc.is_pdf and not doc.needs_pass
                and word in "".join(p.get_text() for p in doc))
    finally:
        doc.close()


def test_a_tab_closed_during_the_click_keeps_no_decrypted_copy(
        env, monkeypatch, qtbot):
    pw, word = secrets.token_hex(8), "SIGILO"
    b = _make_pdf(env.tmp / "cifrado ç.pdf", word, 3, user_pw=pw)
    asked = _password_dialog(monkeypatch, {os.path.basename(b): pw})
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        pipe = _pipe(rotate, env)
        tab_a = win._viewer
        win._load_and_track(b)
        qtbot.wait(50)
        tab_b = win._viewer
        written = []
        write = rotate._atomic_pdf_write

        def _write_then_close_the_tab(writer, out, sources=None):
            # The click is synchronous: the tab is closed from inside it,
            # once the copy is written, as a later engine could see it.
            write(writer, out, sources=sources)
            written.append((out, _readable_copy(out, word)))
            win._tab_bar.tabCloseRequested.emit(win._viewers.index(tab_b))
        monkeypatch.setattr(rotate, "_atomic_pdf_write",
                            _write_then_close_the_tab)

        rotate._run()
        qtbot.wait(50)

        ((out, decrypted),) = written
        assert decrypted  # what the click wrote was a decrypted copy
        assert win._viewers == [tab_a]
        assert not os.path.exists(out)
        assert not os.path.exists(os.path.dirname(out))
        assert list(pipe.iterdir()) == []
        assert [p for p in env.tmp.rglob("*") if _readable_copy(p, word)] == []
        assert win._pipeline_state == {}
        assert _same(tab_a.current_path(), env.a)
        assert asked == [(os.path.basename(b), False)]
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_dropped_result_outside_the_temp_folders_is_left_alone(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        win._load_and_track(env.b)
        qtbot.wait(50)
        tab_b = win._viewer
        win._tab_bar.tabCloseRequested.emit(1)
        qtbot.wait(50)
        # The user's own file, alone in its folder, as a result would be.
        folder = env.tmp / "pasta minha ç"
        folder.mkdir()
        outside = Path(_make_pdf(folder / "rodado.pdf", "ALFA", 1))
        data = outside.read_bytes()

        rotate.rotation_done.emit(RotationResult(tab_b, str(outside)))
        qtbot.wait(50)

        assert outside.read_bytes() == data
        assert win._pipeline_state == {}
    finally:
        _close_window(win, qtbot, env.tmp)


def _spy_discards(monkeypatch) -> list:
    """Each ``remove_pipeline_result`` the window calls, as (path, dirs,
    keep), then the real call."""
    calls = []
    real = remove_pipeline_result

    def _spy(path, dirs, keep=()):
        dirs, keep = list(dirs), list(keep)
        calls.append((path, dirs, keep))
        return real(path, dirs, keep)
    monkeypatch.setattr("app.window.remove_pipeline_result", _spy)
    return calls


def test_a_dropped_result_is_checked_against_every_open_tabs_files(
        env, monkeypatch, qtbot):
    """The window hands ``remove_pipeline_result`` the pages' temp folders
    and the files the open tabs show or keep: on Windows the viewer's own
    lock would refuse the delete anyway, elsewhere only this list does."""
    calls = _spy_discards(monkeypatch)
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        pipe = _pipe(rotate, env)
        rotate._run()
        qtbot.wait(50)
        tab_a = win._viewer
        a_temp = tab_a.current_path()
        win._load_and_track(env.b)
        qtbot.wait(50)
        tab_b = win._viewer
        win._tab_bar.tabCloseRequested.emit(1)
        qtbot.wait(50)

        rotate.rotation_done.emit(RotationResult(tab_b, a_temp))
        qtbot.wait(50)

        ((path, dirs, keep),) = calls
        assert path == a_temp
        assert str(pipe) in dirs
        assert a_temp in keep
        assert any(_same(k, env.a) for k in keep if k)
        assert os.path.isfile(a_temp) and _same(tab_a.current_path(), a_temp)
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_dropped_result_is_checked_against_a_tab_with_no_result(
        env, monkeypatch, qtbot):
    """A tab showing a file of its own, with no result behind it (no
    pipeline state), is in the list too: what it shows, not only what the
    tabs with a result keep."""
    calls = _spy_discards(monkeypatch)
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        path = _rotated_copy(rotate, env.a)
        win._load_and_track(env.b)
        qtbot.wait(50)
        tab_b = win._viewer
        win._tab_bar.tabCloseRequested.emit(1)
        qtbot.wait(50)
        assert win._pipeline_state == {}

        rotate.rotation_done.emit(RotationResult(tab_b, path))
        qtbot.wait(50)

        ((got, _dirs, keep),) = calls
        assert got == path
        assert any(_same(k, env.a) for k in keep if k)
        assert not os.path.exists(path)  # env.a is not in its folder
    finally:
        _close_window(win, qtbot, env.tmp)


@pytest.mark.skipif(sys.platform != "win32",
                    reason="the \\\\?\\ long-path prefix is Windows' own")
def test_a_tab_showing_the_result_by_its_long_path_prefix_keeps_it(
        env, monkeypatch, qtbot):
    """A tab opened by the ``\\\\?\\`` spelling of a result keeps it, and
    not through the viewer's lock on the file: no delete is even tried.
    ``realpath`` keeps the prefix on such a path, so the spelling alone
    used to put the tab's file outside the folder it is in."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        path = _rotated_copy(rotate, env.a)
        win._load_and_track("\\\\?\\" + path)
        qtbot.wait(50)
        assert win._viewer.current_path() == "\\\\?\\" + path
        win._load_and_track(env.b)
        qtbot.wait(50)
        tab_b = win._viewer
        win._tab_bar.tabCloseRequested.emit(2)
        qtbot.wait(50)
        tried = []
        # Its own context: undone before _close_window, and undoing only
        # these (the whole monkeypatch would undo the throwaway config).
        with monkeypatch.context() as mp:
            for name in ("remove", "unlink", "rmdir"):
                real = getattr(os, name)

                def _record(p, *a, _real=real, **k):
                    tried.append(os.fspath(p))
                    return _real(p, *a, **k)
                mp.setattr(os, name, _record)

            rotate.rotation_done.emit(RotationResult(tab_b, path))
            qtbot.wait(50)

        folder = os.path.normcase(os.path.dirname(path))
        assert [p for p in tried if folder in os.path.normcase(p)] == []
        assert os.path.isfile(path)
    finally:
        _close_window(win, qtbot, env.tmp)


def test_last_tab_closed_with_rotate_open_warns_and_writes_nothing(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate, item = _nav_item(win, TabRotar)
        assert _open_tool_on(win, qtbot, TabRotar, env.a) is rotate
        win._tab_bar.tabCloseRequested.emit(0)
        qtbot.wait(50)
        assert win._viewer.current_path() == ""
        files = _files(env.tmp)

        rotate._run()

        assert env.warnings == [_NO_PDF]
        assert rotate._pipeline_tmp_dir is None
        assert win._pipeline_state == {}
        assert _files(env.tmp) == files
        # Closing the open tool needs no document.
        win._on_nav_clicked(item)
        assert win._current_tool == -1
        assert env.warnings == [_NO_PDF] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_ctrl_n_closes_an_open_rotate_with_no_document(env, monkeypatch,
                                                       qtbot):
    """Ctrl+N asks whether Rotate may open before it moves the sidebar;
    closing the open Rotate it does not ask, as a click does not."""
    win = _window(monkeypatch, env.tmp)
    try:
        _open_tool_on(win, qtbot, TabRotar, env.a)
        win._tab_bar.tabCloseRequested.emit(0)
        qtbot.wait(50)
        assert win._active_document() is None
        assert win._current_tool == _ROTATE

        _gesture_shortcut(win, qtbot)

        assert win._current_tool == -1
        assert win.stack.isHidden()
        assert win.nav.selectedItems() == []
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_ten_clicks_keep_the_originals_name(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        named_after = []
        make = rotate._make_pipeline_temp

        def _spy(input_path, *a, **k):
            named_after.append(input_path)
            return make(input_path, *a, **k)
        monkeypatch.setattr(rotate, "_make_pipeline_temp", _spy)

        names = []
        for _ in range(10):
            rotate._run()
            qtbot.wait(20)
            names.append(Path(win._viewer.current_path()).name)

        assert names == [Path(env.a).stem + "_result.pdf"] * 10
        assert len(named_after) == 10
        assert all(_same(p, env.a) for p in named_after), named_after
        assert _rotations(win._viewer.current_path()) == [180]  # 10 x 90
        assert win._tab_bar.tabText(0) == "● " + Path(env.a).name
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_the_tab_records_which_tools_made_its_result(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        pipe = _pipe(rotate, env)
        rotate._run()
        qtbot.wait(50)
        viewer = win._viewer
        assert win._pipeline_state[id(viewer)]["tools"] == {"rotate"}

        extract, item = _nav_item(win, TabExtrair)
        win._on_nav_clicked(item)
        qtbot.wait(50)
        extract._pipeline_tmp_dir = str(pipe)
        _run(extract, SPECS["extract"], env)
        qtbot.wait(50)

        assert win._pipeline_state[id(viewer)]["tools"] == {"rotate", "other"}
        assert _same(win._pipeline_state[id(viewer)]["original_path"], env.a)
    finally:
        _close_window(win, qtbot, env.tmp)


def _password_dialog(monkeypatch, by_name: dict) -> list:
    """The viewer's password prompt, answering per file name."""
    asked = []

    class _Dialog:
        def __init__(self, name, wrong=False, parent=None):
            asked.append((name, wrong))
            self._name = name

        def exec(self):
            # PdfViewerPanel.load asks again after a wrong answer: a cap
            # turns a regression into a failure instead of a hang.
            return (QDialog.DialogCode.Accepted if len(asked) <= 4
                    else QDialog.DialogCode.Rejected)

        def password(self):
            return by_name[self._name]
    monkeypatch.setattr("app.editor.dialogs._PdfPasswordDialog", _Dialog)
    return asked


def test_each_click_uses_the_active_tabs_password(env, monkeypatch, qtbot):
    pw_a, pw_b = secrets.token_hex(8), secrets.token_hex(8)
    a = _make_pdf(env.tmp / "cifrado A ç.pdf", "ALFA", 1, user_pw=pw_a)
    b = _make_pdf(env.tmp / "cifrado B ã.pdf", "BRAVO", 3, user_pw=pw_b)
    asked = _password_dialog(monkeypatch, {os.path.basename(a): pw_a,
                                           os.path.basename(b): pw_b})
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, a)
        _pipe(rotate, env)
        tab_a = win._viewer
        win._load_and_track(b)
        qtbot.wait(50)
        tab_b = win._viewer

        rotate._run()
        qtbot.wait(50)
        win._tab_bar.setCurrentIndex(0)
        qtbot.wait(50)
        rotate._run()
        qtbot.wait(50)

        assert asked == [(os.path.basename(a), False),
                         (os.path.basename(b), False)]
        assert _label(tab_b.current_path()) == "B"
        assert _rotations(tab_b.current_path()) == [90, 90, 90]
        assert _label(tab_a.current_path()) == "A"
        assert _rotations(tab_a.current_path()) == [90]
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_open_source_refuses_a_wrong_password(tmp_path):
    pw = secrets.token_hex(8)
    path = _make_pdf(tmp_path / "cifrado ç.pdf", "ALFA", 2, user_pw=pw)
    with pytest.raises(WrongPasswordError):
        _open_source(path, secrets.token_hex(8))
    assert len(_open_source(path, pw).pages) == 2


# -- the click's failures ----------------------------------------------------


def test_a_temp_folder_that_fails_is_shown_and_nothing_changes(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        refused = PermissionError(13, "denied", str(env.tmp / "pipeline"))

        def _refuse(*a, **k):
            raise refused
        monkeypatch.setattr(rotate, "_make_pipeline_temp", _refuse)

        rotate._run()

        assert env.errors == [(refused,)]
        env.errors.clear()
        assert win._pipeline_state == {}
        assert _same(win._viewer.current_path(), env.a)
        assert win._tab_bar.tabText(0) == Path(env.a).name
    finally:
        _close_window(win, qtbot, env.tmp)


@pytest.mark.parametrize("error", [
    PdfReadError("pypdf cannot read this file"),
    WrongPasswordError("wrong password"),
], ids=["pdf_read_error", "wrong_password"])
def test_a_source_that_does_not_open_is_shown_and_nothing_is_written(
        env, monkeypatch, qtbot, error):
    """Whatever opening the source raises is shown, not only a ValueError:
    neither of these is one."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        pipe = _pipe(rotate, env)
        files = _files(env.tmp)
        opened = []

        def _fail(path, password):
            opened.append(path)
            raise error
        monkeypatch.setattr("app.tools.rotate._open_source", _fail)

        rotate._run()
        qtbot.wait(20)

        assert len(opened) == 1 and _same(opened[0], env.a)
        assert env.errors == [(error,)]
        env.errors.clear()
        assert list(pipe.iterdir()) == []
        assert _files(env.tmp) == files
        assert win._pipeline_state == {}
        assert _same(win._viewer.current_path(), env.a)
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_bad_page_list_is_shown_before_any_temp_folder(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        rotate.edit_pages.setText("x")

        rotate._run()

        assert len(env.errors) == 1
        (err,) = env.errors[0]
        assert isinstance(err, ValueError)
        env.errors.clear()
        assert rotate._pipeline_tmp_dir is None
        assert win._pipeline_state == {}
        assert _same(win._viewer.current_path(), env.a)
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_page_past_the_end_is_refused_before_any_temp_folder(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.b)  # 3 pages
        rotate.edit_pages.setText("4")

        rotate._run()

        ((err,),) = env.errors
        assert isinstance(err, ValueError)
        env.errors.clear()
        assert rotate._pipeline_tmp_dir is None
        assert win._pipeline_state == {}
        assert _same(win._viewer.current_path(), env.b)
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_path_with_no_document_behind_it_is_no_document(
        env, monkeypatch, qtbot):
    """A load that fails after the viewer closed its document leaves the
    old path and no document: Rotate neither opens nor runs on the old
    path's file."""
    not_a_pdf = env.tmp / "não é pdf ç.pdf"
    not_a_pdf.write_text("not a PDF", encoding="utf-8")
    win = _window(monkeypatch, env.tmp)
    try:
        rotate, _ = _nav_item(win, TabRotar)
        win._load_and_track(env.a)
        qtbot.wait(50)

        win._viewer.load(str(not_a_pdf))
        qtbot.wait(20)

        assert [m[0] for m in env.modals] == ["QMessageBox.critical"]
        env.modals.clear()
        assert _same(win._viewer.current_path(), env.a)
        assert win._viewer._pymupdf_doc is None
        assert win._active_document() is None
        files = _files(env.tmp)

        _gesture_shortcut(win, qtbot)
        assert win._current_tool == -1
        assert env.warnings == [_NO_PDF]
        rotate._run()  # as if it had stayed open from before
        assert env.warnings == [_NO_PDF, _NO_PDF]
        assert rotate._pipeline_tmp_dir is None
        assert _files(env.tmp) == files
        assert win._pipeline_state == {}
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_click_shows_no_toast_and_says_so_in_the_status_bar(
        env, monkeypatch, qtbot):
    """Rotate shows no toast (R4c): the status bar says the pages turned
    and how to keep them."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)

        rotate._run()
        qtbot.wait(20)

        assert win._viewer_has_unsaved()
        assert getattr(rotate, "_toast_widget", None) is None
        assert [w for w in rotate.findChildren(QWidget)
                if w.objectName() == "toast"] == []
        assert [b for b in rotate.findChildren(QPushButton)
                if b.objectName() == "toast_save"] == []
        assert win._sb.currentMessage() == t("tool.rotate.status.applied")
    finally:
        _close_window(win, qtbot, env.tmp)


# -- a page tree whose /Count is wrong ---------------------------------------


def _count_says(path: Path, real: int, count: int) -> str:
    """A PDF of ``real`` pages whose page tree says /Count ``count``."""
    _make_pdf(path, "CONTA", real)
    doc = pymupdf.open(str(path))
    try:
        pages = int(doc.xref_get_key(doc.pdf_catalog(), "Pages")[1].split()[0])
        doc.xref_set_key(pages, "Count", str(count))
        doc.save(str(path) + ".tmp", garbage=0, deflate=False)
    finally:
        doc.close()
    os.replace(str(path) + ".tmp", str(path))
    return str(path)


@pytest.mark.parametrize("count, typed, rotated", [
    (2, "", [90, 90, 90]),
    (2, "3", [0, 0, 90]),
    (2, "1-3", [90, 90, 90]),
    (2, "4", None),
    (5, "", [90, 90, 90]),
    (5, "3", [0, 0, 90]),
    (5, "5", None),
], ids=["count2-all", "count2-page3", "count2-1to3", "count2-page4",
        "count5-all", "count5-page3", "count5-page5"])
def test_a_wrong_page_count_rotates_the_pages_the_file_has(
        env, monkeypatch, qtbot, count, typed, rotated):
    """The pages are the file's three, as pypdf reads them and writes them,
    whatever /Count says: "all" rotates the three and "3" is a page; a page
    the file does not have is refused, before any temp folder."""
    path = _count_says(env.tmp / f"conta {count} ç.pdf", 3, count)
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, path)
        if count == 2:
            # The viewer (MuPDF) believes /Count here.
            assert win._viewer._pymupdf_doc.page_count == 2
        if rotated is not None:
            _pipe(rotate, env)
        rotate.edit_pages.setText(typed)

        rotate._run()
        qtbot.wait(50)

        if rotated is None:
            ((err,),) = env.errors
            assert isinstance(err, ValueError)
            env.errors.clear()
            assert rotate._pipeline_tmp_dir is None
            assert _same(win._viewer.current_path(), path)
        else:
            result = win._viewer.current_path()
            assert not _same(result, path)
            assert _rotations(result) == rotated
        assert env.errors == [] and env.warnings == []
    finally:
        _close_window(win, qtbot, env.tmp)


# -- no Frequent section -----------------------------------------------------


def _write_config(tmp_path: Path, data: dict) -> None:
    (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")


def _read_config(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))


def test_the_sidebar_has_no_frequent_section(env, monkeypatch, qtbot):
    _write_config(env.tmp, {"tool_usage": dict(_USAGE)})
    win = _window(monkeypatch, env.tmp)
    try:
        rows = [(win.nav.item(r).data(Qt.ItemDataRole.UserRole),
                 win.nav.item(r).text()) for r in range(win.nav.count())]
        headers = [text for role, text in rows if role == -1 and text]
        assert headers == [t(key).upper() for key, _ in _NAV_GROUPS]
        assert rows[0] == (-1, t(_NAV_GROUPS[0][0]).upper())
        tools = [role for role, _ in rows if role is not None and role >= 0]
        assert tools == list(range(len(NAV_ITEMS)))
    finally:
        _close_window(win, qtbot, env.tmp)


def test_opening_tools_writes_no_tool_usage(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        _, item = _nav_item(win, TabExtrair)
        win._on_nav_clicked(item)
        win._on_nav_clicked(item)
        _open_tool_on(win, qtbot, TabRotar, env.a)
        assert "tool_usage" not in _read_config(env.tmp)
    finally:
        _close_window(win, qtbot, env.tmp)
    assert "tool_usage" not in _read_config(env.tmp)


def test_an_old_tool_usage_stays_as_it_was(env, monkeypatch, qtbot):
    _write_config(env.tmp, {"tool_usage": dict(_USAGE)})
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        rotate._run()
        qtbot.wait(50)
        _, item = _nav_item(win, TabExtrair)
        win._on_nav_clicked(item)
    finally:
        _close_window(win, qtbot, env.tmp)
    assert _read_config(env.tmp)["tool_usage"] == _USAGE
