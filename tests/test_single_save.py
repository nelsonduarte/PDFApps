"""The app's one Save: the floppy-disk icon in the top bar, and Ctrl+S.

The icon sits right after Open, the same size, with no text, and is never
turned off. The icon and Ctrl+S both run ``MainWindow._save_current_tool``,
which never runs a tool. In order:

1. the active tab has a result not saved yet: the Save dialog, for that
   tab (``_try_save_pipeline``, called with no argument);
2. the editor is open: its "Apply and save", always through the Save
   dialog (``TabEditar.apply_and_save_as``), even when its output field is
   filled in (compact mode). With nothing to apply, in Forms mode too, the
   status bar says so (a note the PDF already had is not the user's edit).
   A form cell still being edited is committed first. With the editor's
   PDF gone, the status bar says to open one. The editor's own button
   keeps writing to its output field, unless that is in the temp folder
   or another document's (test_editor_output_owner);
3. the active tab has no document: the status bar says to open one;
4. otherwise the status bar says there is nothing to save.

The toast of the pipeline tools has no Save of its own any more, and still
does not hide itself. Saving a result the editor has open moves the editor
to the saved copy (``TabEditar.follow_saved_copy``): left on the result,
its next save went into the temp folder.

Harness: test_overwrite_characterization's (``env``, ``_window``,
``_close_window``), with the Save dialog scripted by test_portal_phantom's
``_dialogs``.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import pymupdf
import pytest
import qtawesome as qta
import shiboken6
from pypdf import PdfReader
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QPushButton
from test_i18n_safety_keys import _fields
from test_no_hidden_temp_next_to_output import _make_form_pdf
from test_overwrite_characterization import (  # noqa: F401
    SPECS,
    _add_note,
    _close_window,
    _nav_item,
    _open_tool_on,
    _run,
    _same,
    _window,
    env,
)
from test_portal_phantom import _dialogs
from test_rotate_only_with_document import _shown
from test_rotate_panel import _open_broken, _reload_broken

from app.base import BasePage
from app.constants import _LQ, TEXT_PRI
from app.editor.canvas import PdfEditCanvas
from app.editor.tab import _MODE_FORMS, TabEditar
from app.i18n import t
from app.tools.extract import TabExtrair
from app.tools.rotate import TabRotar

ROOT = Path(__file__).resolve().parent.parent
LANGUAGES = ("en", "pt", "es", "fr", "de", "zh", "it", "nl")
_PIPELINE = ["extract", "reorder", "compress", "page_numbers",
             "nup", "watermark", "encrypt"]

# The texts that are neither pt nor en are proposals, to be checked by
# native speakers.
_NEW = {
    "btn.save": {
        "pt": "Guardar", "en": "Save", "es": "Guardar", "fr": "Enregistrer",
        "de": "Speichern", "zh": "保存", "it": "Salva", "nl": "Opslaan"},
    "pipeline.nothing_to_save": {
        "pt": "Não há alterações por guardar.", "en": "No changes to save.",
        "es": "No hay cambios que guardar.",
        "fr": "Aucune modification à enregistrer.",
        "de": "Keine Änderungen zum Speichern.", "zh": "没有需要保存的更改。",
        "it": "Nessuna modifica da salvare.",
        "nl": "Geen wijzigingen om op te slaan."},
}


@pytest.fixture(autouse=True)
def _page_dirs_in_the_tests_folder(monkeypatch, tmp_path):
    """A page makes its dir with ``mkdtemp`` and no ``dir``: here, in the
    test's own folder, not in the user's TEMP (as in
    test_pipeline_keep_other_tabs)."""
    folder = tmp_path / "temp ç"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


# -- helpers -----------------------------------------------------------------


def _icon(win) -> None:
    win._save_btn.click()


def _shortcut(win) -> None:
    (shortcut,) = [s for s in win.findChildren(QShortcut)
                   if s.key() == QKeySequence("Ctrl+S")]
    shortcut.activated.emit()


_GESTURES = {"icon": _icon, "ctrl_s": _shortcut}
_BOTH = pytest.mark.parametrize("gesture", list(_GESTURES))


def _close(win, qtbot, env) -> None:
    """``_close_window``, with the editor's edits dropped first: left, the
    window's close would ask about them."""
    editor = win.stack.widget(win._edit_tool_idx())
    editor._pending.clear()
    editor._pending_list.clear()
    _close_window(win, qtbot, env.tmp)


def _open_editor(win, qtbot, path: str = ""):
    """The editor, open in the window: on ``path`` loaded in a tab first
    (compact mode), or on nothing."""
    editor, item = _nav_item(win, TabEditar)
    if path:
        win._load_and_track(path)
        qtbot.wait(50)
    win._on_nav_clicked(item)
    # The form fields are read 200 ms after the PDF.
    qtbot.wait(300)
    assert win._current_tool == win._edit_tool_idx()
    return editor


def _files(folder: Path) -> set:
    return {str(p) for p in folder.rglob("*") if p.is_file()}


def _notes(path: str) -> list:
    doc = pymupdf.open(path)
    try:
        return [a.info.get("content") for page in doc for a in page.annots()]
    finally:
        doc.close()


def _text(path: str) -> str:
    doc = pymupdf.open(path)
    try:
        return "".join(page.get_text() for page in doc)
    finally:
        doc.close()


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


