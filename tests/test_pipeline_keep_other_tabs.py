"""Saving or discarding one tab's pipeline result keeps the other tabs'.

C1: a tool page keeps one temp dir for the results it makes in every tab,
and ``MainWindow._cleanup_pipeline`` deleted those dirs whenever one tab's
result was saved or discarded (Ctrl+S, the toast's button, Save or Discard
when closing a tab). The results the other tabs had not saved yet went
with them, and those tabs stayed marked unsaved on a deleted file. The
cleanup now waits for the last result: the last save or discard, closing
the window, the self-update's restart. On Windows it cannot delete a file
a viewer still has open, and closing a tab or the window cleans up before
the viewers close their documents, so there the dirs of the results
discarded last stay behind (an older defect, not changed here).

E: a result's name comes from its input's, and every result of a page sat
straight in the page's dir, so in one tool two tabs whose inputs share a
name got one path, and the second run wrote over the first tab's result
(on Windows the run failed instead, the first tab's viewer holding the
file open). Each result now gets a folder of its own in that dir
(``_make_pipeline_temp``), under the same name. Making that folder can
fail (no space left, a dir with no write permission), and so can making
the page's dir, in a temp folder that is gone or refuses it, both before
the tool's own ``try``: ``_resolve_output_file`` shows the error and the
run stops.

The results are put in place as ``_pending`` does: a file at the path the
page's ``_make_pipeline_temp`` gives, and the state written by hand, with
no viewer holding the file, so the delete takes it on Windows too.
"""

import errno
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QPushButton
from test_overwrite_characterization import (  # noqa: F401
    _PIPELINE,
    SPECS,
    _close_window,
    _label,
    _make_pdf,
    _nav_item,
    _open_tool_on,
    _params,
    _run,
    _same,
    _window,
    env,
)
from test_portal_phantom import _dialogs
from test_replace_own_input import (
    _answer_close_prompt,
    _assert_kept,
    _close,
    _has_result,
    _pending,
)

from app.base import BasePage
from app.i18n import t
from app.tools.extract import TabExtrair
from app.tools.rotate import TabRotar


@pytest.fixture(autouse=True)
def _page_dirs_in_the_tests_folder(monkeypatch, tmp_path):
    """A page makes its dir with ``mkdtemp`` and no ``dir``, so in
    ``tempfile.gettempdir()``: here, the test's own folder. On Windows the
    viewers hold the result of a real run open past ``_close_window``, and
    its dir stayed in the user's TEMP after every run."""
    folder = tmp_path / "temp ç"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def _page(win, cls):
    return next(w for w in (win.stack.widget(i) for i in range(win.stack.count()))
                if isinstance(w, cls))


def _pipeline_dirs(win) -> list:
    """The temp dir of every tool page that still has one."""
    return [w._pipeline_tmp_dir for w in (win.stack.widget(i)
                                          for i in range(win.stack.count()))
            if isinstance(w, BasePage) and w._pipeline_tmp_dir]


def _under(temp: str, page_dir: str) -> bool:
    """``temp`` is inside ``page_dir``, at any depth: C1's tests hold with
    the results straight in the dir, as before E, or in folders of their
    own."""
    return _same(os.path.commonpath([temp, page_dir]), page_dir)


def _result_bytes(env, name: str, word: str, pages: int) -> bytes:
    folder = env.tmp / "resultados ç"
    folder.mkdir(exist_ok=True)
    return Path(_make_pdf(folder / name, word, pages)).read_bytes()


def _switch_to(win, viewer) -> None:
    win._tab_bar.setCurrentIndex(win._viewers.index(viewer))
    assert win._viewer is viewer


def _assert_dirs_gone(r) -> None:
    assert not os.path.exists(r.page_dir), "the last result went, its dir stayed"
    assert _pipeline_dirs(r.win) == []


