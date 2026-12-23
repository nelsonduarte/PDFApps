"""The pipeline's temp copies do not stay on the disk for good.

A tool page keeps its unsaved results in a temp folder, deleted when the
last one is saved or discarded. The folder stayed behind, and nothing ever
looked at it again, when a file in it could not be deleted then:

* the window deleted it before the viewer closed the document (Windows
  refuses to delete an open file);
* the editor had the result open;
* a page render under way did;
* another program did.

Each user now lets go first, and what still would not go is kept in
``MainWindow._leftovers`` (app/pipeline_leftovers.py) and tried again. The
tests here also hold what must never be deleted: a result a tab has not
saved, the editor's document with edits not applied, the folder a task is
writing in (until the app ends), a file of the user's, a folder the app did
not make.

The delete that fails is Windows's own where it can be, and made to fail
elsewhere (``hold``).
"""

from __future__ import annotations

import logging
import os
import runpy
import shutil
import sys
import tempfile
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
from test_editor_output_owner import _button, _pipeline_result, _reopen_editor
from test_no_hidden_temp_next_to_output import _make_form_pdf
from test_overwrite_characterization import (  # noqa: F401
    SPECS,
    _add_note,
    _nav_item,
    _open_tool_on,
    _same,
    _window,
    env,
)
from test_pdf_io_remove_pipeline_result import _link_dir
from test_portal_phantom import _dialogs
from test_replace_own_input import _answer_close_prompt
from test_replace_own_input import _close as _close_event
from test_single_save import (  # noqa: F401
    _close,
    _edit_cell,
    _notes,
    _page_dirs_in_the_tests_folder,
)

from app import constants, pdf_io
from app.base import BasePage
from app.editor.tab import _MODE_FORMS
from app.i18n import t
from app.pdf_io import atomic_pdf_write, delete_pipeline_results, is_inside
from app.pipeline_leftovers import PipelineLeftovers
from app.tools.extract import TabExtrair
from app.tools.watermark import TabMarcaDagua

WIN = sys.platform == "win32"


# -- helpers -----------------------------------------------------------------


@pytest.fixture(params=["os", "simulated"])
def hold(request, monkeypatch):
    """``with hold(path):`` keeps ``path`` from being deleted meanwhile, as
    another program with it open does on Windows."""
    if request.param == "os":
        if not WIN:
            pytest.skip("only Windows refuses to delete an open file")

        def hold(path):
            return open(path, "rb")

        return hold
    held = set()

    def refusing(real):
        # By name: rmtree gives os.unlink a bare one, with a dir_fd, where
        # it can.
        def delete(path, *args, **kwargs):
            if os.path.basename(os.fspath(path)) in held:
                raise PermissionError(13, "held", os.fspath(path))
            return real(path, *args, **kwargs)
        return delete

    monkeypatch.setattr(os, "remove", refusing(os.remove))
    monkeypatch.setattr(os, "unlink", refusing(os.unlink))

    @contextmanager
    def hold(path):
        held.add(os.path.basename(path))
        try:
            yield
        finally:
            held.discard(os.path.basename(path))

    return hold


@pytest.fixture
def retries(monkeypatch):
    """The timer, off in the suite (conftest), on and quick."""
    monkeypatch.setattr(constants, "PIPELINE_RETRY_MS", (50, 50, 50))


def _folders() -> list:
    root = Path(tempfile.gettempdir())
    return sorted(str(p) for p in root.glob("pdfapps_*") if p.is_dir())


def _discard(win, monkeypatch, how: str) -> None:
    """Close every tab, or the window, and answer Discard."""
    prompts = _answer_close_prompt(monkeypatch, "Discard")
    if how == "window":
        closed = win.close()
        assert closed is True
    else:
        for _ in range(win._tab_bar.count()):
            win._close_tab(0)
    assert t("pipeline.unsaved_prompt") in prompts


def _made(root: Path, name: str = "alfa ç.pdf") -> str:
    """A result as ``_make_pipeline_temp`` places it: in a folder of its own."""
    folder = Path(tempfile.mkdtemp(prefix="", dir=root))
    (folder / name).write_bytes(b"result")
    return str(folder / name)


# -- app/pdf_io.py -----------------------------------------------------------


@pytest.fixture
def root(tmp_path) -> Path:
    folder = tmp_path / "pdfapps_pipe ç"
    folder.mkdir()
    return folder


