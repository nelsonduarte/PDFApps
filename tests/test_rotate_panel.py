"""Rotate's panel: one button, and no toast (R4c).

Rotate shows no toast any more (see ``test_rotate_only_with_document``):
the status bar says ``tool.rotate.status.applied`` after a click. Its
action bar holds the Rotate button alone, the size of the other tools'
primary buttons, with no Save beside it: no second button, no ``pair``
property, no style rule or constant for one. The other tools keep their
toast.

The window keeps the Rotate button in step with the active tab
(``_refresh_tool_document_state`` calls ``TabRotar.on_document_state``):
on when the tab has a document, off when it has none. That only turns the
button on and off: no ``path_changed``, no ``viewer.load``, no field
touched. Beside other tabs, a tab has no document when its file failed
to open (``_open_broken``) or a load into it failed (``_reload_broken``).

Harness: test_overwrite_characterization's (``env``, ``_window``,
``_close_window``), as in test_rotate_only_with_document.
"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from test_i18n_safety_keys import _fields
from test_overwrite_characterization import (  # noqa: F401
    _close_window,
    _nav_item,
    _open_tool_on,
    _same,
    _window,
    env,
)

from app.i18n import t
from app.tools.extract import TabExtrair
from app.tools.rotate import TabRotar
from app.viewer.panel import PdfViewerPanel
from app.widgets import DropFileEdit
from app.window import NAV_ITEMS

ROOT = Path(__file__).resolve().parent.parent
LANGUAGES = ("en", "pt", "es", "fr", "de", "zh", "it", "nl")
_ROTATE = next(i for i, item in enumerate(NAV_ITEMS) if item[2] is TabRotar)
_NO_PDF = (t("msg.warning"), t("msg.open_pdf_first"))

# The texts that are neither pt nor en are proposals, to be checked by
# native speakers.
_RELABELLED = {
    "tool.rotate.btn": {
        "pt": "Rodar", "en": "Rotate", "es": "Rotar", "fr": "Pivoter",
        "de": "Drehen", "zh": "旋转", "it": "Ruota", "nl": "Draaien"},
    "tool.rotate.90": {
        "pt": "90° para a direita", "en": "90° to the right",
        "es": "90° a la derecha", "fr": "90° vers la droite",
        "de": "90° nach rechts", "zh": "向右 90°", "it": "90° a destra",
        "nl": "90° naar rechts"},
    "tool.rotate.270": {
        "pt": "90° para a esquerda", "en": "90° to the left",
        "es": "90° a la izquierda", "fr": "90° vers la gauche",
        "de": "90° nach links", "zh": "向左 90°", "it": "90° a sinistra",
        "nl": "90° naar links"},
}
_NEW = {
    "tool.rotate.status.applied": {
        "pt": "Páginas rodadas. Usa Guardar para gravar uma cópia.",
        "en": "Pages rotated. Use Save to write a copy."},
}
# Their last use went with the source and output fields (R4a) and with
# the toast (here). tool.rotate.save would be the label of a Save button
# beside Rotate, which the panel does not have. tool.rotate.desc stays:
# the window builds it at run time from nav.rotate
# (key.replace("nav.", "tool.") + ".desc").
_GONE = ("tool.rotate.source", "tool.rotate.output", "tool.rotate.done",
         "tool.rotate.status.done", "tool.rotate.save")


def _translations() -> dict:
    return json.loads((ROOT / "app" / "translations.json")
                      .read_text(encoding="utf-8"))


def _rotations(path: str) -> list[int]:
    doc = pymupdf.open(path)
    try:
        return [page.rotation for page in doc]
    finally:
        doc.close()


def _pipe(page, env) -> Path:
    """Point the page's temp folder into tmp_path."""
    pipe = env.tmp / "pipeline"
    pipe.mkdir(exist_ok=True)
    page._pipeline_tmp_dir = str(pipe)
    return pipe


def _rotate_on(page) -> bool:
    return page.action_btn.isEnabled()


def _settle() -> None:
    app = QApplication.instance()
    for _ in range(6):
        app.processEvents()


