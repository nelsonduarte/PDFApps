"""The editor's "Apply and save" asks before it writes where it should not.

Its output field is filled in when a PDF is opened, and hidden in compact
mode. Two paths it could hold were written with no question:

* the pipeline's temp folder, when the editor had a tool's unsaved result
  open: the saved file went away with the folder;
* another document's file: the editor had moved on to a second PDF and the
  field stayed at the first one's output, so a file saved for the first
  was replaced by the second; or the window's Save had put another result
  in the field's file.

In both cases the editor's own button now opens the Save dialog, as the
window's Save (the top bar's icon, Ctrl+S) always does. For a result, the
dialog starts next to the user's own file, never in the temp folder. An
output picked for the document that is open is still written with no
question, and so is the one filled in for it.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest
from pypdf import PdfReader
from PySide6.QtWidgets import QPushButton
from test_no_hidden_temp_next_to_output import _make_form_pdf
from test_overwrite_characterization import (  # noqa: F401
    SPECS,
    _add_note,
    _drop_on,
    _label,
    _load,
    _make_pdf,
    _nav_item,
    _open_tool_on,
    _run,
    _same,
    _user_pick,
    _window,
    env,
)
from test_pdf_io_remove_pipeline_result import _link_dir
from test_portal_phantom import _dialogs, portal  # noqa: F401
from test_replace_own_input import _answer_close_prompt
from test_single_save import (  # noqa: F401
    _close,
    _extract_result,
    _files,
    _forms_editor,
    _icon,
    _notes,
    _page_dirs_in_the_tests_folder,
    _shortcut,
)

from app.constants import DESKTOP
from app.editor.tab import _MODE_FORMS, TabEditar
from app.i18n import t
from app.pdf_io import in_pipeline_folder, make_pipeline_folder
from app.tools.extract import TabExtrair
from app.tools.rotate import TabRotar

EDITOR = SPECS["editor"]


# -- helpers -----------------------------------------------------------------


def _button(win) -> None:
    """The editor's own "Apply and save"."""
    editor = win.stack.widget(win._edit_tool_idx())
    (apply_btn,) = [b for b in editor._action_bar.findChildren(QPushButton)
                    if b.text() == t("btn.apply_save")]
    apply_btn.click()


_GESTURES = pytest.mark.parametrize(
    "gesture", [_button, _icon, _shortcut], ids=["button", "icon", "ctrl_s"])


def _edited(path: str) -> str:
    return os.path.splitext(path)[0] + "_edited.pdf"


def _reopen_editor(win, qtbot):
    """The editor, opened (again) on the current tab's document."""
    editor, item = _nav_item(win, TabEditar)
    if win._current_tool == win._edit_tool_idx():
        win._on_nav_clicked(item)
    win._on_nav_clicked(item)
    qtbot.wait(300)  # the form fields are read 200 ms after the PDF
    assert win.stack.currentWidget() is editor
    return editor


def _pipeline_result(win, qtbot, source: str, name_from: str) -> str:
    """A result as a tool makes it, its content ``source``'s, shown in the
    current tab through the window's own handler."""
    extract, _item = _nav_item(win, TabExtrair)
    temp = extract._make_pipeline_temp(name_from, extract.drop_out)
    shutil.copyfile(source, temp)
    win._on_pipeline_done(temp)
    qtbot.wait(50)
    assert _same(win._viewer.current_path(), temp)
    return temp


def _temp_files(env) -> set:
    return _files(env.tmp / "temp ç")


# -- a tool's result open in the editor --------------------------------------


@_GESTURES
def test_a_result_is_saved_next_to_the_users_file(
        env, monkeypatch, qtbot, gesture):
    """With another tab in front, so that the window's Save is the
    editor's and not the unsaved result's."""
    win = _window(monkeypatch, env.tmp)
    try:
        _extract, temp, _bytes = _extract_result(win, qtbot, env)
        editor = _reopen_editor(win, qtbot)
        assert _same(editor._doc_path, temp) and in_pipeline_folder(temp)
        win._load_and_track(env.b)
        qtbot.wait(50)
        _add_note(editor, env)
        pick = str(env.tmp / "escolhido ç.pdf")
        asked = _dialogs(monkeypatch, pick)
        before = _temp_files(env)

        gesture(win)
        qtbot.wait(50)

        assert len(asked) == 1
        assert _same(asked[0], _edited(env.a))
        assert _notes(pick) == ["nota"]
        assert _temp_files(env) == before
        assert env.infos == [(t("msg.done"), t("msg.pdf_saved", path=pick))]
        assert env.warnings == []
    finally:
        _close(win, qtbot, env)