def test_is_inside(root):
    assert is_inside(str(root / "x" / "a.pdf"), str(root))
    assert is_inside(str(root / "x" / "a.pdf"), str(root) + os.sep)
    assert not is_inside(str(root), str(root))
    assert not is_inside(str(root) + "2" + os.sep + "a.pdf", str(root))
    assert not is_inside(str(root / ".." / "a.pdf"), str(root))
    link = root.parent / "ligação ç"
    _link_dir(root, link)
    assert is_inside(str(link / "x" / "a.pdf"), str(root))


def test_the_results_go_with_their_folders(root):
    results = [_made(root), _made(root), str(root / "nunca" / "feito.pdf")]
    os.remove(results[1])

    assert delete_pipeline_results(str(root), results) is True
    assert not root.exists()


def test_a_held_result_is_left_to_try_again(root, hold):
    held, free = _made(root, "preso ç.pdf"), _made(root, "livre ç.pdf")

    with hold(held):
        assert delete_pipeline_results(str(root), [held, free]) is False
        assert os.path.isfile(held) and not os.path.exists(os.path.dirname(free))

    assert delete_pipeline_results(str(root), [held, free]) is True
    assert not root.exists()


@pytest.mark.parametrize("where", ["beside_the_result", "in_the_folder"])
def test_a_file_the_app_did_not_make_stays(root, where):
    """True all the same: nothing is left to try again for."""
    result = Path(_made(root))
    mine = (result.parent if where == "beside_the_result" else root) / "meu ç.txt"
    mine.write_text("meu", encoding="utf-8")

    assert delete_pipeline_results(str(root), [str(result)]) is True
    assert not result.exists()
    assert mine.read_text(encoding="utf-8") == "meu"


def test_a_result_outside_the_folder_is_not_deleted(root):
    """A path the folder does not account for: next to it, in it with no
    folder of its own, and through a link to a folder of the user's."""
    outside = root.parent / "documentos ç"
    outside.mkdir()
    files = [outside / "a.pdf", root / "b.pdf"]
    for path in files:
        path.write_bytes(b"do utilizador")
    _link_dir(outside, root / "ligação")

    delete_pipeline_results(
        str(root), [*map(str, files), str(root / "ligação" / "a.pdf")])

    assert all(path.read_bytes() == b"do utilizador" for path in files)


def test_a_result_still_being_written_goes_too(root):
    """Its temporary file, told by name from one of the user's. Not on
    Windows, where it is open: the answer says so, and the write ends well."""
    result = Path(_made(root))
    result.unlink()
    mine = result.with_name("tmp do utilizador.pdf")
    mine.write_bytes(b"do utilizador")
    answers = []

    class Writer:
        def write(self, stream):
            stream.write(b"novo")
            answers.append(delete_pipeline_results(str(root), [str(result)]))

    if WIN:
        atomic_pdf_write(Writer(), str(result))
        assert result.read_bytes() == b"novo"
    else:
        with pytest.raises(FileNotFoundError):
            atomic_pdf_write(Writer(), str(result))
        assert os.listdir(result.parent) == [mine.name]
    assert answers == [not WIN]
    assert mine.read_bytes() == b"do utilizador"
    # Whichever way a write ends, it is under way no longer.
    assert pdf_io._being_written == {}


def test_a_file_being_saved_elsewhere_stays(root):
    """Only the results' own temporary files go. Deleting this one too would
    make the user's save fail on Linux; Windows refuses, and the answer would
    be to try again for a file that is not the app's."""
    result = Path(_made(root))
    # Keeps the folder: once that is gone the answer is True whatever is left.
    result.with_name("meu ç.txt").write_text("meu", encoding="utf-8")
    mine = root.parent / "documentos ç" / "meu ç.pdf"
    mine.parent.mkdir()
    answers = []

    class Writer:
        def write(self, stream):
            stream.write(b"novo")
            temp, = mine.parent.iterdir()
            answers.append(delete_pipeline_results(str(root), [str(result)]))
            assert temp.exists()

    atomic_pdf_write(Writer(), str(mine))

    assert answers == [True]
    assert mine.read_bytes() == b"novo"


@pytest.mark.parametrize("error", [None, ValueError("boom")],
                         ids=["ends_well", "fails"])
def test_a_write_that_ended_is_under_way_no_longer(tmp_path, error):
    """Both ways on every platform: the write of a result being deleted (above)
    ends well on Windows and fails elsewhere, so each sees only one."""
    dst = str(tmp_path / "alfa ç.pdf")

    class Writer:
        def write(self, stream):
            assert dst in pdf_io._being_written
            if error is not None:
                raise error

    with nullcontext() if error is None else pytest.raises(ValueError):
        atomic_pdf_write(Writer(), dst)

    assert dst not in pdf_io._being_written