@pytest.fixture
def two_results(env, monkeypatch, qtbot):
    """Alfa's tab and Bravo's, the current one, each with a result of its
    own in the Rotate page's one temp dir."""
    win = _window(monkeypatch, env.tmp)
    win._load_and_track(env.a)
    first = win._viewer
    first_bytes = _result_bytes(env, "alfa rodado ç.pdf", "ALFA RESULT", 2)
    first_temp = _pending(win, first, env.a, first_bytes)
    win._load_and_track(env.b)
    second = win._viewer
    second_bytes = _result_bytes(env, "bravo rodado ã.pdf", "BRAVO RESULT", 4)
    second_temp = _pending(win, second, env.b, second_bytes)
    page_dir = _page(win, TabRotar)._pipeline_tmp_dir
    assert second is not first and win._tab_bar.count() == 2
    assert first_bytes != second_bytes
    # The premise of C1: one dir holds the results of both tabs.
    assert _under(first_temp, page_dir) and _under(second_temp, page_dir)
    assert _pipeline_dirs(win) == [page_dir]
    yield SimpleNamespace(win=win, first=first, first_temp=first_temp,
                          first_bytes=first_bytes, second=second,
                          second_temp=second_temp, second_bytes=second_bytes,
                          page_dir=page_dir)
    _close_window(win, qtbot, env.tmp)


# -- K1 to K4: one tab saved or discarded, the other tab's result stays ------


def test_ctrl_s_in_one_tab_keeps_the_other_tabs_result(env, monkeypatch, two_results):
    """K1: Ctrl+S saves the current tab, and the other tab's result is
    still there to save."""
    r = two_results
    saved_second = str(env.tmp / "guardado bravo ã.pdf")
    _dialogs(monkeypatch, saved_second)

    r.win._save_current_tool()

    assert Path(saved_second).read_bytes() == r.second_bytes
    assert not _has_result(r.win, r.second)
    _assert_kept(r.win, r.first, r.first_temp)
    # The result kept is the one that tab made, and it saves from there.
    _switch_to(r.win, r.first)
    saved_first = str(env.tmp / "guardado alfa ç.pdf")
    _dialogs(monkeypatch, saved_first)

    r.win._save_current_tool()

    assert Path(saved_first).read_bytes() == r.first_bytes
    assert not _has_result(r.win, r.first)
    _assert_dirs_gone(r)


def test_the_toasts_save_button_keeps_the_other_tabs_result(env, monkeypatch, two_results):
    """K2: the button reaches ``_try_save_pipeline`` signal to signal, for
    the current tab."""
    r = two_results
    page = _page(r.win, TabRotar)

    def click_save(temp):
        page._show_toast("ok", temp, with_save=True)
        page._toast_widget.findChild(QPushButton, "toast_save").click()

    saved_second = str(env.tmp / "pelo botão bravo ã.pdf")
    _dialogs(monkeypatch, saved_second)

    click_save(r.second_temp)

    assert Path(saved_second).read_bytes() == r.second_bytes
    assert not _has_result(r.win, r.second)
    _assert_kept(r.win, r.first, r.first_temp)
    _switch_to(r.win, r.first)
    saved_first = str(env.tmp / "pelo botão alfa ç.pdf")
    _dialogs(monkeypatch, saved_first)

    click_save(r.first_temp)

    assert Path(saved_first).read_bytes() == r.first_bytes
    assert not _has_result(r.win, r.first)
    _assert_dirs_gone(r)


def test_save_when_closing_a_tab_keeps_the_other_tabs_result(env, monkeypatch, two_results):
    """K3: Save in a tab's close prompt saves that tab and leaves it open."""
    r = two_results
    asked = _answer_close_prompt(monkeypatch, "Save")
    saved_second = str(env.tmp / "ao fechar bravo ã.pdf")
    _dialogs(monkeypatch, saved_second)

    r.win._close_tab(r.win._viewers.index(r.second))

    assert Path(saved_second).read_bytes() == r.second_bytes
    assert not _has_result(r.win, r.second)
    _assert_kept(r.win, r.first, r.first_temp)
    saved_first = str(env.tmp / "ao fechar alfa ç.pdf")
    _dialogs(monkeypatch, saved_first)

    r.win._close_tab(r.win._viewers.index(r.first))

    assert asked == [t("pipeline.unsaved_prompt")] * 2
    assert Path(saved_first).read_bytes() == r.first_bytes
    assert not _has_result(r.win, r.first)
    assert r.win._tab_bar.count() == 2
    _assert_dirs_gone(r)