def test_rotates_result_is_saved_next_to_the_users_file(
        env, monkeypatch, qtbot):
    """Rotate's result reaches the window through a handler of its own
    (``_on_rotation_done``)."""
    win = _window(monkeypatch, env.tmp)
    try:
        rotate = _open_tool_on(win, qtbot, TabRotar, env.a)
        rotate._run()
        qtbot.wait(50)
        temp = win._viewer.current_path()
        editor = _reopen_editor(win, qtbot)
        assert _same(editor._doc_path, temp) and in_pipeline_folder(temp)
        _add_note(editor, env)
        asked = _dialogs(monkeypatch)

        _button(win)

        assert len(asked) == 1
        assert _same(asked[0], _edited(env.a))
    finally:
        _close(win, qtbot, env)


def test_a_result_is_known_with_the_temp_folder_named_through_a_link(
        env, monkeypatch):
    """The temp folder's name need not be its real path: /tmp is a link on
    macOS, and TEMP may hold a short 8.3 name on Windows."""
    link = env.tmp / "ligação ç"
    _link_dir(Path(tempfile.gettempdir()), link)
    monkeypatch.setattr(tempfile, "tempdir", str(link))
    result = _make_pdf(Path(make_pipeline_folder()) / "alfa ç.pdf", "ALFA", 1)
    tab = env.make(EDITOR)
    tab.note_result_original(result, env.a)
    _load(tab, EDITOR, result)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert len(asked) == 1
    assert _same(asked[0], _edited(env.a))