# -- PipelineLeftovers -------------------------------------------------------


@pytest.fixture
def service(qtbot):
    s = SimpleNamespace(in_use=[], busy=False)
    s.leftovers = PipelineLeftovers(lambda: s.in_use, lambda: s.busy)
    yield s
    s.leftovers._timer.stop()


def test_a_held_folder_goes_once_it_is_free(root, hold, retries, service, qtbot,
                                            caplog):
    result = _made(root, "segredo ç.pdf")
    service.leftovers.add(str(root), [result])
    with caplog.at_level(logging.INFO, "pdfapps"):
        with hold(result):
            service.leftovers.sweep()
            assert service.leftovers.folders() == [str(root)]

        qtbot.waitUntil(lambda: not root.exists(), timeout=3000)

    assert service.leftovers.folders() == []
    assert not service.leftovers._timer.isActive()
    # The folder only: the name comes from the user's document.
    assert str(root) in caplog.text and "segredo" not in caplog.text


def test_the_tries_end_and_the_next_cleanup_starts_them_again(
        root, hold, retries, service, monkeypatch, qtbot):
    result = _made(root)
    tries = []
    real = delete_pipeline_results
    monkeypatch.setattr("app.pipeline_leftovers.delete_pipeline_results",
                        lambda *a: tries.append(a) or real(*a))
    service.leftovers.add(str(root), [result])

    with hold(result):
        service.leftovers.sweep()
        qtbot.wait(500)
        assert len(tries) == 1 + len(constants.PIPELINE_RETRY_MS)
        assert not service.leftovers._timer.isActive()
        assert os.path.isfile(result)

        service.leftovers.sweep()
    qtbot.waitUntil(lambda: not root.exists(), timeout=3000)


def test_what_is_in_use_stays_and_the_rest_goes(root, retries, service, qtbot):
    kept, free = _made(root), _made(root)
    service.in_use = [kept, ""]
    service.leftovers.add(str(root), [kept, free])

    service.leftovers.sweep()
    qtbot.wait(150)

    assert os.path.isfile(kept) and not os.path.exists(free)
    assert service.leftovers.folders() == [str(root)]
    # Its user says when it is done: no timer for it, and no warning.
    assert not service.leftovers._timer.isActive()

    service.in_use = []
    service.leftovers.sweep()
    assert not root.exists() and service.leftovers.folders() == []


def test_nothing_goes_while_a_task_runs(root, retries, service, qtbot):
    result = _made(root)
    service.busy = True
    service.leftovers.add(str(root), [result])

    service.leftovers.sweep()
    # Longer than all the tries take: waiting for a task is not one.
    qtbot.wait(400)
    assert os.path.isfile(result)

    service.busy = False
    qtbot.waitUntil(lambda: not root.exists(), timeout=3000)


def test_the_last_sweep_leaves_no_timer(root, hold, retries, service, qtbot,
                                        caplog):
    held = _made(root, "segredo ç.pdf")
    service.leftovers.add(str(root), [held])
    with hold(held):
        service.leftovers.sweep()
        assert service.leftovers._timer.isActive()

        with caplog.at_level(logging.WARNING, "pdfapps"):
            service.leftovers.sweep_last()
    qtbot.wait(200)

    assert os.path.isfile(held)
    assert "left behind" in caplog.text and str(root) in caplog.text
    assert "segredo" not in caplog.text


@pytest.mark.parametrize("busy", [False, True], ids=["idle", "task_running"])
def test_the_last_sweep_deletes_what_is_free(root, service, busy):
    result = _made(root)
    service.busy = busy
    service.leftovers.add(str(root), [result])
    service.leftovers.sweep_last()
    assert not root.exists()


def test_the_delays_are_the_apps_and_off_in_the_suite():
    """Off here: a window left open by one test must not delete, or log,
    during another. In the app there are some, seconds apart."""
    assert constants.PIPELINE_RETRY_MS == ()
    delays = runpy.run_path(constants.__file__)["PIPELINE_RETRY_MS"]
    assert delays and min(delays) >= 1000 and list(delays) == sorted(delays)


# -- the viewer's document is closed first -----------------------------------