def _broken(env) -> str:
    broken = env.tmp / "não é pdf ç.pdf"
    broken.write_text("not a PDF", encoding="utf-8")
    return str(broken)


def _said_it_could_not_open(env) -> None:
    assert [m[0] for m in env.modals] == ["QMessageBox.critical"]
    env.modals.clear()


def _open_broken(win, env, qtbot) -> None:
    """Open, from a tab with a document, a file that is not a PDF: it gets
    a new tab, now the active one, with no path and no document."""
    count = win._tab_bar.count()
    win._load_and_track(_broken(env))
    qtbot.wait(50)
    _said_it_could_not_open(env)
    assert win._tab_bar.count() == count + 1
    assert win._tab_bar.currentIndex() == count
    assert not win._viewer.current_path()
    assert win._active_document() is None


def _reload_broken(win, env, qtbot) -> None:
    """Load a file that is not a PDF into the active tab, as a tool's
    document field does (``_load_document_field``): the viewer closes its
    document first, so the tab keeps its path and has no document (R4a)."""
    path = win._viewer.current_path()
    win._viewer.load(_broken(env))
    qtbot.wait(20)
    _said_it_could_not_open(env)
    assert _same(win._viewer.current_path(), path)
    assert win._active_document() is None


# -- the action bar ------------------------------------------------------------