def test_a_result_of_a_result_is_saved_next_to_the_users_file(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        qtbot.wait(50)
        first = _pipeline_result(win, qtbot, env.a, env.a)
        second = _pipeline_result(win, qtbot, env.a, first)
        editor = _reopen_editor(win, qtbot)
        assert _same(editor._doc_path, second)
        _add_note(editor, env)
        asked = _dialogs(monkeypatch)

        _button(win)

        assert len(asked) == 1
        assert _same(asked[0], _edited(env.a))
    finally:
        _close(win, qtbot, env)


def test_cancelling_leaves_the_edit_and_writes_nothing(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        _extract_result(win, qtbot, env)
        editor = _reopen_editor(win, qtbot)
        _add_note(editor, env)
        asked = _dialogs(monkeypatch)
        before = _files(env.tmp)

        _button(win)
        _button(win)

        assert len(asked) == 2
        assert _files(env.tmp) == before
        assert len(editor._user_pending) == 1
        assert env.infos == [] and env.warnings == []
    finally:
        _close(win, qtbot, env)


def test_a_form_filled_in_on_a_result_is_saved_next_to_the_users_file(
        env, monkeypatch, qtbot):
    """Forms mode writes through a path of its own (``_apply_forms``)."""
    win = _window(monkeypatch, env.tmp)
    try:
        form = _make_form_pdf(env.tmp / "formulário ç.pdf")
        win._load_and_track(form)
        qtbot.wait(50)
        _pipeline_result(win, qtbot, form, form)
        editor = _reopen_editor(win, qtbot)
        editor._on_mode_btn(editor._mode_btns[_MODE_FORMS])
        editor._form_table.item(0, 1).setText("depois")
        pick = str(env.tmp / "preenchido ç.pdf")
        asked = _dialogs(monkeypatch, pick)
        before = _temp_files(env)

        _button(win)
        qtbot.wait(50)

        assert len(asked) == 1
        assert _same(asked[0], _edited(form))
        assert PdfReader(pick).get_fields()["nome"]["/V"] == "depois"
        assert _temp_files(env) == before
    finally:
        _close(win, qtbot, env)


def test_a_result_whose_tab_was_discarded_still_knows_the_users_file(
        env, monkeypatch, qtbot):
    """The tab's state goes with the tab, and the editor stays on the
    result. The other tab's result keeps the page's folder on every
    platform."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.b)
        qtbot.wait(50)
        _pipeline_result(win, qtbot, env.b, env.b)
        win._load_and_track(env.a)
        qtbot.wait(50)
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        editor = _reopen_editor(win, qtbot)
        _add_note(editor, env)
        prompts = _answer_close_prompt(monkeypatch, "Discard")
        win._close_tab(win._tab_bar.currentIndex())
        qtbot.wait(50)
        assert len(prompts) == 1
        assert _same(editor._doc_path, temp) and os.path.isfile(temp)
        asked = _dialogs(monkeypatch)

        _button(win)

        assert len(asked) == 1
        assert _same(asked[0], _edited(env.a))
    finally:
        _close(win, qtbot, env)


def test_a_result_with_no_original_is_offered_the_desktop(
        env, monkeypatch, qtbot):
    """A tool run after its tab was closed: ``original_path`` is ""."""
    win = _window(monkeypatch, env.tmp)
    try:
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        (state,) = win._pipeline_state.values()
        assert state["original_path"] == ""
        editor = _reopen_editor(win, qtbot)
        _add_note(editor, env)
        asked = _dialogs(monkeypatch)

        _button(win)

        assert asked == [os.path.join(DESKTOP, os.path.basename(_edited(temp)))]
    finally:
        _close(win, qtbot, env)


@pytest.mark.parametrize("known", [False, True], ids=["untold", "in_temp_too"])
def test_no_suggestion_ever_points_into_the_temp_folder(
        env, monkeypatch, known):
    """A result opened with nothing said about its original, or with an
    original that is itself in a pipeline folder."""
    result = _make_pdf(Path(make_pipeline_folder()) / "alfa ç.pdf", "ALFA", 1)
    tab = env.make(EDITOR)
    if known:
        tab.note_result_original(
            result, os.path.join(make_pipeline_folder(), "outro ç.pdf"))
    _load(tab, EDITOR, result)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert asked == [os.path.join(DESKTOP, "alfa ç_edited.pdf")]


def test_a_result_may_be_saved_over_the_users_shared_file(
        env, portal, monkeypatch):  # noqa: F811
    """The answer names the original, shared through the portal, with a
    leftover beside it: a file of the user's, as in the window's Save."""
    original = portal.share(env.a, "partilhado ç.pdf")
    Path(_edited(original)).write_bytes(b"")
    result = _make_pdf(Path(make_pipeline_folder()) / "alfa ç.pdf", "ALFA", 1)
    tab = env.make(EDITOR)
    tab.note_result_original(result, original)
    _load(tab, EDITOR, result)
    asked = _dialogs(monkeypatch, original)

    _run(tab, EDITOR, env)

    assert len(asked) == 1
    assert env.warnings == []
    assert _notes(original) == ["nota"]


# -- another document in the editor ------------------------------------------


def test_a_second_document_does_not_replace_the_firsts_saved_file(
        env, monkeypatch, qtbot):
    """As measured: a form filled in and saved, then another tab's PDF
    edited, and the button."""
    win = _window(monkeypatch, env.tmp)
    try:
        editor, form = _forms_editor(win, qtbot, env)
        editor._form_table.item(0, 1).setText("valor novo")
        saved = _edited(form)
        _dialogs(monkeypatch, saved)
        win._save_btn.click()
        qtbot.wait(50)
        kept = Path(saved).read_bytes()

        win._load_and_track(env.b)
        qtbot.wait(50)
        _reopen_editor(win, qtbot)
        assert _same(editor._doc_path, env.b)
        editor._on_mode_btn(editor._mode_btns[1])
        _add_note(editor, env)
        pick = str(env.tmp / "bravo guardado ç.pdf")
        asked = _dialogs(monkeypatch, pick)

        _button(win)
        qtbot.wait(50)

        assert len(asked) == 1
        assert _same(asked[0], _edited(env.b))
        assert Path(saved).read_bytes() == kept
        assert _label(pick) == "B" and _notes(pick) == ["nota"]
    finally:
        _close(win, qtbot, env)


def test_a_file_saved_by_the_button_is_not_replaced_by_the_next_document(
        env, monkeypatch):
    """A's edits applied (the editor goes on from the saved file), then B
    with nothing picked for it."""
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    _run(tab, EDITOR, env)
    saved = _edited(env.a)
    kept = Path(saved).read_bytes()
    assert _same(tab._doc_path, saved)
    _load(tab, EDITOR, env.b)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert len(asked) == 1
    assert _same(asked[0], _edited(env.b))
    assert Path(saved).read_bytes() == kept
    assert len(tab._user_pending) == 1


@pytest.mark.parametrize("how", ["pick", "drop"])
def test_an_output_picked_for_one_document_is_asked_about_for_the_next(
        env, monkeypatch, how):
    """Back on the document it was picked for, it is good again."""
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    if how == "pick":
        mine = _user_pick(tab, EDITOR, env, monkeypatch)
    else:
        mine = _make_pdf(env.tmp / "largado ç.pdf", "ORIGINAL", 2)
        _drop_on(tab._drop_out, mine)
    before = _files(env.tmp)
    _load(tab, EDITOR, env.b)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert len(asked) == 1
    assert _same(asked[0], _edited(env.b))
    assert _files(env.tmp) == before

    _load(tab, EDITOR, env.a)
    _run(tab, EDITOR, env)

    assert len(asked) == 1
    assert _label(mine) == "A"


def test_back_on_the_first_document_after_the_second_was_answered(
        env, monkeypatch):
    """The answer given for B is B's file: A's edits must not go there."""
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    _load(tab, EDITOR, env.b)
    pick = str(env.tmp / "escolhido ç.pdf")
    _dialogs(monkeypatch, pick)
    _run(tab, EDITOR, env)
    kept = Path(pick).read_bytes()
    _load(tab, EDITOR, env.a)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert len(asked) == 1
    assert _same(asked[0], _edited(env.a))
    assert Path(pick).read_bytes() == kept


@pytest.mark.parametrize("over", [True, False], ids=["over_it", "elsewhere"])
def test_a_result_the_window_saved_over_the_output_is_not_replaced(
        env, monkeypatch, qtbot, over):
    """As measured: the window saves B's result over the output filled in
    for A (its dialog asked), B's tab is closed (open, on Windows it keeps
    the file from being replaced), and the editor, opened again on A, does
    not take the file back. Saved elsewhere, the output is still A's."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        qtbot.wait(50)
        editor = _reopen_editor(win, qtbot)
        out = _edited(env.a)
        assert _same(editor._drop_out.path(), out)
        win._load_and_track(env.b)
        qtbot.wait(50)
        _pipeline_result(win, qtbot, env.b, env.b)
        saved = out if over else str(env.tmp / "bravo guardado ç.pdf")
        _dialogs(monkeypatch, saved)
        _icon(win)
        qtbot.wait(50)
        kept = Path(saved).read_bytes()
        assert _label(saved) == "B"
        win._close_tab(win._tab_bar.currentIndex())
        _reopen_editor(win, qtbot)
        assert _same(editor._doc_path, env.a)
        _add_note(editor, env)
        asked = _dialogs(monkeypatch)

        _button(win)

        assert len(asked) == int(over)
        assert all(_same(p, out) for p in asked)
        assert Path(saved).read_bytes() == kept
        assert _label(out) == ("B" if over else "A")
    finally:
        _close(win, qtbot, env)


def test_no_edits_on_the_next_document_says_so_and_asks_nothing(
        env, monkeypatch):
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    _load(tab, EDITOR, env.b)
    asked = _dialogs(monkeypatch)

    tab._run()

    assert asked == []
    assert env.warnings == [(t("msg.warning"), t("msg.no_pending"))]


# -- what still asks nothing -------------------------------------------------


def test_the_answer_holds_for_the_document_it_was_given_for(env, monkeypatch):
    """Asked once: the next edits to the same document go to the same
    file, and the editor's reload of the file it wrote changes nothing."""
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    _load(tab, EDITOR, env.b)
    pick = str(env.tmp / "escolhido ç.pdf")
    asked = _dialogs(monkeypatch, pick)

    _run(tab, EDITOR, env)
    _run(tab, EDITOR, env)

    assert len(asked) == 1
    assert _same(tab._doc_path, pick)
    assert _notes(pick) == ["nota", "nota"]


def test_back_on_the_document_the_output_was_saved_from(env, monkeypatch):
    """The editor goes on from the file it wrote; reopened on the same
    tab it is on the document again, whose output that still is."""
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    _run(tab, EDITOR, env)
    assert _same(tab._doc_path, _edited(env.a))
    _load(tab, EDITOR, env.a)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert asked == []
    assert _notes(_edited(env.a)) == ["nota"]


def test_the_same_document_named_another_way(env, monkeypatch):
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    folder, name = os.path.split(env.a)
    _load(tab, EDITOR, os.path.join(folder, ".", name))
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert asked == []
    assert _notes(_edited(env.a)) == ["nota"]


def test_the_copy_of_a_result_the_editor_follows(env, monkeypatch, qtbot):
    """The window saves the result the editor has open: the next edits go
    next to the saved copy."""
    win = _window(monkeypatch, env.tmp)
    try:
        _extract_result(win, qtbot, env)
        editor = _reopen_editor(win, qtbot)
        saved = str(env.tmp / "guardado ç.pdf")
        _dialogs(monkeypatch, saved)
        _icon(win)
        qtbot.wait(50)
        assert _same(editor._doc_path, saved)
        _add_note(editor, env)
        asked = _dialogs(monkeypatch)

        _button(win)

        assert asked == []
        assert _notes(_edited(saved)) == ["nota"]
    finally:
        _close(win, qtbot, env)


def test_an_output_picked_with_the_document_closed_is_the_next_ones(
        env, monkeypatch):
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    tab._drop_in._clr.click()
    assert tab._doc_path is None
    pick = _user_pick(tab, EDITOR, env, monkeypatch)
    _load(tab, EDITOR, env.b)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert asked == []
    assert _label(pick) == "B"


def test_an_output_picked_before_any_document_is_the_first_ones(
        env, monkeypatch):
    for reload_other in (False, True):
        tab = env.make(EDITOR)
        pick = _user_pick(tab, EDITOR, env, monkeypatch)
        _load(tab, EDITOR, env.a)
        if reload_other:
            _load(tab, EDITOR, env.b)
        asked = _dialogs(monkeypatch)

        _run(tab, EDITOR, env)

        assert len(asked) == int(reload_other)
        assert _label(pick) == "A"


def test_a_picked_output_follows_the_saved_copy(env, monkeypatch):
    """The window saved the result the editor has open: the output picked
    for the result is the saved copy's."""
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    pick = _user_pick(tab, EDITOR, env, monkeypatch)
    copy = str(env.tmp / "cópia ç.pdf")
    shutil.copyfile(env.a, copy)
    tab.follow_saved_copy(env.a, copy)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert asked == []
    assert _label(pick) == "A"


def test_another_documents_output_stays_so_after_following_a_copy(
        env, monkeypatch):
    tab = env.make(EDITOR)
    _load(tab, EDITOR, env.a)
    _user_pick(tab, EDITOR, env, monkeypatch)
    _load(tab, EDITOR, env.b)
    copy = str(env.tmp / "cópia ç.pdf")
    shutil.copyfile(env.b, copy)
    tab.follow_saved_copy(env.b, copy)
    asked = _dialogs(monkeypatch)

    _run(tab, EDITOR, env)

    assert len(asked) == 1
    assert _same(asked[0], _edited(copy))


# -- the predicate -----------------------------------------------------------


def test_in_pipeline_folder():
    root = tempfile.gettempdir()
    folder = make_pipeline_folder()
    assert in_pipeline_folder(os.path.join(folder, "x y ç.pdf"))
    assert in_pipeline_folder(os.path.join(folder, "sub", "não existe.pdf"))
    # A folder no page holds any more, and one that is gone.
    os.rmdir(folder)
    assert in_pipeline_folder(os.path.join(folder, "x.pdf"))
    assert in_pipeline_folder(os.path.join(root, "outra", "..",
                                           os.path.basename(folder), "x.pdf"))
    for outside in (
            "", root, folder,
            os.path.join(root, "x.pdf"),
            os.path.join(root, "pdfapps_solto.pdf"),
            os.path.join(root, "outra", "pdfapps_x", "x.pdf"),
            os.path.join(root + "_ao_lado", "pdfapps_x", "x.pdf"),
            os.path.join(os.path.dirname(root), "pdfapps_x", "x.pdf"),
            os.path.join(folder, "..", "x.pdf")):
        assert not in_pipeline_folder(outside), outside


def test_a_page_makes_its_results_in_a_folder_the_predicate_knows(env):
    page = env.make(SPECS["extract"])
    assert in_pipeline_folder(page._make_pipeline_temp(env.a, page.drop_out))