@pytest.mark.parametrize("how", ["last_tab", "two_tabs", "window"])
def test_a_discarded_result_leaves_nothing(env, monkeypatch, qtbot, how):
    win = _window(monkeypatch, env.tmp)
    try:
        for path in [env.a, env.b][:1 if how == "last_tab" else 2]:
            win._load_and_track(path)
            _pipeline_result(win, qtbot, path, path)
        viewers = list(win._viewers)
        still_open = []
        real = shutil.rmtree

        def rmtree(path, *args, **kwargs):
            still_open.append([v for v in viewers if v._canvas._doc is not None])
            return real(path, *args, **kwargs)
        monkeypatch.setattr(shutil, "rmtree", rmtree)

        _discard(win, monkeypatch, how)

        assert still_open == [[]]
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


def test_a_run_with_no_result_leaves_no_folder_on_close(env, monkeypatch, qtbot):
    """A run that makes none (cancelled, or a Compress with nothing to gain)
    has made its folder already."""
    win = _window(monkeypatch, env.tmp)
    try:
        extract = _open_tool_on(win, qtbot, TabExtrair, env.a)
        extract._make_pipeline_temp(env.a, extract.drop_out)
        assert len(_folders()) == 1

        closed = win.close()
        assert closed is True

        assert _folders() == []
    finally:
        _close(win, qtbot, env)