def _extract_result(win, qtbot, env) -> tuple:
    """Extract, run on A in compact mode: a result in A's tab, unsaved.
    Returns the page, the result's path and its bytes."""
    extract = _open_tool_on(win, qtbot, TabExtrair, env.a)
    _run(extract, SPECS["extract"], env)
    qtbot.wait(50)
    temp = win._viewer.current_path()
    assert win._viewer_has_unsaved()
    return extract, temp, Path(temp).read_bytes()


class _Timers:
    """``app.base.QTimer``, recording every ``singleShot`` and running
    none: the toast's hide timer is the only one base schedules."""

    def __init__(self):
        self.calls = []

    def singleShot(self, ms, fn):
        self.calls.append((ms, fn))


def _toast_buttons(page) -> list:
    toast = page._toast_widget
    return sorted(b.text() for b in toast.findChildren(QPushButton))


# -- the icon ----------------------------------------------------------------


def test_the_icon_sits_right_after_open_and_matches_it(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        btn, open_btn = win._save_btn, win._open_pdf_btn
        bar = win._workspace_bar.layout()
        assert bar.itemAt(bar.indexOf(open_btn) + 1).widget() is btn
        assert btn.objectName() == open_btn.objectName() == "viewer_nav_btn"
        assert btn.size() == open_btn.size()
        assert btn.text() == ""
        assert not btn.icon().isNull()
        assert btn.toolTip() == t("btn.save") + " (Ctrl+S)"
        assert btn.accessibleName() == t("btn.save") + " (Ctrl+S)"
        # Reached with Tab, right after Open.
        assert btn.focusPolicy() & Qt.FocusPolicy.TabFocus
        assert open_btn.nextInFocusChain() is btn
    finally:
        _close(win, qtbot, env)


def test_the_icon_follows_the_theme(env, monkeypatch, qtbot):
    real = qta.icon
    saves = []

    def _spy(*names, **kwargs):
        if names == ("fa5s.save",):
            saves.append(kwargs.get("color"))
        return real(*names, **kwargs)
    monkeypatch.setattr(qta, "icon", _spy)
    win = _window(monkeypatch, env.tmp)
    try:
        dark = win._dark_mode
        assert saves and saves[-1] == (TEXT_PRI if dark else _LQ)
        built = len(saves)

        win._toggle_theme()
        assert len(saves) == built + 1
        assert saves[-1] == (_LQ if dark else TEXT_PRI)

        win._toggle_theme()
        assert len(saves) == built + 2
        assert saves[-1] == (TEXT_PRI if dark else _LQ)
    finally:
        _close(win, qtbot, env)


def test_the_icon_is_on_from_the_start(env, monkeypatch, qtbot):
    """Was R4c's test_save_starts_off: the one Save is never off."""
    win = _window(monkeypatch, env.tmp)
    try:
        assert win._active_document() is None
        assert win._save_btn.isEnabled()
    finally:
        _close(win, qtbot, env)


def test_the_icon_stays_on_with_nothing_to_save_and_after_a_click(
        env, monkeypatch, qtbot):
    """Was R4c's test_save_is_off_with_nothing_to_save_and_on_after_a_click:
    on in every state, and a click with nothing to save says so."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        assert win._save_btn.isEnabled()
        asked = _dialogs(monkeypatch, "")

        win._save_btn.click()
        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
        assert win._save_btn.isEnabled()

        rotate._run()
        qtbot.wait(20)
        assert win._viewer_has_unsaved()
        assert win._save_btn.isEnabled()
        assert asked == []
        assert env.warnings == [] and env.infos == []
    finally:
        _close(win, qtbot, env)


def test_the_icon_is_on_with_the_editor_open_on_nothing(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        _open_editor(win, qtbot)
        assert win._save_btn.isEnabled()
    finally:
        _close(win, qtbot, env)


def test_the_icon_has_no_shortcut_of_its_own(env, monkeypatch, qtbot):
    """Ctrl+S is the window's one shortcut: a second one on the button
    would be ambiguous, and Qt then runs neither."""
    win = _window(monkeypatch, env.tmp)
    try:
        assert win._save_btn.shortcut().isEmpty()
        assert len([s for s in win.findChildren(QShortcut)
                    if s.key() == QKeySequence("Ctrl+S")]) == 1
    finally:
        _close(win, qtbot, env)


# -- a result not saved yet ----------------------------------------------------


@_BOTH
def test_a_result_is_saved_through_the_dialog(env, monkeypatch, qtbot, gesture):
    win = _window(monkeypatch, env.tmp)
    try:
        extract, _temp, result = _extract_result(win, qtbot, env)
        original = Path(env.a).read_bytes()
        runs = []
        monkeypatch.setattr(extract, "_run", lambda *a, **k: runs.append(a))
        saved = str(env.tmp / "guardado ç.pdf")
        asked = _dialogs(monkeypatch, saved)

        _GESTURES[gesture](win)
        qtbot.wait(50)

        assert len(asked) == 1
        assert Path(saved).read_bytes() == result
        assert _same(win._viewer.current_path(), saved)
        assert win._tab_bar.tabText(0) == "guardado ç.pdf"
        assert win._pipeline_state == {}
        assert win._sb.currentMessage() == t("pipeline.saved")
        assert Path(env.a).read_bytes() == original
        assert runs == []
        assert win._save_btn.isEnabled()
        assert env.warnings == [] and env.infos == []

        # Saved: a second gesture has nothing to save.
        _GESTURES[gesture](win)
        assert len(asked) == 1
        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
    finally:
        _close(win, qtbot, env)


def test_the_icon_asks_the_window_once_with_no_argument(env, monkeypatch, qtbot):
    """Was R4c's test_save_asks_the_window_once_with_no_argument. No
    argument: ``_try_save_pipeline`` then saves the active tab. Connected
    to it straight, ``clicked(bool)`` handed it False as the viewer, and
    nothing was saved."""
    from app.window import MainWindow

    calls = []
    unset = object()

    # The real one's signature: PySide6 hands a slot as many of the
    # signal's arguments as the slot's positional parameters take, so a
    # spy with *args would never be handed the checked flag.
    def _spy(self, viewer=unset):
        calls.append(viewer)
        return False
    monkeypatch.setattr(MainWindow, "_try_save_pipeline", _spy)
    win = _window(monkeypatch, env.tmp)
    try:
        _extract_result(win, qtbot, env)

        win._save_btn.click()
        qtbot.wait(20)

        assert calls == [unset]
    finally:
        _close(win, qtbot, env)


def test_space_on_the_focused_icon_saves(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        _extract, _temp, result = _extract_result(win, qtbot, env)
        saved = str(env.tmp / "teclado ç.pdf")
        asked = _dialogs(monkeypatch, saved)

        qtbot.keyClick(win._save_btn, Qt.Key.Key_Space)
        qtbot.wait(50)

        assert len(asked) == 1
        assert Path(saved).read_bytes() == result
        assert win._pipeline_state == {}
    finally:
        _close(win, qtbot, env)


def test_the_icon_saves_rotates_result_in_the_active_tab(env, monkeypatch, qtbot):
    """Was R4c's test_save_saves_the_active_tab_and_turns_itself_off, with
    Rotate's own Save gone: the icon saves, and stays on."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        toasts = []
        monkeypatch.setattr(rotate, "_show_toast",
                            lambda *a, **k: toasts.append(("toast", a)))
        monkeypatch.setattr(rotate, "_pipeline_success",
                            lambda *a, **k: toasts.append(("success", a)))
        original = Path(env.a).read_bytes()
        rotate._run()
        qtbot.wait(20)
        assert win._sb.currentMessage() == t("tool.rotate.status.applied")
        saved = str(env.tmp / "rodado ç.pdf")
        asked = _dialogs(monkeypatch, saved)

        win._save_btn.click()
        qtbot.wait(50)

        assert len(asked) == 1
        assert _rotations(saved) == [90]
        assert _same(win._viewer.current_path(), saved)
        assert win._tab_bar.tabText(0) == "rodado ç.pdf"
        assert win._pipeline_state == {}
        assert win._save_btn.isEnabled()
        assert win._sb.currentMessage() == t("pipeline.saved")
        assert Path(env.a).read_bytes() == original
        assert toasts == []
        assert env.warnings == [] and env.infos == []
    finally:
        _close(win, qtbot, env)


def test_the_icon_saves_only_the_active_tab_while_another_keeps_its_result(
        env, monkeypatch, qtbot):
    """Was R4c's test_save_turns_itself_off_while_another_tab_keeps_its_result:
    B saved while A keeps a result. ``_cleanup_pipeline`` drops B's state
    and returns early, A being still unsaved; the next click, on B, has
    nothing to save and says so."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        _pipe(rotate, env)
        rotate._run()
        qtbot.wait(20)
        tab_a = win._viewer
        win._load_and_track(env.b)
        qtbot.wait(50)
        rotate._run()
        qtbot.wait(20)
        assert win._tab_bar.currentIndex() == 1
        assert win._viewer_has_unsaved(tab_a) and win._viewer_has_unsaved()
        saved = str(env.tmp / "bravo rodado ç.pdf")
        asked = _dialogs(monkeypatch, saved)

        win._save_btn.click()
        qtbot.wait(50)

        assert _rotations(saved) == [90, 90, 90]
        assert win._viewer_has_unsaved(tab_a)
        assert not win._viewer_has_unsaved()
        assert win._save_btn.isEnabled()

        win._save_btn.click()
        assert len(asked) == 1
        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
        assert win._viewer_has_unsaved(tab_a)
        assert env.warnings == [] and env.infos == []
    finally:
        _close(win, qtbot, env)


def test_another_tools_result_keeps_a_toast_with_no_save(env, monkeypatch, qtbot):
    """Was R4c's test_another_tools_result_turns_save_on_and_keeps_its_toast.
    The other tools keep their toast and the status bar's pipeline.applied;
    the toast has no Save, and the icon saves their result from any tool."""
    win = _window(monkeypatch, env.tmp)
    try:
        extract, _temp, result = _extract_result(win, qtbot, env)
        toast = getattr(extract, "_toast_widget", None)
        assert toast is not None
        assert _toast_buttons(extract) == sorted(
            [t("toast.open_file"), t("toast.open_folder")])
        assert win._sb.currentMessage() == t("pipeline.applied")

        rotate, item = _nav_item(win, TabRotar)
        win._on_nav_clicked(item)
        qtbot.wait(20)
        assert win._current_tool == win.stack.indexOf(rotate)
        saved = str(env.tmp / "extraido ç.pdf")
        _dialogs(monkeypatch, saved)

        win._save_btn.click()
        qtbot.wait(50)

        assert Path(saved).read_bytes() == result
        assert win._pipeline_state == {}
    finally:
        _close(win, qtbot, env)


# -- nothing to save, no document ----------------------------------------------


@_BOTH
@pytest.mark.parametrize("cls", [TabRotar, TabExtrair],
                         ids=["rotate", "extract"])
def test_a_document_with_nothing_to_save_runs_no_tool(
        env, monkeypatch, qtbot, gesture, cls):
    """Ctrl+S used to run the open tool (R4d): now neither gesture does."""
    win = _window(monkeypatch, env.tmp)
    try:
        page = _open_tool_on(win, qtbot, cls, env.a)
        runs = []
        monkeypatch.setattr(page, "_run", lambda *a, **k: runs.append(a))
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))
        files = _files(env.tmp)

        _GESTURES[gesture](win)
        qtbot.wait(20)

        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
        assert runs == []
        assert asked == []
        assert _files(env.tmp) == files
        assert win._pipeline_state == {}
        assert env.warnings == [] and env.infos == []
    finally:
        _close(win, qtbot, env)


@_BOTH
@pytest.mark.parametrize("tool", [None, TabExtrair], ids=["no_tool", "extract"])
def test_no_document_says_to_open_one_in_the_status_bar(
        env, monkeypatch, qtbot, gesture, tool):
    win = _window(monkeypatch, env.tmp)
    try:
        if tool is not None:
            page, item = _nav_item(win, tool)
            win._on_nav_clicked(item)
            qtbot.wait(20)
            runs = []
            monkeypatch.setattr(page, "_run", lambda *a, **k: runs.append(a))
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))

        _GESTURES[gesture](win)

        assert win._active_document() is None
        assert win._sb.currentMessage() == t("msg.open_pdf_first")
        assert asked == []
        assert env.warnings == [] and env.infos == []
        if tool is not None:
            assert runs == []
    finally:
        _close(win, qtbot, env)


def test_closing_the_last_tab_leaves_the_icon_on_saying_to_open_a_pdf(
        env, monkeypatch, qtbot):
    """The last tab closed goes back to the placeholder, with no document:
    the icon stays on there too, and a click on it says to open a PDF."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        qtbot.wait(50)
        assert win._active_document() is not None
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))

        win._close_tab(0)
        qtbot.wait(20)

        assert win._tab_bar.count() == 1
        assert win._active_document() is None
        assert win._save_btn.isEnabled()
        win._sb.clearMessage()
        win._save_btn.click()
        assert win._sb.currentMessage() == t("msg.open_pdf_first")
        assert asked == []
        assert env.warnings == [] and env.infos == []
    finally:
        _close(win, qtbot, env)