def test_discard_when_closing_a_tab_keeps_the_other_tabs_result(env, monkeypatch, two_results):
    """K4: Discard closes the first tab; the second keeps its result."""
    r = two_results
    asked = _answer_close_prompt(monkeypatch, "Discard")

    r.win._close_tab(r.win._viewers.index(r.first))

    assert asked == [t("pipeline.unsaved_prompt")]
    assert r.first not in r.win._viewers and r.win._tab_bar.count() == 1
    _assert_kept(r.win, r.second, r.second_temp)
    assert r.win._viewer is r.second
    saved = str(env.tmp / "depois de descartar ã.pdf")
    _dialogs(monkeypatch, saved)

    r.win._save_current_tool()

    assert Path(saved).read_bytes() == r.second_bytes
    _assert_dirs_gone(r)


# -- K5: the control, with no other result ----------------------------------


@pytest.mark.parametrize("other_tab", [False, True],
                         ids=["one_tab", "beside_a_tab_with_no_result"])
def test_saving_the_only_result_deletes_the_pipeline_dirs(
        env, monkeypatch, qtbot, other_tab):
    """K5: as before, the dirs go with the last result. A tab with no
    result does not keep them."""
    win = _window(monkeypatch, env.tmp)
    try:
        if other_tab:
            win._load_and_track(env.b)
        win._load_and_track(env.a)
        assert win._tab_bar.count() == (2 if other_tab else 1)
        content = _result_bytes(env, "só um ç.pdf", "ONLY RESULT", 2)
        temp = _pending(win, win._viewer, env.a, content)
        page_dir = _page(win, TabRotar)._pipeline_tmp_dir
        assert _under(temp, page_dir)
        saved = str(env.tmp / "o único ç.pdf")
        _dialogs(monkeypatch, saved)

        win._save_current_tool()

        assert Path(saved).read_bytes() == content
        assert not _has_result(win, win._viewer)
        assert not os.path.exists(page_dir)
        assert _pipeline_dirs(win) == []
    finally:
        _close_window(win, qtbot, env.tmp)


# -- K6, K7: closing the window and the self-update take every result -------


def test_closing_the_window_with_discard_deletes_the_pipeline_dirs(
        monkeypatch, two_results):
    """K6: the window's teardown drops every tab's result, and with the
    last one the dirs go. It does not tell the guard in
    ``_cleanup_pipeline`` apart (every result goes here); it pins the
    teardown in ``closeEvent``, which the other tests here leave to
    ``_close_window``. It is the one test that fails when ``closeEvent``
    stops cleaning up (measured on the whole suite on Windows)."""
    r = two_results
    asked = _answer_close_prompt(monkeypatch, "Discard")

    assert _close(r.win) is True

    assert asked and set(asked) == {t("pipeline.unsaved_prompt")}
    assert r.win._pipeline_state == {}
    _assert_dirs_gone(r)


def test_the_update_restart_after_discard_deletes_the_pipeline_dirs(
        monkeypatch, two_results):
    """K7: ``_prepare_update_restart``, after the update's prompts. Those
    refuse while another tab has a result on disk, so the first tab's file
    is deleted from outside first, as a temp cleaner would: that result is
    asked about as gone, the current tab's as unsaved, and both are
    discarded.

    Like K6 it does not tell the guard apart. On Windows, where the
    POSIX-only update tests are skipped, it is the one test that fails
    when ``_prepare_update_restart`` stops cleaning up, or when a file
    that is gone gets the stamp None instead of ``_RESULT_GONE``
    (measured on the whole suite)."""
    r = two_results
    os.remove(r.first_temp)
    asked = _answer_close_prompt(monkeypatch, "Discard")

    assert r.win._confirm_update_restart() is True
    assert asked == [t("update.unsaved_gone_prompt"), t("update.unsaved_prompt")]
    assert os.path.isfile(r.second_temp)

    r.win._prepare_update_restart()

    assert r.win._pipeline_state == {}
    _assert_dirs_gone(r)


# -- K8: results of two tool pages -------------------------------------------