def test_the_panel_has_one_action_button_the_size_of_the_other_tools(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        extract, _item = _nav_item(win, TabExtrair)
        bar = rotate._action_bar
        assert bar.findChildren(QPushButton) == [rotate.action_btn]
        assert rotate.action_btn.objectName() == "btn_primary"
        assert rotate.action_btn.text() == t("tool.rotate.btn")
        assert not hasattr(rotate, "btn_save")
        assert [w for w in rotate.findChildren(QWidget)
                if w.objectName() == "rotate_save"] == []
        assert rotate.action_btn.property("pair") is None
        assert not hasattr(bar, "button_row")

        def _size(button):
            button.ensurePolished()
            policy = button.sizePolicy()
            return (button.minimumWidth(), button.minimumHeight(),
                    button.maximumHeight(), policy.horizontalPolicy(),
                    policy.verticalPolicy())
        assert _size(rotate.action_btn) == _size(extract.action_btn)
    finally:
        _close_window(win, qtbot, env.tmp)


def test_no_style_or_constant_is_left_for_a_second_button():
    """No style rule or constant for a second button beside Rotate: no
    rule for a ``pair`` of buttons or for ``#rotate_save``, and no size
    constant for a pair. Nothing sets ``pair`` or is named ``rotate_save``,
    so any of them would be dead."""
    from app import constants, styles

    for sheet in (styles.STYLE, styles.STYLE_LIGHT):
        assert '[pair="true"]' not in sheet
        assert "#rotate_save" not in sheet
    assert not hasattr(constants, "ACTION_PAIR_HEIGHT")
    assert not hasattr(styles, "_PAIR_INNER")


# -- what the button follows ---------------------------------------------------


@pytest.mark.parametrize("has_document", [False, True])
def test_on_document_state_sets_rotate_and_nothing_else(qtbot, has_document):
    page = TabRotar(lambda *_: None)
    qtbot.addWidget(page)
    page.edit_pages.setText("2")
    page.cmb_angle.setCurrentIndex(1)
    page.action_btn.setEnabled(not has_document)
    others = [w for w in page.findChildren(QWidget) if w is not page.action_btn]
    enabled = [w.isEnabled() for w in others]

    page.on_document_state(has_document)

    assert _rotate_on(page) is has_document
    assert page.edit_pages.isEnabled() and page.cmb_angle.isEnabled()
    assert [w.isEnabled() for w in others] == enabled
    assert page.edit_pages.text() == "2"
    assert page.cmb_angle.currentIndex() == 1


@pytest.mark.parametrize("second", ["open_fails", "reload_fails"])
def test_rotate_follows_the_active_tab(env, monkeypatch, qtbot, second):
    """The second tab, the active one, has no document: its file failed to
    open, or a load into it failed and left it its old path."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        assert _rotate_on(rotate)
        if second == "open_fails":
            _open_broken(win, env, qtbot)
        else:
            win._load_and_track(env.b)
            qtbot.wait(50)
            assert _rotate_on(rotate)
            _reload_broken(win, env, qtbot)
        assert win._tab_bar.currentIndex() == 1
        assert not _rotate_on(rotate)

        win._tab_bar.setCurrentIndex(0)
        qtbot.wait(20)
        assert _rotate_on(rotate)

        win._tab_bar.setCurrentIndex(1)
        qtbot.wait(20)
        assert not _rotate_on(rotate)
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_rotate_follows_the_active_tab_with_a_result_not_saved(
        env, monkeypatch, qtbot):
    """The first tab shows a rotation not saved yet: back on it, Rotate is
    on again, as a second click turns that working copy further."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        rotate._run()
        qtbot.wait(20)
        assert win._viewer_has_unsaved()
        assert _rotate_on(rotate)
        _open_broken(win, env, qtbot)
        assert not _rotate_on(rotate)

        win._tab_bar.setCurrentIndex(0)
        qtbot.wait(20)

        assert win._viewer_has_unsaved()
        assert _rotate_on(rotate)
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_result_for_a_tab_closed_since_the_click_says_nothing(
        env, monkeypatch, qtbot):
    """The click read tab A, and A closed before the result arrived: the
    window drops the result (``_on_rotation_done``), and the status bar
    says nothing of it, not even that it was applied. Two tabs: the last
    tab closed stays as the empty tab, with the same viewer, and the
    result would be shown there."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        win._load_and_track(env.b)
        qtbot.wait(50)
        win._tab_bar.setCurrentIndex(0)
        qtbot.wait(20)
        ref = rotate._doc_source()
        assert ref is not None and _same(ref.path, env.a)
        # What the click read, from before the tab closed.
        monkeypatch.setattr(rotate, "_doc_source", lambda: ref)
        win._tab_bar.tabCloseRequested.emit(0)
        qtbot.wait(50)
        assert all(v is not ref.viewer for v in win._viewers)
        results = []
        rotate.rotation_done.connect(results.append)
        win._sb.showMessage("x")

        rotate._run()
        qtbot.wait(20)

        assert len(results) == 1 and results[0].viewer is ref.viewer
        assert win._sb.currentMessage() == "x"
        assert win._pipeline_state == {}
    finally:
        _close_window(win, qtbot, env.tmp)


def test_after_another_tab_closes_rotate_matches_the_active_document(
        env, monkeypatch, qtbot):
    """Three tabs, the third active and with no document, the first
    closed: the window stays on the third tab, now the second, and Rotate
    stays off, as it is on only when the window has a document to rotate.
    ``_close_tab`` takes the viewer out of the stack before it takes the
    tab out of the bar, so the tab change the bar then makes finds the
    stack in step (test_viewer_tab_order checks the stack), and the
    refresh in ``_on_tab_changed`` then reads the tab now shown. Rotate is
    off before and after the close, so this test does not show that the
    refresh runs; that is shown by
    ``test_closing_the_active_tab_turns_rotate_to_the_tab_shown_next``."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        win._load_and_track(env.b)
        qtbot.wait(50)
        _open_broken(win, env, qtbot)
        third = win._viewer
        assert win._tab_bar.currentIndex() == 2
        assert not _rotate_on(rotate)

        win._tab_bar.tabCloseRequested.emit(0)
        qtbot.wait(50)

        assert len(win._viewers) == 2
        assert win._viewer is third and win._tab_bar.currentIndex() == 1
        assert win._active_document() is None
        assert not _rotate_on(rotate)
        assert _rotate_on(rotate) == (win._active_document() is not None)
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


@pytest.mark.parametrize("closed", ["without_document", "with_document"])
def test_closing_the_active_tab_turns_rotate_to_the_tab_shown_next(
        env, monkeypatch, qtbot, closed):
    """Two tabs, the first active, closed through ``_close_current_tab``,
    the method Ctrl+W runs (the key itself is not pressed here), while
    Rotate is open: the window shows the second tab, and Rotate turns to
    it, on when it has a document and off when it has none. Removing the
    tab changes the current tab, and the refresh in ``_on_tab_changed``
    turns Rotate: without it, Rotate would stay as the closed tab had it."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        if closed == "without_document":
            win._load_and_track(env.b)
            qtbot.wait(50)
            win._tab_bar.setCurrentIndex(0)
            qtbot.wait(20)
            _reload_broken(win, env, qtbot)
        else:
            _open_broken(win, env, qtbot)
            win._tab_bar.setCurrentIndex(0)
            qtbot.wait(20)
        second = win._viewers[1]
        assert win._tab_bar.currentIndex() == 0
        assert _rotate_on(rotate) is (closed == "with_document")

        win._close_current_tab()  # what Ctrl+W runs; no key press
        qtbot.wait(50)

        assert win._viewers == [second] and win._viewer is second
        assert _rotate_on(rotate) is (closed == "without_document")
        assert _rotate_on(rotate) == (win._active_document() is not None)
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_the_last_tab_closed_turns_rotate_off_and_a_new_pdf_back_on(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        rotate, _item = _nav_item(win, TabRotar)
        assert _open_tool_on(win, qtbot, TabRotar, env.a) is rotate
        assert _rotate_on(rotate)

        win._tab_bar.tabCloseRequested.emit(0)
        qtbot.wait(50)
        # The panel stays open; the user closes it.
        assert win._current_tool == _ROTATE
        assert not _rotate_on(rotate)
        rotate._run()  # a click that arrives all the same
        assert env.warnings == [_NO_PDF]
        assert win._current_tool == _ROTATE
        env.warnings.clear()

        win._load_and_track(env.b)  # into the empty tab
        qtbot.wait(50)
        assert _rotate_on(rotate)
    finally:
        _close_window(win, qtbot, env.tmp)


def test_reopening_rotate_turns_it_on_again(env, monkeypatch, qtbot):
    """Closed, the page hears nothing: opening it again brings it up to
    date (``_try_auto_load``)."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate, item = _nav_item(win, TabRotar)
        _open_tool_on(win, qtbot, TabRotar, env.a)
        win._tab_bar.tabCloseRequested.emit(0)
        qtbot.wait(50)
        assert not _rotate_on(rotate)
        win._on_nav_clicked(item)  # closes Rotate
        assert win._current_tool == -1
        win._load_and_track(env.b)
        qtbot.wait(50)
        assert not _rotate_on(rotate)

        win._on_nav_clicked(item)
        qtbot.wait(20)

        assert win._current_tool == _ROTATE
        assert _rotate_on(rotate)
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_the_sync_turns_rotate_only(env, monkeypatch, qtbot):
    """Tab changes and a direct call: Rotate follows, and nothing loads a
    viewer, emits ``path_changed`` or changes a field."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        tab_a = win._viewer
        _open_broken(win, env, qtbot)
        tab_e = win._viewer
        rotate.edit_pages.setText("1")
        rotate.cmb_angle.setCurrentIndex(2)
        paths = [v.current_path() for v in win._viewers]

        loads = []
        for viewer in win._viewers:
            # The instance's load is the window's _wrapped.
            monkeypatch.setattr(viewer, "load",
                                lambda *a, _real=viewer.load, **k: (
                                    loads.append(("wrapped", a)), _real(*a, **k)))
        real_load = PdfViewerPanel.load
        monkeypatch.setattr(PdfViewerPanel, "load",
                            lambda self, *a, **k: (
                                loads.append(("class", a)),
                                real_load(self, *a, **k)))
        emitted = []
        fields = win.findChildren(DropFileEdit)
        assert fields, "the other tools' fields are what is watched"
        for field in fields:
            field.path_changed.connect(emitted.append)

        seen = []
        win._tab_bar.setCurrentIndex(0)
        qtbot.wait(20)
        seen.append(_rotate_on(rotate))
        win._tab_bar.setCurrentIndex(1)
        qtbot.wait(20)
        seen.append(_rotate_on(rotate))
        rotate.action_btn.setEnabled(True)  # out of step, on purpose
        win._refresh_tool_document_state()
        seen.append(_rotate_on(rotate))

        assert seen == [True, False, False]
        assert loads == []
        assert emitted == []
        assert rotate.edit_pages.text() == "1"
        assert rotate.cmb_angle.currentIndex() == 2
        assert [v.current_path() for v in win._viewers] == paths
        assert win._viewers == [tab_a, tab_e]
        assert env.warnings == [] and env.infos == []
    finally:
        _close_window(win, qtbot, env.tmp)


# -- labels --------------------------------------------------------------------


def test_the_labels_are_the_new_ones_in_every_language():
    data = _translations()
    for key, by_lang in _RELABELLED.items():
        assert {lang: data[lang][key] for lang in LANGUAGES} == by_lang, key
    for key, by_lang in _NEW.items():
        assert {lang: data[lang][key] for lang in by_lang} == by_lang, key
        assert all(data[lang][key].strip() for lang in LANGUAGES), key
    for lang in LANGUAGES:
        assert data[lang]["tool.rotate.180"] == "180°"
        for key in (*_RELABELLED, *_NEW):
            assert chr(0x2014) not in data[lang][key], (lang, key)  # em dash
            # t() gets no arguments for these, so a placeholder would show
            # as typed, "{name}" and all.
            assert _fields(data[lang][key]) == [], (lang, key)


def test_the_keys_rotate_no_longer_uses_are_gone():
    data = _translations()
    for lang in LANGUAGES:
        assert [k for k in _GONE if k in data[lang]] == [], lang
        assert "tool.rotate.desc" in data[lang], lang


def test_the_page_shows_the_new_labels(monkeypatch, qtbot):
    from app import i18n

    if not i18n._TRANSLATIONS:
        i18n._load_translations()
    monkeypatch.setattr(i18n, "_LANG", "pt")
    page = TabRotar(lambda *_: None)
    qtbot.addWidget(page)
    assert [page.cmb_angle.itemText(i) for i in range(page.cmb_angle.count())] \
        == ["90° para a direita", "180°", "90° para a esquerda"]
    assert page.action_btn.text() == "Rodar"


@pytest.mark.parametrize("index, rotation", [(0, 90), (1, 180), (2, 270)])
def test_to_the_right_is_clockwise_and_to_the_left_is_counter_clockwise(
        env, monkeypatch, qtbot, index, rotation):
    """PDF rotations turn clockwise: "90° to the left" is 270."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        rotate.cmb_angle.setCurrentIndex(index)
        rotate._run()
        qtbot.wait(20)
        assert _rotations(win._viewer.current_path()) == [rotation]
    finally:
        _close_window(win, qtbot, env.tmp)


# -- looks ---------------------------------------------------------------------


@pytest.fixture
def rotate_page(monkeypatch, qtbot):
    """A Rotate page in ``lang``, ``width`` px wide, under ``sheet``."""
    from app import i18n

    if not i18n._TRANSLATIONS:
        i18n._load_translations()
    made = []

    def build(lang: str, width: int, sheet: str):
        # Not set_language(): that one writes the user's config.
        monkeypatch.setattr(i18n, "_LANG", lang)
        page = TabRotar(lambda *_: None)
        made.append(page)
        page.setStyleSheet(sheet)
        page.resize(width, 700)
        page.show()
        _settle()
        return page

    yield build
    for page in made:
        page.close()
        page.deleteLater()


@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
def test_a_button_that_is_off_looks_off(dark, rotate_page):
    from app.styles import STYLE, STYLE_LIGHT

    page = rotate_page("en", 450, STYLE if dark else STYLE_LIGHT)
    button = page.action_btn
    button.setEnabled(True)
    _settle()
    on = button.grab().toImage()
    button.setEnabled(False)
    _settle()
    off = button.grab().toImage()
    assert on != off, button.text()