@_BOTH
def test_a_tab_whose_load_failed_says_to_open_a_pdf(
        env, monkeypatch, qtbot, gesture):
    """A load into the tab that fails keeps the old path with no document
    (``_reload_broken``). A path alone is not a document: the Save says to
    open one, not that there is nothing to save."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        qtbot.wait(50)
        _reload_broken(win, env, qtbot)
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))
        files = _files(env.tmp)
        win._sb.clearMessage()

        _GESTURES[gesture](win)
        qtbot.wait(20)

        assert win._sb.currentMessage() == t("msg.open_pdf_first")
        assert asked == []
        assert env.warnings == [] and env.infos == [] and env.modals == []
        assert _files(env.tmp) == files
    finally:
        _close(win, qtbot, env)


# -- the editor --------------------------------------------------------------


@_BOTH
def test_the_editor_asks_where_to_save_even_with_its_output_filled_in(
        env, monkeypatch, qtbot, gesture):
    """D2: in compact mode the editor's output is filled in (``_edited``),
    and its own button writes there without asking. The window's Save
    always asks."""
    win = _window(monkeypatch, env.tmp)
    try:
        editor = _open_editor(win, qtbot, env.a)
        prefilled = os.path.splitext(env.a)[0] + "_edited.pdf"
        assert _same(editor._drop_out.path(), prefilled)
        _add_note(editor, env)
        original = Path(env.a).read_bytes()
        pick = str(env.tmp / "escolhido ç.pdf")
        asked = _dialogs(monkeypatch, pick)

        _GESTURES[gesture](win)
        qtbot.wait(50)

        assert len(asked) == 1
        assert _same(asked[0], prefilled)
        assert _notes(pick) == ["nota"]
        assert not os.path.exists(prefilled)
        assert Path(env.a).read_bytes() == original
        assert env.infos == [(t("msg.done"), t("msg.pdf_saved", path=pick))]
        assert env.warnings == []
        assert editor._user_pending == []
    finally:
        _close(win, qtbot, env)


def test_the_editors_own_button_still_writes_to_its_output_field(
        env, monkeypatch, qtbot):
    """D2 is for the window's Save only: "Apply and save" in the editor's
    panel keeps its behaviour. Its ``clicked(bool)`` reaches ``_run``,
    whose one parameter is keyword-only, with no argument."""
    win = _window(monkeypatch, env.tmp)
    try:
        editor = _open_editor(win, qtbot, env.a)
        prefilled = editor._drop_out.path()
        _add_note(editor, env)
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))
        (apply_btn,) = [b for b in editor._action_bar.findChildren(QPushButton)
                        if b.text() == t("btn.apply_save")]

        apply_btn.click()
        qtbot.wait(50)

        assert asked == []
        assert _notes(prefilled) == ["nota"]
        assert len(env.infos) == 1
    finally:
        _close(win, qtbot, env)


@_BOTH
def test_the_editor_with_no_edits_says_so_in_the_status_bar(
        env, monkeypatch, qtbot, gesture):
    """Not the msg.no_pending box of its own button: a click on a button
    that is always on is not interrupted."""
    win = _window(monkeypatch, env.tmp)
    try:
        _open_editor(win, qtbot, env.a)
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))
        files = _files(env.tmp)

        _GESTURES[gesture](win)
        qtbot.wait(20)

        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
        assert asked == []
        assert _files(env.tmp) == files
        assert env.warnings == [] and env.infos == []
    finally:
        _close(win, qtbot, env)


def test_the_editor_open_on_nothing_says_to_open_a_pdf(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        _open_editor(win, qtbot)
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))

        win._save_btn.click()

        assert win._sb.currentMessage() == t("msg.open_pdf_first")
        assert asked == []
        assert env.warnings == [] and env.infos == []
    finally:
        _close(win, qtbot, env)


def test_the_editor_saves_its_own_pdf_with_no_document_in_the_tab(
        env, monkeypatch, qtbot):
    """The editor can hold a PDF the tab does not (here a file that is not
    a PDF opened in a new tab, which is then the active one): its branch
    comes before the "no document" one."""
    win = _window(monkeypatch, env.tmp)
    try:
        editor = _open_editor(win, qtbot, env.a)
        _add_note(editor, env)
        _open_broken(win, env, qtbot)
        assert _same(editor._doc_path, env.a)
        assert len(editor._user_pending) == 1
        pick = str(env.tmp / "sem separador ç.pdf")
        asked = _dialogs(monkeypatch, pick)

        win._save_btn.click()
        qtbot.wait(50)

        assert len(asked) == 1
        assert _notes(pick) == ["nota"]
        assert env.infos == [(t("msg.done"), t("msg.pdf_saved", path=pick))]
    finally:
        _close(win, qtbot, env)


def _forms_editor(win, qtbot, env):
    form = _make_form_pdf(env.tmp / "formulário ç.pdf")
    editor = _open_editor(win, qtbot, form)
    editor._on_mode_btn(editor._mode_btns[_MODE_FORMS])
    assert editor._mode_idx == _MODE_FORMS
    assert editor._form_table.rowCount() == 1
    assert editor._form_table.item(0, 1).text() == "antes"
    return editor, form


def test_forms_with_no_value_changed_says_so_in_the_status_bar(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        _forms_editor(win, qtbot, env)
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))
        files = _files(env.tmp)

        win._save_btn.click()

        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
        assert asked == []
        assert _files(env.tmp) == files
        assert env.warnings == [] and env.infos == []
    finally:
        _close(win, qtbot, env)


def test_forms_with_a_value_changed_asks_and_saves_it_once(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        editor, form = _forms_editor(win, qtbot, env)
        original = Path(form).read_bytes()
        editor._form_table.item(0, 1).setText("depois")
        pick = str(env.tmp / "preenchido ç.pdf")
        asked = _dialogs(monkeypatch, pick)

        win._save_btn.click()
        qtbot.wait(50)

        assert len(asked) == 1
        assert PdfReader(pick).get_fields()["nome"]["/V"] == "depois"
        assert Path(form).read_bytes() == original
        assert env.infos == [(t("msg.done"), t("msg.form_saved", path=pick))]

        # Saved: the same values again are nothing to save.
        win._save_btn.click()
        assert len(asked) == 1
        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
    finally:
        _close(win, qtbot, env)


def test_a_forms_save_that_fails_leaves_the_values_to_save(
        env, monkeypatch, qtbot):
    """The values count as saved once written, not before: a write that
    fails (here into a folder that is gone by then) leaves them to save,
    and the next Save asks again and writes them. Marked saved before the
    write, the next Save said there was nothing to save, and the value was
    never written."""
    win = _window(monkeypatch, env.tmp)
    try:
        editor, form = _forms_editor(win, qtbot, env)
        original = Path(form).read_bytes()
        editor._form_table.item(0, 1).setText("depois")
        gone = env.tmp / "pasta que já não existe ç"
        asked = _dialogs(monkeypatch, str(gone / "preenchido ç.pdf"))

        win._save_btn.click()
        qtbot.wait(50)

        assert len(asked) == 1
        assert [type(e[0]) for e in env.errors] == [FileNotFoundError]
        env.errors.clear()
        assert env.infos == []
        assert not gone.exists()

        pick = str(env.tmp / "preenchido ç.pdf")
        asked = _dialogs(monkeypatch, pick)

        win._save_btn.click()
        qtbot.wait(50)

        assert len(asked) == 1
        assert PdfReader(pick).get_fields()["nome"]["/V"] == "depois"
        assert Path(form).read_bytes() == original
        assert env.infos == [(t("msg.done"), t("msg.form_saved", path=pick))]
    finally:
        _close(win, qtbot, env)


def _pdf_with_a_note(path: Path) -> str:
    """A PDF that already carries a text note."""
    doc = pymupdf.open()
    try:
        page = doc.new_page()
        page.insert_text((72, 72), "NOTA ANTIGA")
        page.add_text_annot((72, 140), "nota que já existia")
        doc.save(str(path))
    finally:
        doc.close()
    return str(path)


@_BOTH
def test_a_note_the_pdf_already_had_is_nothing_to_save(
        env, monkeypatch, qtbot, gesture):
    """The editor shows the PDF's own notes as edits (``_pending``), but
    none is the user's (``_user_pending``): nothing to save, in the status
    bar, with no dialog and no box. Counted as an edit, the Save asked
    where to save, then said "no pending edits" in a box."""
    win = _window(monkeypatch, env.tmp)
    try:
        noted = _pdf_with_a_note(env.tmp / "com nota antiga ç.pdf")
        editor = _open_editor(win, qtbot, noted)
        assert editor._pending
        assert editor._user_pending == []
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))
        files = _files(env.tmp)

        _GESTURES[gesture](win)
        qtbot.wait(20)

        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
        assert asked == []
        assert env.warnings == [] and env.infos == [] and env.modals == []
        assert _files(env.tmp) == files
    finally:
        _close(win, qtbot, env)


@_BOTH
def test_the_editor_on_a_file_that_is_gone_says_to_open_a_pdf(
        env, monkeypatch, qtbot, gesture):
    """The editor's PDF deleted behind its back, with an edit pending: the
    status bar says to open a PDF, as with none open, with no box (the
    msg.open_pdf_first box is its own button's). The edit stays."""
    win = _window(monkeypatch, env.tmp)
    try:
        editor = _open_editor(win, qtbot, env.a)
        _add_note(editor, env)
        gone = env.tmp / "apagado ç.pdf"
        shutil.copyfile(env.a, gone)
        editor._doc_path = str(gone)
        gone.unlink()
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))
        files = _files(env.tmp)

        _GESTURES[gesture](win)
        qtbot.wait(20)

        assert win._sb.currentMessage() == t("msg.open_pdf_first")
        assert asked == []
        assert env.warnings == [] and env.infos == [] and env.modals == []
        assert _files(env.tmp) == files
        assert len(editor._user_pending) == 1
    finally:
        _close(win, qtbot, env)