def test_ctrl_s_keeps_a_result_another_tool_made_in_another_tab(
        env, monkeypatch, qtbot):
    """K8: the first tab's result is Rotate's, the current tab's Extract's,
    each in its page's dir. A cleanup that only spared the dir of the
    result being saved, or the results sharing it, would still delete the
    first tab's."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        first = win._viewer
        first_bytes = _result_bytes(env, "alfa rodado ç.pdf", "ALFA RESULT", 2)
        first_temp = _pending(win, first, env.a, first_bytes, tool=TabRotar)
        win._load_and_track(env.b)
        second = win._viewer
        second_bytes = _result_bytes(env, "bravo extraído ã.pdf", "BRAVO RESULT", 4)
        second_temp = _pending(win, second, env.b, second_bytes, tool=TabExtrair)
        rotate_dir = _page(win, TabRotar)._pipeline_tmp_dir
        extract_dir = _page(win, TabExtrair)._pipeline_tmp_dir
        assert _under(first_temp, rotate_dir)
        assert _under(second_temp, extract_dir)
        assert sorted(_pipeline_dirs(win)) == sorted([rotate_dir, extract_dir])
        saved_second = str(env.tmp / "extraído guardado ã.pdf")
        _dialogs(monkeypatch, saved_second)

        win._save_current_tool()

        assert Path(saved_second).read_bytes() == second_bytes
        assert not _has_result(win, second)
        _assert_kept(win, first, first_temp)
        _switch_to(win, first)
        saved_first = str(env.tmp / "rodado guardado ç.pdf")
        _dialogs(monkeypatch, saved_first)

        win._save_current_tool()

        assert Path(saved_first).read_bytes() == first_bytes
        assert not _has_result(win, first)
        assert not os.path.exists(rotate_dir) and not os.path.exists(extract_dir)
        assert _pipeline_dirs(win) == []
    finally:
        _close_window(win, qtbot, env.tmp)


# -- E1, E2: results with one name in one tool -------------------------------


def _inputs_with_one_name(env) -> tuple:
    """Two PDFs with one name, in two folders."""
    name = "mesmo nome ç.pdf"
    paths = []
    for folder, word, pages in (("um ç", "UM", 1), ("dois ã", "DOIS", 2)):
        (env.tmp / folder).mkdir()
        paths.append(_make_pdf(env.tmp / folder / name, word, pages))
    return tuple(paths)


@pytest.mark.parametrize("current_first", [True, False],
                         ids=["current_tab_first", "other_tab_first"])
def test_results_for_inputs_with_one_name_keep_their_own_bytes(
        env, monkeypatch, qtbot, current_first):
    """E1: two tabs whose inputs share a name, one tool. Each tab saves its
    own result, whichever is saved first, and the Save dialog suggests a
    name next to that tab's own input."""
    one, two = _inputs_with_one_name(env)
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(one)
        first = win._viewer
        first_bytes = _result_bytes(env, "um rodado ç.pdf", "ONE RESULT", 2)
        first_temp = _pending(win, first, one, first_bytes)
        win._load_and_track(two)
        second = win._viewer
        second_bytes = _result_bytes(env, "dois rodado ã.pdf", "TWO RESULT", 4)
        second_temp = _pending(win, second, two, second_bytes)
        assert os.path.basename(first_temp) == os.path.basename(second_temp)
        order = [(second, two, second_bytes), (first, one, first_bytes)]
        if not current_first:
            order.reverse()
        for i, (viewer, original, content) in enumerate(order):
            _switch_to(win, viewer)
            saved = str(env.tmp / f"guardado {i} ç.pdf")
            asked = _dialogs(monkeypatch, saved)

            win._save_current_tool()

            assert len(asked) == 1 and _same(asked[0], os.path.join(
                os.path.dirname(original), "mesmo nome ç_edited.pdf"))
            assert Path(saved).read_bytes() == content
            assert not _has_result(win, viewer)
        assert _pipeline_dirs(win) == []
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_run_on_a_result_saved_under_the_other_inputs_name_keeps_its_result(
        env, monkeypatch, qtbot):
    """E2: the first tab's result is saved, in another folder, under the
    name of the second tab's input, and the tool runs again on it: the new
    result has the name of the second tab's result, which is still
    waiting to be saved. The second tab still saves its own bytes."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        first = win._viewer
        _pending(win, first, env.a,
                 _result_bytes(env, "alfa rodado ç.pdf", "ALFA RESULT", 2))
        win._load_and_track(env.b)
        second = win._viewer
        second_bytes = _result_bytes(env, "bravo rodado ã.pdf", "BRAVO RESULT", 4)
        second_temp = _pending(win, second, env.b, second_bytes)
        _switch_to(win, first)
        elsewhere = env.tmp / "outra pasta ç"
        elsewhere.mkdir()
        saved_first = str(elsewhere / os.path.basename(env.b))
        _dialogs(monkeypatch, saved_first)
        win._save_current_tool()
        assert _same(first.current_path(), saved_first)
        assert not _has_result(win, first)
        # The run again, on the file the tab now shows, as
        # _on_pipeline_done records it.
        again_temp = _pending(win, first, first.current_path(),
                              _result_bytes(env, "alfa outra vez ç.pdf", "ALFA AGAIN", 3))
        assert os.path.basename(again_temp) == os.path.basename(second_temp)
        _assert_kept(win, second, second_temp)
        assert Path(second_temp).read_bytes() == second_bytes
        _switch_to(win, second)
        saved_second = str(env.tmp / "bravo guardado ã.pdf")
        _dialogs(monkeypatch, saved_second)

        win._save_current_tool()

        assert Path(saved_second).read_bytes() == second_bytes
    finally:
        _close_window(win, qtbot, env.tmp)


# -- the page's dir deleted from outside ------------------------------------


def test_a_run_after_the_pages_dir_was_deleted_gets_a_new_one(env, monkeypatch, qtbot):
    """The page's dir now lives until the last result goes, long enough
    for a temp cleaner to delete it under a tab's result. A run in another
    tab then writes into a new dir, made as the first one was: under a new
    name and, on POSIX, owner-only, where ``os.makedirs`` at the old path
    would give the umask's mode (0o755 in a shared /tmp). The cleanup after
    the last result deletes that one."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        first = win._viewer
        _pending(win, first, env.a,
                 _result_bytes(env, "alfa extraído ç.pdf", "ALFA RESULT", 2),
                 tool=TabExtrair)
        extract = _page(win, TabExtrair)
        old_dir = extract._pipeline_tmp_dir
        shutil.rmtree(old_dir)  # as a temp cleaner would
        assert _open_tool_on(win, qtbot, TabExtrair, env.b) is extract
        second = win._viewer
        assert second is not first

        _run(extract, SPECS["extract"], env)
        qtbot.wait(50)

        assert env.errors == []
        temp = second.current_path()
        assert _has_result(win, second) and _label(temp) == "B"
        new_dir = extract._pipeline_tmp_dir
        assert _under(temp, new_dir)
        assert not _same(new_dir, old_dir)
        if os.name == "posix":
            for made in (new_dir, os.path.dirname(temp)):
                assert stat.S_IMODE(os.stat(made).st_mode) == 0o700, made
        saved = str(env.tmp / "depois do limpador ã.pdf")
        _dialogs(monkeypatch, saved)
        win._save_current_tool()
        assert _label(saved) == "B"
        # The first tab is still marked, on a file that is gone; its
        # discard is the last result, and the new dir goes with it.
        assert os.path.isdir(new_dir)
        _answer_close_prompt(monkeypatch, "Discard")
        win._close_tab(win._viewers.index(first))
        assert not os.path.exists(new_dir)
        assert _pipeline_dirs(win) == []
    finally:
        _close_window(win, qtbot, env.tmp)