def test_closing_the_window_closes_a_presentation_of_the_result(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        _pipeline_result(win, qtbot, env.a, env.a)
        win._start_presentation()
        assert win._presentation.isVisible()

        _discard(win, monkeypatch, "window")

        assert not win._presentation.isVisible()
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


def test_closing_the_window_leaves_another_documents_presentation(
        env, monkeypatch, qtbot):
    """Not on a result: it goes on after the window, as before."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.b)
        win._start_presentation()
        win._load_and_track(env.a)
        _pipeline_result(win, qtbot, env.a, env.a)

        _discard(win, monkeypatch, "window")

        assert win._presentation.isVisible()
    finally:
        win._presentation.close()
        _close(win, qtbot, env)


# -- the editor --------------------------------------------------------------


@pytest.mark.parametrize("how", ["last_tab", "window"])
def test_the_editor_lets_go_of_a_discarded_result(env, monkeypatch, qtbot, how):
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        editor = _reopen_editor(win, qtbot)
        assert _same(editor._doc_path, temp)

        _discard(win, monkeypatch, how)

        assert not editor._doc_path and editor._canvas._doc is None
        assert editor._drop_in.path() == "" and editor._drop_out.path() == ""
        # The pickers are back, or there is no way to open a document.
        assert not editor._grp_file.isHidden()
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


def test_the_editor_stays_on_a_file_of_the_users(env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        editor = _reopen_editor(win, qtbot)
        _pipeline_result(win, qtbot, env.a, env.a)

        _discard(win, monkeypatch, "last_tab")

        assert _same(editor._doc_path, env.a)
        assert editor._canvas._doc is not None
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


def _edit_note(editor, env, qtbot):
    _add_note(editor, env)
    return lambda: len(editor._user_pending) == 1


def _edit_text(editor, env, qtbot):
    """Text typed on the page, its field still open."""
    editor._canvas.begin_inline_text_insert(
        0, pymupdf.Point(30, 40), 12.0, (0, 0, 0), "Helvetica")
    editor._canvas._inline_edit.setText("novo")
    assert editor._user_pending == []
    return lambda: [e["text"] for e in editor._user_pending] == ["novo"]


def _edit_form(editor, env, qtbot):
    editor._on_mode_btn(editor._mode_btns[_MODE_FORMS])
    editor._form_table.item(0, 1).setText("depois")
    return lambda: editor._form_table.item(0, 1).text() == "depois"


def _edit_form_then_another_mode(editor, env, qtbot):
    kept = _edit_form(editor, env, qtbot)
    editor._on_mode_btn(editor._mode_btns[0])
    assert editor._mode_idx != _MODE_FORMS
    return kept


def _edit_form_cell(editor, env, qtbot):
    """A value typed in a cell still open."""
    editor._on_mode_btn(editor._mode_btns[_MODE_FORMS])
    _edit_cell(editor, qtbot, "depois")
    return lambda: editor._form_table.item(0, 1).text() == "depois"


_EDITS = pytest.mark.parametrize(
    "edit", [_edit_note, _edit_text, _edit_form, _edit_form_then_another_mode,
             _edit_form_cell], ids=lambda f: f.__name__[6:])


@_EDITS
@pytest.mark.parametrize("then", ["another_document", "window"])
def test_edits_keep_the_editor_on_a_discarded_result(
        env, monkeypatch, qtbot, edit, then, caplog):
    """The document and its edits stay as they were; the copy goes when the
    editor leaves it, or with the app. The page has forgotten the folder by
    then, and no tab has a result: it is kept nowhere but in the
    leftovers."""
    win = _window(monkeypatch, env.tmp)
    win.show()
    try:
        form = _make_form_pdf(env.tmp / "formulário ç.pdf")
        win._load_and_track(form)
        temp = _pipeline_result(win, qtbot, form, form)
        editor = _reopen_editor(win, qtbot)
        assert _same(editor._doc_path, temp)
        kept = edit(editor, env, qtbot)

        _discard(win, monkeypatch, "last_tab")
        qtbot.wait(20)

        assert _same(editor._doc_path, temp) and os.path.isfile(temp)
        assert editor._canvas._doc is not None and kept()
        assert win._viewer.current_path() == ""
        # Kept for the editor, not because Windows refused the delete.
        assert "not deleted yet" not in caplog.text

        if then == "window":
            closed = win.close()
            assert closed is True
        else:
            editor._load_pdf(env.a)
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


def test_the_kept_result_goes_once_the_editor_has_saved_elsewhere(
        env, monkeypatch, qtbot):
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        editor = _reopen_editor(win, qtbot)
        _add_note(editor, env)
        _discard(win, monkeypatch, "last_tab")
        assert os.path.isfile(temp)
        pick = str(env.tmp / "escolhido ç.pdf")
        _dialogs(monkeypatch, pick)

        _button(win)
        qtbot.wait(50)

        assert _notes(pick) == ["nota"]
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


def test_the_kept_result_goes_once_the_editors_document_is_cleared(
        env, monkeypatch, qtbot):
    """At once, with the field's own button: not at the next cleanup."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        editor = _reopen_editor(win, qtbot)
        _add_note(editor, env)
        _discard(win, monkeypatch, "last_tab")
        assert _same(editor._doc_path, temp) and os.path.isfile(temp)

        editor._drop_in._clr.click()

        assert not editor._doc_path
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


@pytest.mark.parametrize("edited", [False, True], ids=["clean", "edited"])
def test_the_result_a_newer_one_replaced(env, monkeypatch, qtbot, edited):
    """The editor is on the first result of a chain, which no tab shows."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        first = _pipeline_result(win, qtbot, env.a, env.a)
        editor = _reopen_editor(win, qtbot)
        if edited:
            _add_note(editor, env)
        _nav, item = _nav_item(win, TabExtrair)
        win._on_nav_clicked(item)
        _pipeline_result(win, qtbot, env.a, first)
        assert bool(editor._doc_path) is edited

        _dialogs(monkeypatch, str(env.tmp / "guardado ç.pdf"))
        assert win._save_pipeline() is True

        if edited:
            assert _same(editor._doc_path, first) and os.path.isfile(first)
            assert len(editor._user_pending) == 1
            _answer_close_prompt(monkeypatch, "Discard")
            closed = win.close()
            assert closed is True
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


def test_the_editor_on_screen_goes_on_to_the_newer_result(
        env, monkeypatch, qtbot):
    """A run can end with another page open: its progress dialog closes at
    100 %, before the result is written."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        first = _pipeline_result(win, qtbot, env.a, env.a)
        editor = _reopen_editor(win, qtbot)
        assert _same(editor._doc_path, first)

        second = _pipeline_result(win, qtbot, env.b, first)

        assert _same(editor._doc_path, second)
        assert editor._grp_file.isHidden()
    finally:
        _close(win, qtbot, env)


def test_the_update_restart_takes_the_editors_result_too(env, monkeypatch, qtbot):
    """The user agreed to lose the edits (``_confirm_update_restart``), and
    no closeEvent follows: ``execve`` ends the process."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        _pipeline_result(win, qtbot, env.a, env.a)
        editor = _reopen_editor(win, qtbot)
        _add_note(editor, env)
        _discard(win, monkeypatch, "last_tab")
        assert len(_folders()) == 1
        assert win._confirm_update_restart() is True

        win._prepare_update_restart()

        assert not editor._doc_path
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


# -- renders and other programs: a file that is open for a while -------------


def _hold_renders(monkeypatch, whose: str):
    """Every page render of ``whose`` stops with the file open, from
    ``armed`` on and until ``go``. The threads are the app's own."""
    s = SimpleNamespace(armed=threading.Event(), inside=threading.Event(),
                        go=threading.Event())
    target, name = ((pymupdf.Page, "get_pixmap") if whose == "thumbnails"
                    else (sys.modules[f"app.{whose}.canvas"],
                          "render_page_image"))
    real = getattr(target, name)

    def render(*args, **kwargs):
        # The thumbnails' is the one get_pixmap with annots=False.
        if s.armed.is_set() and (whose != "thumbnails"
                                 or kwargs.get("annots") is False):
            s.inside.set()
            s.go.wait(20)
        return real(*args, **kwargs)
    monkeypatch.setattr(target, name, render)
    return s


def _result_being_rendered(win, qtbot, env, renders, whose: str) -> str:
    """A result in A's tab, with a render of it under way in ``whose``."""
    win.show()
    win._load_and_track(env.a)
    if whose != "editor":
        renders.armed.set()
    temp = _pipeline_result(win, qtbot, env.a, env.a)
    if whose == "editor":
        renders.armed.set()
        _reopen_editor(win, qtbot)
    qtbot.waitUntil(renders.inside.is_set, timeout=5000)
    return temp


@pytest.mark.parametrize("whose", ["viewer", "editor", "thumbnails"])
def test_a_render_under_way_only_delays_the_delete(
        env, monkeypatch, qtbot, retries, whose):
    win = _window(monkeypatch, env.tmp)
    renders = _hold_renders(monkeypatch, whose)
    try:
        temp = _result_being_rendered(win, qtbot, env, renders, whose)
        if WIN:
            with pytest.raises(PermissionError):
                os.rename(temp, temp + "x")
        _dialogs(monkeypatch, str(env.tmp / "guardado ç.pdf"))

        assert win._save_pipeline() is True
        renders.go.set()

        qtbot.waitUntil(lambda: _folders() == [], timeout=5000)
    finally:
        renders.go.set()
        _close(win, qtbot, env)


@pytest.mark.parametrize("whose", ["viewer", "editor", "thumbnails"])
def test_closing_the_window_waits_for_a_render(env, monkeypatch, qtbot, whose):
    win = _window(monkeypatch, env.tmp)
    renders = _hold_renders(monkeypatch, whose)
    try:
        _result_being_rendered(win, qtbot, env, renders, whose)
        timer = threading.Timer(0.3, renders.go.set)
        timer.start()

        _discard(win, monkeypatch, "window")

        assert _folders() == []
    finally:
        renders.go.set()
        _close(win, qtbot, env)


def test_closing_the_window_does_not_wait_for_ever(env, monkeypatch, qtbot, caplog):
    """A render that does not end: the window closes, with no box, and the
    log has the folder, not the file's name."""
    monkeypatch.setattr("app.window._CLOSE_JOIN_MS", 200)
    win = _window(monkeypatch, env.tmp)
    renders = _hold_renders(monkeypatch, "viewer")
    try:
        temp = _result_being_rendered(win, qtbot, env, renders, "viewer")
        start = time.monotonic()
        with caplog.at_level(logging.WARNING, "pdfapps"):
            _discard(win, monkeypatch, "window")
        took = time.monotonic() - start

        assert took < 5, took
        assert env.warnings == [] and env.modals == []
        # Elsewhere an open file is no reason not to delete it.
        assert (os.path.isfile(temp), "left behind" in caplog.text) == (WIN, WIN)
        assert Path(temp).name not in caplog.text
    finally:
        renders.go.set()
        _close(win, qtbot, env)


def test_a_result_another_program_has_open(env, monkeypatch, qtbot, hold, retries):
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        with hold(temp):
            _discard(win, monkeypatch, "last_tab")
            assert os.path.isfile(temp)

        qtbot.waitUntil(lambda: _folders() == [], timeout=5000)
    finally:
        _close(win, qtbot, env)


def test_no_try_after_the_window_is_closed(env, monkeypatch, qtbot, hold, retries):
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        with hold(temp):
            _discard(win, monkeypatch, "window")
            assert not win._leftovers._timer.isActive()

        qtbot.wait(300)

        assert os.path.isfile(temp)
        # A second close finds the window as the first left it, and does no
        # more than try again (by hand: close() on a closed window sends no
        # event).
        assert _close_event(win) is True
        assert _folders() == []
    finally:
        _close(win, qtbot, env)


# -- what is never deleted ---------------------------------------------------


def test_a_file_saved_beside_a_result_outlives_the_later_tries(
        env, monkeypatch, qtbot):
    """The first cleanup deletes the folder whole, as it always has; the
    later ones only what the app made."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        editor = _reopen_editor(win, qtbot)
        _add_note(editor, env)
        mine = Path(temp).with_name("meu ç.pdf")
        shutil.copyfile(env.b, mine)
        _discard(win, monkeypatch, "last_tab")

        closed = win.close()
        assert closed is True

        assert not os.path.exists(temp)
        assert mine.read_bytes() == Path(env.b).read_bytes()
    finally:
        _close(win, qtbot, env)


def test_closing_the_window_spares_a_file_saved_where_no_result_is(
        env, monkeypatch, qtbot):
    """In the folder of a run that made none, which no tab's cleanup takes:
    the close deletes that one, and only what the app made in it."""
    win = _window(monkeypatch, env.tmp)
    try:
        extract = _open_tool_on(win, qtbot, TabExtrair, env.a)
        never_made = extract._make_pipeline_temp(env.a, extract.drop_out)
        mine = Path(never_made).with_name("meu ç.pdf")
        shutil.copyfile(env.b, mine)

        closed = win.close()
        assert closed is True

        assert mine.read_bytes() == Path(env.b).read_bytes()
    finally:
        _close(win, qtbot, env)


@pytest.mark.parametrize("how", ["last_tab", "window"])
@pytest.mark.parametrize("where", ["editor", "another_tab"])
def test_a_file_saved_beside_a_result_and_open_is_not_deleted(
        env, monkeypatch, qtbot, where, how):
    """Split, OCR, Convert and Merge can offer that folder for a result open
    in the viewer (``_TEMP_OUTPUT_REASON``). Windows kept the file from the
    first cleanup for as long as it was open.

    With the file in the editor it still does, whatever the app does: on
    Windows those two cases pass without ``_users_file_open_in``, and only
    Linux can fail them."""
    win = _window(monkeypatch, env.tmp)
    try:
        win._load_and_track(env.a)
        temp = _pipeline_result(win, qtbot, env.a, env.a)
        mine = Path(temp).with_name("meu ç.pdf")
        shutil.copyfile(env.b, mine)
        if where == "editor":
            _reopen_editor(win, qtbot)._load_pdf(str(mine))
        else:
            win._load_and_track(str(mine))

        if how == "last_tab":
            _answer_close_prompt(monkeypatch, "Discard")
            win._close_tab(0)
        else:
            _discard(win, monkeypatch, "window")

        assert mine.read_bytes() == Path(env.b).read_bytes()
        assert not os.path.exists(temp)
        if where == "editor":
            assert _same(win._editor._doc_path, str(mine))
    finally:
        _close(win, qtbot, env)


def test_a_folder_the_app_did_not_make_is_left_alone(env, monkeypatch, qtbot):
    """The name decides nothing here (``in_pipeline_folder`` goes by it)."""
    mine = Path(tempfile.gettempdir()) / "pdfapps_meu" / "x" / "meu ç.pdf"
    mine.parent.mkdir(parents=True)
    shutil.copyfile(env.b, mine)
    win = _window(monkeypatch, env.tmp)
    try:
        # Closed again: open, Windows alone would keep it.
        win._load_and_track(str(mine))
        win._close_tab(0)
        win._load_and_track(env.a)
        _pipeline_result(win, qtbot, env.a, env.a)
        _add_note(_reopen_editor(win, qtbot), env)

        # The first cleanup, then the leftovers' last one.
        _discard(win, monkeypatch, "last_tab")
        assert win._leftovers.folders() != []
        closed = win.close()
        assert closed is True

        assert _folders() == [str(mine.parents[1])]
        assert mine.read_bytes() == Path(env.b).read_bytes()
    finally:
        _close(win, qtbot, env)


@pytest.fixture
def writing(env, monkeypatch, qtbot, request):
    """Watermark's second run on A, stopped where it writes its result: just
    before, or, by the parameter, half way (its temporary file is there, and
    open) or just after. Its progress dialog has closed at 100 %, so the
    window can be used. The first run's result, ``first``, is in the tab,
    unsaved."""
    win = _window(monkeypatch, env.tmp)
    s = SimpleNamespace(win=win, go=threading.Event(), errors=[], path="",
                        at=getattr(request, "param", "before"), first="")
    inside = threading.Event()
    real = BasePage._atomic_pdf_write

    def stop(at):
        if at == s.at:
            inside.set()
            s.go.wait(20)

    def write(writer, path, **kwargs):
        s.path = path
        real_write = writer.write

        def half_way(stream):
            stop("half_way")
            return real_write(stream)
        writer.write = half_way
        stop("before")
        real(writer, path, **kwargs)
        stop("after")

    monkeypatch.setattr("app.utils.show_error",
                        lambda parent, exc, *a, **k: s.errors.append(exc))
    page = _open_tool_on(win, qtbot, TabMarcaDagua, env.a)
    first = page._make_pipeline_temp(env.a, page.drop_out)
    shutil.copyfile(env.a, first)
    win._on_pipeline_done(first)
    s.first = first
    monkeypatch.setattr(BasePage, "_atomic_pdf_write", staticmethod(write))
    # ``env`` runs a page's work at once, in this thread.
    monkeypatch.setattr(page, "_run_background",
                        BasePage._run_background.__get__(page))
    spec = SPECS["watermark"]
    spec.before_run(page, env)
    page._run()
    qtbot.waitUntil(inside.is_set, timeout=8000)
    assert page.has_running_workers()
    s.page = page
    yield s
    s.go.set()
    qtbot.waitUntil(lambda: not page.has_running_workers(), timeout=8000)
    _close(win, qtbot, env)


def _finish(s, qtbot) -> None:
    s.go.set()
    qtbot.waitUntil(lambda: not s.page.has_running_workers(), timeout=8000)
    qtbot.wait(50)


def test_saving_does_not_take_the_folder_a_task_is_writing_in(
        env, monkeypatch, qtbot, writing):
    s = writing
    _dialogs(monkeypatch, str(env.tmp / "primeiro ç.pdf"))
    assert s.win._save_pipeline() is True
    assert os.path.isdir(os.path.dirname(s.path))

    _finish(s, qtbot)

    # The run's result is in the tab, to save; the cleanup of the first
    # one's folder, which is this one's too, does not take it.
    assert s.errors == []
    assert _same(s.win._viewer.current_path(), s.path)
    second = Path(s.path).read_bytes()
    # Even with the file closed, which on Windows is enough to keep it.
    s.win._viewer.release_document(5000)
    s.win._leftovers.sweep()
    pick = str(env.tmp / "segundo ç.pdf")
    _dialogs(monkeypatch, pick)
    assert s.win._save_pipeline() is True
    assert Path(pick).read_bytes() == second
    assert _folders() == []


@pytest.mark.parametrize("first", ["discarded", "saved"])
@pytest.mark.parametrize("writing", ["before", "half_way", "after"], indirect=True)
def test_closing_the_window_on_a_task_that_outlasts_the_wait(
        env, monkeypatch, qtbot, writing, first, caplog):
    """No later try would come: the result before the task's goes, and the
    task's own as well, except on Windows with it half written, when the
    file is open. Made from an encrypted PDF, both are decrypted copies."""
    s = writing
    ended = []
    s.page.pipeline_done.connect(ended.append)
    with caplog.at_level(logging.WARNING, "pdfapps"):
        if first == "saved":
            _dialogs(monkeypatch, str(env.tmp / "primeiro ç.pdf"))
            assert s.win._save_pipeline() is True
            closed = s.win.close()
            assert closed is True
        else:
            _discard(s.win, monkeypatch, "window")
    assert s.page.has_running_workers()

    kept = [s.path] if WIN and s.at == "half_way" else []
    assert not os.path.exists(s.first)
    assert ("left behind" in caplog.text) is bool(kept)
    _finish(s, qtbot)

    root = Path(tempfile.gettempdir())
    assert [str(p) for p in root.glob("pdfapps_*/*/*")] == kept
    assert len(_folders()) == len(kept)
    # The task's write failed, or its result is gone: with the window
    # closed, no box says so and nothing tries to open it.
    assert s.errors == [] and ended == []
    assert env.warnings == [] and env.modals == []


def test_the_retries_do_not_run_while_a_task_does(
        env, monkeypatch, qtbot, retries, writing):
    s = writing
    _dialogs(monkeypatch, str(env.tmp / "primeiro ç.pdf"))
    assert s.win._save_pipeline() is True
    qtbot.wait(400)
    assert os.path.isdir(os.path.dirname(s.path))

    _finish(s, qtbot)
    qtbot.wait(200)

    # With the timer going round: the new result is a tab's, not a leftover.
    assert s.errors == [] and os.path.isfile(s.path)