def _edit_cell(editor, qtbot, text: str):
    """The form's value cell opened for editing, ``text`` typed in it and
    not committed: the table still holds the old value."""
    table = editor._form_table
    table.setCurrentCell(0, 1)
    table.editItem(table.item(0, 1))
    qtbot.wait(20)
    cell = table.indexWidget(table.currentIndex())
    assert cell is not None
    cell.setFocus()
    cell.selectAll()
    qtbot.keyClicks(cell, text)
    assert cell.text() == text
    assert table.item(0, 1).text() == "antes"
    return cell


def _ctrl_s_presses(win) -> list:
    """Each time the window's Ctrl+S shortcut fires."""
    (shortcut,) = [s for s in win.findChildren(QShortcut)
                   if s.key() == QKeySequence("Ctrl+S")]
    presses = []
    shortcut.activated.connect(lambda: presses.append(1))
    return presses


def test_ctrl_s_in_a_form_cell_being_edited_saves_what_was_typed(
        env, monkeypatch, qtbot):
    """A real Ctrl+S from the cell's editor: the window's shortcut takes
    the key with the focus still in the cell. The Save commits the cell
    first; without that, the table held the old value and the status bar
    said there was nothing to save."""
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        editor, form = _forms_editor(win, qtbot, env)
        original = Path(form).read_bytes()
        cell = _edit_cell(editor, qtbot, "na celula")
        assert QApplication.focusWidget() is cell
        pick = str(env.tmp / "célula ç.pdf")
        asked = _dialogs(monkeypatch, pick)
        presses = _ctrl_s_presses(win)

        qtbot.keyClick(cell, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        qtbot.wait(50)

        assert presses == [1]
        assert len(asked) == 1
        assert PdfReader(pick).get_fields()["nome"]["/V"] == "na celula"
        assert editor._form_table.item(0, 1).text() == "na celula"
        assert editor._form_table.indexWidget(editor._form_table.currentIndex()) is None
        assert Path(form).read_bytes() == original
        assert env.infos == [(t("msg.done"), t("msg.form_saved", path=pick))]
    finally:
        _close(win, qtbot, env)


def test_a_click_on_the_icon_with_a_form_cell_being_edited_saves_it(
        env, monkeypatch, qtbot):
    """The icon's path, unchanged: the click commits the cell by taking
    the focus, then the Save writes it."""
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        editor, _form = _forms_editor(win, qtbot, env)
        _edit_cell(editor, qtbot, "no icone")
        pick = str(env.tmp / "ícone ç.pdf")
        asked = _dialogs(monkeypatch, pick)

        qtbot.mouseClick(win._save_btn, Qt.MouseButton.LeftButton)
        qtbot.wait(50)

        assert len(asked) == 1
        assert PdfReader(pick).get_fields()["nome"]["/V"] == "no icone"
        assert env.infos == [(t("msg.done"), t("msg.form_saved", path=pick))]
    finally:
        _close(win, qtbot, env)


def test_a_form_value_typed_then_another_mode_saves_nothing(
        env, monkeypatch, qtbot):
    """Typed in a cell, then another mode (the cell commits as the focus
    leaves it): outside Forms mode the form's values are not the editor's
    to save, so Ctrl+S writes nothing and asks nothing."""
    win = _shown(_window(monkeypatch, env.tmp), qtbot)
    try:
        editor, _form = _forms_editor(win, qtbot, env)
        _edit_cell(editor, qtbot, "fora")
        editor._on_mode_btn(editor._mode_btns[0])
        assert editor._mode_idx != _MODE_FORMS
        asked = _dialogs(monkeypatch, str(env.tmp / "nunca.pdf"))
        files = _files(env.tmp)
        presses = _ctrl_s_presses(win)

        qtbot.keyClick(QApplication.focusWidget() or win, Qt.Key.Key_S,
                       Qt.KeyboardModifier.ControlModifier)
        qtbot.wait(50)

        assert presses == [1]
        assert win._sb.currentMessage() == t("pipeline.nothing_to_save")
        assert asked == []
        assert _files(env.tmp) == files
        assert env.warnings == [] and env.infos == [] and env.modals == []
    finally:
        _close(win, qtbot, env)


@_BOTH
def test_saving_a_result_the_editor_has_open_moves_the_editor_to_the_copy(
        env, monkeypatch, qtbot, gesture):
    """B2. The editor opened on a result not saved yet: the gesture saves
    the result first (its edits stay), and the editor goes on from the
    saved copy. Left on the result, on Windows it held the file open, so
    the cleanup could not delete it, and its next save went into the temp
    folder without asking (its output was derived from the result)."""
    win = _window(monkeypatch, env.tmp)
    try:
        _extract, temp, result = _extract_result(win, qtbot, env)
        page_dir = os.path.dirname(temp)
        editor, item = _nav_item(win, TabEditar)
        win._on_nav_clicked(item)
        qtbot.wait(300)
        assert _same(editor._doc_path, temp)
        _add_note(editor, env)
        saved = str(env.tmp / "guardado ç.pdf")
        asked = _dialogs(monkeypatch, saved)

        _GESTURES[gesture](win)
        qtbot.wait(50)

        # The result first: saved as it was, without the note.
        assert len(asked) == 1
        assert Path(saved).read_bytes() == result
        assert win._pipeline_state == {}
        assert _same(editor._doc_path, saved)
        assert _same(editor._drop_in.path(), saved)
        assert _same(editor._drop_out.path(),
                     os.path.splitext(saved)[0] + "_edited.pdf")
        assert _same(editor._canvas._doc.name, saved)
        assert len(editor._user_pending) == 1
        assert not os.path.exists(temp)
        assert not os.path.exists(page_dir)

        # Then the edits, through the dialog, next to the saved copy.
        pick = str(env.tmp / "com nota ç.pdf")
        asked = _dialogs(monkeypatch, pick)
        files = _files(env.tmp)

        _GESTURES[gesture](win)
        qtbot.wait(50)

        assert len(asked) == 1
        assert _same(asked[0], os.path.splitext(saved)[0] + "_edited.pdf")
        assert _files(env.tmp) - files == {pick}
        assert _notes(pick) == ["nota"]
        assert _text(pick) == _text(saved)
        assert env.infos == [(t("msg.done"), t("msg.pdf_saved", path=pick))]
        assert env.warnings == []
    finally:
        _close(win, qtbot, env)


def test_the_editor_on_another_file_stays_where_it_is(env, monkeypatch, qtbot):
    tab = TabEditar(lambda *_: None)
    qtbot.addWidget(tab)
    tab._load_pdf(env.a)
    out = tab._drop_out.path()
    copy = str(env.tmp / "cópia ç.pdf")
    shutil.copyfile(env.b, copy)
    try:
        tab.follow_saved_copy(env.b, copy)

        assert _same(tab._doc_path, env.a)
        assert _same(tab._drop_out.path(), out)
        assert _same(tab._canvas._doc.name, env.a)
    finally:
        tab._canvas.close_doc()


def test_an_output_the_user_picked_is_kept_when_the_editor_moves(
        env, monkeypatch, qtbot):
    tab = TabEditar(lambda *_: None)
    qtbot.addWidget(tab)
    tab._load_pdf(env.a)
    picked = str(env.tmp / "escolha ç.pdf")
    tab._drop_out.set_path(picked)
    copy = str(env.tmp / "cópia ç.pdf")
    shutil.copyfile(env.a, copy)
    try:
        tab.follow_saved_copy(env.a, copy)

        assert _same(tab._doc_path, copy)
        assert _same(tab._drop_out.path(), picked)
    finally:
        tab._canvas.close_doc()


class _Pool:
    """``QThreadPool`` for app.editor.canvas: records the render jobs and
    runs none."""

    def __init__(self):
        self.jobs = []

    def globalInstance(self):
        return self

    def setMaxThreadCount(self, n):
        pass

    def start(self, job):
        self.jobs.append(job)


def _canvas_on_a_copy(tmp_path, qtbot):
    from test_overwrite_characterization import _make_pdf

    first = _make_pdf(tmp_path / "primeiro ç.pdf", "UM", 3)
    copy = str(tmp_path / "cópia ç.pdf")
    shutil.copyfile(first, copy)
    canvas = PdfEditCanvas()
    qtbot.addWidget(canvas)
    canvas.resize(600, 800)
    canvas.load(first)
    qtbot.wait(20)
    return canvas, first, copy


def test_the_canvas_follows_a_copy_and_lets_go_of_the_file(
        tmp_path, qtbot, monkeypatch):
    """Same page, same zoom, read from the copy; the first file is no
    longer held open (on Windows it could not be deleted)."""
    monkeypatch.setattr("app.editor.canvas.QThreadPool", _Pool())
    canvas, first, copy = _canvas_on_a_copy(tmp_path, qtbot)
    canvas.set_page(2)
    canvas.zoom_in()
    zoom = canvas._zoom_factor
    try:
        assert canvas.follow_copy(copy) is True

        assert canvas._path == copy
        assert _same(canvas._doc.name, copy)
        assert canvas._page_idx == 2
        assert canvas._zoom_factor == zoom
        os.remove(first)
    finally:
        canvas.close_doc()


def test_the_canvas_queues_again_from_the_copy_what_was_not_drawn(
        tmp_path, qtbot, monkeypatch):
    """A job queued for the first file finds it deleted: its page, left in
    ``_pending``, was never queued again and stayed blank."""
    pool = _Pool()
    monkeypatch.setattr("app.editor.canvas.QThreadPool", pool)
    canvas, first, copy = _canvas_on_a_copy(tmp_path, qtbot)
    try:
        queued = sorted(job._idx for job in pool.jobs)
        assert queued and {job._path for job in pool.jobs} == {first}
        pool.jobs.clear()

        canvas.follow_copy(copy)

        assert sorted(job._idx for job in pool.jobs) == queued
        assert {job._path for job in pool.jobs} == {copy}
        assert {job._gen for job in pool.jobs} == {canvas._gen}
    finally:
        canvas.close_doc()


# -- the toast ---------------------------------------------------------------


@pytest.mark.parametrize("spec_id", _PIPELINE)
def test_the_pipeline_toast_has_no_save_and_stays(
        env, monkeypatch, qtbot, spec_id):
    """D3 (T1'): the toast keeps its Open buttons and does not hide
    itself; its Save went with the window's one."""
    spec = SPECS[spec_id]
    timers = _Timers()
    monkeypatch.setattr("app.base.QTimer", timers)
    win = _window(monkeypatch, env.tmp)
    try:
        page, item = _nav_item(win, spec.cls)
        env.prepare(page, spec)
        win._load_and_track(env.a)
        qtbot.wait(50)
        win._on_nav_clicked(item)
        qtbot.wait(50)
        assert page._pipeline_active
        spec.before_run(page, env)
        page.action_btn.click()
        qtbot.wait(50)

        assert win._viewer_has_unsaved()
        assert page._toast_widget.isVisibleTo(page)
        assert _toast_buttons(page) == sorted(
            [t("toast.open_file"), t("toast.open_folder")])
        assert timers.calls == []
    finally:
        _close(win, qtbot, env)


def test_a_toast_that_is_not_persistent_hides_after_8_seconds(
        env, monkeypatch, qtbot):
    timers = _Timers()
    monkeypatch.setattr("app.base.QTimer", timers)
    page = TabExtrair(lambda *_: None)
    qtbot.addWidget(page)

    page._show_toast("Feito", env.a)

    assert [ms for ms, _fn in timers.calls] == [8000]
    toast = page._toast_widget
    assert toast.isVisibleTo(page)
    timers.calls[0][1]()
    assert not toast.isVisibleTo(page)


def test_a_persistent_toast_schedules_no_hide(env, monkeypatch, qtbot):
    timers = _Timers()
    monkeypatch.setattr("app.base.QTimer", timers)
    page = TabExtrair(lambda *_: None)
    qtbot.addWidget(page)

    page._show_toast("Feito", env.a, persistent=True)

    assert timers.calls == []
    assert page._toast_widget.isVisibleTo(page)


def test_the_hide_timer_leaves_a_toast_already_deleted_alone(
        env, monkeypatch, qtbot):
    """A newer toast deletes the older one before its 8 s are up; the old
    timer must not touch the dead object (``isValid``, PySide6 having no
    QPointer)."""
    timers = _Timers()
    monkeypatch.setattr("app.base.QTimer", timers)
    page = TabExtrair(lambda *_: None)
    qtbot.addWidget(page)
    page._show_toast("Primeiro", env.a)
    first = page._toast_widget
    page._show_toast("Segundo", env.a)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not shiboken6.isValid(first)
    assert len(timers.calls) == 2

    timers.calls[0][1]()  # the first toast's timer, after its deletion

    assert page._toast_widget.isVisibleTo(page)


def test_the_pages_have_no_save_signal_any_more():
    """The toast's Save was the only sender of pipeline_save_requested."""
    from app.window import NAV_ITEMS

    assert not hasattr(BasePage, "pipeline_save_requested")
    assert [cls.__name__ for _key, _icon, cls in NAV_ITEMS
            if hasattr(cls, "pipeline_save_requested")] == []


# -- i18n --------------------------------------------------------------------


def _translations() -> dict:
    return json.loads((ROOT / "app" / "translations.json")
                      .read_text(encoding="utf-8"))


def test_the_new_keys_in_every_language():
    data = _translations()
    assert tuple(data) == LANGUAGES
    for key, by_lang in _NEW.items():
        assert {lang: data[lang][key] for lang in LANGUAGES} == by_lang, key
        for lang in LANGUAGES:
            text = data[lang][key]
            assert text.strip() == text and text, (lang, key)
            assert "\N{EM DASH}" not in text, (lang, key)
            assert _fields(text) == [], (lang, key)


def test_rotates_status_names_the_save_by_its_label():
    """tool.rotate.status.applied (unchanged, D6) tells the user to use
    Save: in every language it names the icon by its label."""
    data = _translations()
    for lang in LANGUAGES:
        assert data[lang]["btn.save"] in data[lang]["tool.rotate.status.applied"], lang
        assert "tool.rotate.save" not in data[lang], lang