# -- the tabs are read from the window, not from the pipeline state ---------


def test_a_state_entry_whose_tab_is_gone_does_not_keep_the_dirs(env, monkeypatch, qtbot):
    """No path of the window leaves an entry for a tab that is gone today,
    and the cleanup must not depend on that: such an entry, with a result
    nobody can save any more, would keep the dirs for the whole session."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        content = _result_bytes(env, "ficou ç.pdf", "KEPT RESULT", 2)
        _pending(win, win._viewer, env.a, content)
        page_dir = _page(win, TabRotar)._pipeline_tmp_dir
        gone_tab = object()  # kept alive, so its id is not reused meanwhile
        orphan = os.path.join(page_dir, "órfão ç.pdf")
        Path(orphan).write_bytes(content)
        win._pipeline_state[id(gone_tab)] = {"original_path": env.b,
                                             "temp_path": orphan}
        assert all(id(v) != id(gone_tab) for v in win._viewers)
        saved = str(env.tmp / "guardado ç.pdf")
        _dialogs(monkeypatch, saved)

        win._save_current_tool()

        assert Path(saved).read_bytes() == content
        assert not os.path.exists(page_dir)
        assert _pipeline_dirs(win) == []
    finally:
        _close_window(win, qtbot, env.tmp)


# -- a result's folder that cannot be made -----------------------------------


def _open_in_pipeline(win, qtbot, env, spec):
    """``spec``'s tool, open on A's tab in compact mode, as ``env`` drives
    it."""
    page, item = _nav_item(win, spec.cls)
    env.prepare(page, spec)
    win._load_and_track(env.a)
    qtbot.wait(50)
    win._on_nav_clicked(item)
    qtbot.wait(50)
    assert page._pipeline_active
    return page


def _click_run(page, spec, env, qtbot) -> None:
    spec.before_run(page, env)
    page.action_btn.click()
    qtbot.wait(50)


def _first_result(win, page, spec, env, qtbot):
    """A run that works: its result in the viewer, still unsaved."""
    _click_run(page, spec, env, qtbot)
    viewer = win._viewer
    temp = viewer.current_path()
    assert _has_result(win, viewer) and _label(temp) == "A"
    return viewer, temp


def test_the_page_dir_is_made_in_the_tests_folder(
        env, monkeypatch, qtbot, _page_dirs_in_the_tests_folder):
    """The autouse fixture above, checked: a real first run makes the
    page's dir in the test's own folder, not in the user's TEMP."""
    spec = SPECS["extract"]
    win = _window(monkeypatch, env.tmp)
    try:
        page = _open_in_pipeline(win, qtbot, env, spec)
        _first_result(win, page, spec, env, qtbot)
        assert _same(os.path.dirname(page._pipeline_tmp_dir),
                     str(_page_dirs_in_the_tests_folder))
    finally:
        _close_window(win, qtbot, env.tmp)


# The stand-ins below go in a monkeypatch.context() around the click alone,
# and what the tests catch depends on it. nothing_reached_on_close, around
# the window's close in _close_window, puts its own sys.excepthook and
# app.window's show_error in place, but not app.utils' show_error nor
# _warn_with_details: a stand-in for either, left in place until
# monkeypatch's teardown, would take what the close shows through it into a
# list no assert reads by then. And a raise the click defers past
# _click_run's qtbot.wait can run after the test's body, when pytest-qt
# processes the events left before the fixtures' teardown, where _hook's
# stand-in, left in place, would take it.


def _hook(m) -> list:
    """``sys.excepthook``, stood in for within ``m``: what reaches it."""
    hooked = []
    m.setattr(sys, "excepthook", lambda *a: hooked.append(a))
    return hooked


def _show_error(m) -> list:
    """``show_error``, stood in for within ``m``: ``(parent, exc)`` of
    each call. ``_resolve_output_file`` imports it at call time."""
    shown = []
    m.setattr("app.utils.show_error",
              lambda parent, exc: shown.append((parent, exc)))
    return shown


@pytest.mark.parametrize("spec", _params(_PIPELINE))
def test_a_result_folder_that_cannot_be_made_is_shown_and_keeps_the_result(
        env, spec, monkeypatch, qtbot):
    """Every tool asks ``_resolve_output_file`` for its output before its
    own ``try``, so the OSError of a folder ``mkdtemp`` cannot make (no
    space left here) left ``_run`` for ``sys.excepthook``, which shows an
    untranslated "Unexpected error" box. It goes through ``show_error``
    now, once, and the run stops there: the viewer keeps the earlier
    result, the page keeps its dir (the later cleanup takes that result's
    folder with it), and the button is there to try again."""
    win = _window(monkeypatch, env.tmp)
    try:
        page = _open_in_pipeline(win, qtbot, env, spec)
        viewer, temp = _first_result(win, page, spec, env, qtbot)
        content = Path(temp).read_bytes()
        index = win._viewers.index(viewer)
        tab_text = win._tab_bar.tabText(index)
        page_dir = page._pipeline_tmp_dir
        folders = sorted(os.listdir(page_dir))
        refused = []
        real_mkdtemp = tempfile.mkdtemp

        def _no_space(*args, **kwargs):
            if kwargs.get("dir") is None:
                return real_mkdtemp(*args, **kwargs)
            refused.append(OSError(errno.ENOSPC, os.strerror(errno.ENOSPC)))
            raise refused[-1]

        with monkeypatch.context() as m:
            hooked, shown = _hook(m), _show_error(m)
            m.setattr(tempfile, "mkdtemp", _no_space)
            _click_run(page, spec, env, qtbot)

        assert hooked == []
        assert len(refused) == 1 and shown == [(page, refused[0])]
        assert page._pipeline_tmp_dir == page_dir
        assert win._viewer is viewer and _same(viewer.current_path(), temp)
        assert win._pipeline_state[id(viewer)]["temp_path"] == temp
        assert Path(temp).read_bytes() == content
        assert win._tab_bar.tabText(index) == tab_text
        assert sorted(os.listdir(page_dir)) == folders
        assert page.action_btn.isEnabled()
    finally:
        _close_window(win, qtbot, env.tmp)


@pytest.mark.skipif(os.name != "posix", reason="a POSIX folder mode")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="root writes in a folder with no write bit")
def test_a_page_dir_with_no_write_permission_says_so(env, monkeypatch, qtbot):
    """The same with no stand-in for ``mkdtemp``: the page's dir loses its
    write bit, and the user gets ``show_error``'s own answer for a folder
    that refuses a new file, in their language."""
    spec = SPECS["extract"]
    win = _window(monkeypatch, env.tmp)
    try:
        page = _open_in_pipeline(win, qtbot, env, spec)
        viewer, temp = _first_result(win, page, spec, env, qtbot)
        page_dir = page._pipeline_tmp_dir
        warned = []
        mode = stat.S_IMODE(os.stat(page_dir).st_mode)
        with monkeypatch.context() as m:
            hooked = _hook(m)
            m.setattr("app.utils._warn_with_details",
                      lambda parent, text, exc: warned.append((text, exc)))
            os.chmod(page_dir, 0o500)
            try:
                _click_run(page, spec, env, qtbot)
            finally:
                os.chmod(page_dir, mode)

        assert hooked == []
        assert [text for text, _ in warned] == [t("msg.folder_not_writable")]
        assert isinstance(warned[0][1], PermissionError)
        assert win._viewer is viewer and _same(viewer.current_path(), temp)
        assert _has_result(win, viewer)
    finally:
        _close_window(win, qtbot, env.tmp)


# -- the page's own dir that cannot be made ----------------------------------


@pytest.mark.parametrize("spec", _params(_PIPELINE))
def test_a_temp_folder_that_cannot_take_the_pages_dir_is_shown(
        env, spec, monkeypatch, qtbot, tmp_path):
    """The page's dir is the first folder a run makes, with ``mkdtemp`` in
    the system's temp folder, and it is made inside the same ``try``: with
    that folder gone (as here) or refusing it, the first run in compact
    mode goes through ``show_error`` too. It leaves no dir recorded for
    ``cleanup_pipeline`` to delete, and no result."""
    win = _window(monkeypatch, env.tmp)
    try:
        page = _open_in_pipeline(win, qtbot, env, spec)
        assert page._pipeline_tmp_dir is None
        viewer = win._viewer
        shown_before = viewer.current_path()
        gone = tmp_path / "temp apagado ç"
        assert not gone.exists()

        with monkeypatch.context() as m:
            hooked, shown = _hook(m), _show_error(m)
            m.setattr(tempfile, "tempdir", str(gone))
            _click_run(page, spec, env, qtbot)

        assert hooked == []
        assert len(shown) == 1 and shown[0][0] is page
        exc = shown[0][1]
        # The page's dir itself, in the temp folder that is gone.
        assert isinstance(exc, FileNotFoundError)
        assert _same(os.path.dirname(exc.filename), str(gone))
        assert page._pipeline_tmp_dir is None
        assert not gone.exists()
        assert win._viewer is viewer and _same(viewer.current_path(), shown_before)
        assert not _has_result(win, viewer)
        assert page.action_btn.isEnabled()
    finally:
        _close_window(win, qtbot, env.tmp)


def test_a_temp_folder_that_cannot_take_the_pages_dir_again_is_shown(
        env, monkeypatch, qtbot, tmp_path):
    """The same when the page's dir is made again: deleted from outside
    under the first tab's result, as a temp cleaner would, with the temp
    folder gone as well. The run in the second tab stops at
    ``show_error``, and the first tab's entry is left as it was (its file
    went with the dir)."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        first = win._viewer
        first_temp = _pending(win, first, env.a,
                              _result_bytes(env, "alfa extraído ç.pdf", "ALFA RESULT", 2),
                              tool=TabExtrair)
        extract = _page(win, TabExtrair)
        old_dir = extract._pipeline_tmp_dir
        shutil.rmtree(old_dir)
        assert _open_tool_on(win, qtbot, TabExtrair, env.b) is extract
        second = win._viewer
        assert second is not first
        gone = tmp_path / "temp apagado ç"

        with monkeypatch.context() as m:
            hooked, shown = _hook(m), _show_error(m)
            m.setattr(tempfile, "tempdir", str(gone))
            _click_run(extract, SPECS["extract"], env, qtbot)

        assert hooked == []
        assert len(shown) == 1 and shown[0][0] is extract
        assert isinstance(shown[0][1], FileNotFoundError)
        assert _same(os.path.dirname(shown[0][1].filename), str(gone))
        # No other dir recorded: none was made.
        assert extract._pipeline_tmp_dir in (None, old_dir)
        assert win._viewer is second and _same(second.current_path(), env.b)
        assert not _has_result(win, second)
        assert win._pipeline_state[id(first)]["temp_path"] == first_temp
    finally:
        _close_window(win, qtbot, env.tmp)


@pytest.mark.skipif(os.name != "posix", reason="a POSIX folder mode")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                    reason="root writes in a folder with no write bit")
def test_a_temp_folder_with_no_write_permission_says_so(
        env, monkeypatch, qtbot, tmp_path):
    """The temp folder there but with no write bit, and no stand-in for
    ``mkdtemp``: the page's dir is refused with the PermissionError of a
    folder that refuses a new file, and the user gets ``show_error``'s
    answer for it, in their language. Windows has no mode bit to take
    away: there a folder whose ACL refuses it gives a PermissionError as
    well, which Python 3.14's ``mkdtemp`` raises after trying its
    ``TMP_MAX`` names."""
    spec = SPECS["extract"]
    win = _window(monkeypatch, env.tmp)
    try:
        page = _open_in_pipeline(win, qtbot, env, spec)
        viewer = win._viewer
        locked = tmp_path / "temp sem escrita ç"
        locked.mkdir()
        warned = []

        with monkeypatch.context() as m:
            hooked = _hook(m)
            m.setattr("app.utils._warn_with_details",
                      lambda parent, text, exc: warned.append((parent, text, exc)))
            m.setattr(tempfile, "tempdir", str(locked))
            os.chmod(locked, 0o500)
            try:
                _click_run(page, spec, env, qtbot)
            finally:
                os.chmod(locked, 0o700)

        assert hooked == []
        assert [text for _, text, _ in warned] == [t("msg.folder_not_writable")]
        parent, _, exc = warned[0]
        assert parent is page and isinstance(exc, PermissionError)
        assert _same(os.path.dirname(exc.filename), str(locked))
        assert page._pipeline_tmp_dir is None
        assert os.listdir(locked) == []
        assert not _has_result(win, viewer)
    finally:
        _close_window(win, qtbot, env.tmp)


def test_an_error_that_is_not_the_folders_is_not_shown_as_one(env, monkeypatch, qtbot):
    """Only an OSError of the folders is shown there: anything else out of
    ``_make_pipeline_temp`` is a defect, and it goes on to
    ``sys.excepthook``, the unexpected-error box, instead of a message
    that would hide it."""
    spec = SPECS["extract"]
    win = _window(monkeypatch, env.tmp)
    try:
        page = _open_in_pipeline(win, qtbot, env, spec)
        viewer = win._viewer
        raised = []

        def _defect(*args, **kwargs):
            raised.append(RuntimeError("not the folder's"))
            raise raised[-1]

        with monkeypatch.context() as m:
            hooked, shown = _hook(m), _show_error(m)
            m.setattr(tempfile, "mkdtemp", _defect)
            _click_run(page, spec, env, qtbot)

        assert shown == []
        assert len(raised) == 1
        assert len(hooked) == 1 and hooked[0][1] is raised[0]
        assert page._pipeline_tmp_dir is None
        assert not _has_result(win, viewer)
    finally:
        _close_window(win, qtbot, env.tmp)
