"""The editor's Forms mode: the Info and the language of what it saves.

The result is the same document, filled in, so it keeps the whole Info. As
in ``test_page_tools_metadata``, whose page and expected values these are,
every test opens a PDF in the editor, runs its own ``_run`` in Forms mode and
reads the file it saved with PyMuPDF. The other modes of the editor save by
another path and are not tested here.
"""

from datetime import timedelta
from pathlib import Path

import pymupdf
import pytest
import test_page_tools_metadata as page_tools
import test_watermark_encrypt_metadata as watermark_encrypt
from _form_fields import add_text_field
from PySide6.QtWidgets import QMessageBox
from test_page_tools_metadata import (
    MODIFIED,
    PORTUGUESE,
    WHOLE,
    missing_or_damaged,
)
from test_pdf_ops_metadata import FULL, NOW, SAVED, _pdf, _read_back
from test_watermark_encrypt_metadata import TEXTS

from app.editor.tab import _MODE_FORMS
from app.i18n import t
from app.pdf_ops import metadata

env, _clock = page_tools.env, page_tools._clock
lock = watermark_encrypt.lock


def _form(path, password="", *, owner="", info=FULL, catalog=PORTUGUESE,
          **original):
    """A PDF of ``_pdf`` with a text field, "nome", on its first page.
    ``password`` opens it; with ``owner`` alone it opens without one, though
    it is encrypted."""
    path = Path(path)
    path.write_bytes(_pdf(info, catalog=catalog, **original))
    with pymupdf.open(path) as doc:
        add_text_field(doc)
        if not (password or owner):
            # Appended to the file: writing all of it again would repair
            # some of the damaged originals.
            doc.saveIncr()
            return str(path)
        locked = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                             user_pw=password, owner_pw=owner or password)
    path.write_bytes(locked)
    return str(path)


# ── running the editor ───────────────────────────────────────────────────

def _editor(env, qtbot, src):
    """The editor on ``src``, in Forms mode, once it has read the fields,
    which it does from a timer."""
    editor = env.make(page_tools.SPECS["editor"])
    editor._on_mode_btn(editor._mode_btns[_MODE_FORMS])
    editor._drop_in.set_path(src)
    qtbot.waitUntil(lambda: bool(editor._form_table.rowCount()
                                 or editor._form_status.text()))
    return editor


def _save(editor, value="depois"):
    editor._form_table.item(0, 1).setText(value)
    editor._run()
    return editor._drop_out.path()


def _answer(monkeypatch, button):
    """Press ``button``, a translation key, in the box that asks about the
    protection. Returns the text of each box shown."""
    asked = []

    def press(box):
        asked.append(box.text())
        (found,) = [b for b in box.buttons() if b.text() == t(button)]
        found.click()

    monkeypatch.setattr(QMessageBox, "exec", press)
    return asked


def _value(path, password=""):
    """What the only field of the file at ``path`` says."""
    with pymupdf.open(path) as doc:
        if password:
            assert doc.authenticate(password)
        assert doc.page_count == 2
        ((name, value),) = [(widget.field_name, widget.field_value)
                            for page in doc for widget in page.widgets()]
    assert name == "nome"
    return value


def _assert_whole(path, password="", *, value="depois", info=WHOLE):
    """Returns the bytes of the file."""
    assert _value(path, password) == value
    result = _read_back(path, password)
    assert result.info == info
    assert result.lang == ("string", "pt-PT")
    assert [text for text in (MODIFIED, b"pypdf") if text in result.raw] == []
    return result.raw


# ── what the PDF says ────────────────────────────────────────────────────

def test_a_filled_in_form_keeps_the_whole_info_and_the_language(
        env, qtbot, tmp_path):
    src = _form(tmp_path / "formulário ç.pdf")
    before = Path(src).read_bytes()
    out = _save(_editor(env, qtbot, src))
    _assert_whole(out)
    assert Path(src).read_bytes() == before
    assert _value(src) == "antes"
    assert env.infos == [(t("msg.done"), t("msg.form_saved", path=out))]


@pytest.mark.parametrize("protect", [False, True],
                         ids=["without protection", "protected"])
def test_a_locked_original(env, qtbot, tmp_path, monkeypatch, lock, protect):
    src = str(tmp_path / "formulário ç.pdf")
    password = lock(src)
    _form(src, password)
    asked = _answer(monkeypatch, "editor.encrypt.save_protected" if protect
                    else "editor.encrypt.save_unprotected")
    out = _save(_editor(env, qtbot, src))
    raw = _assert_whole(out, password if protect else "")
    in_clear = [text for text in (*TEXTS, b"depois") if text in raw]
    assert in_clear == ([] if protect else [*TEXTS, b"depois"])
    assert (b"/Encrypt" in raw) == protect
    assert lock.asked == [src]
    assert asked == [t("editor.encrypt.warning_text")]


def test_an_original_that_only_restricts_its_use(env, qtbot, tmp_path, lock):
    src = _form(tmp_path / "formulário ç.pdf", owner=env.owner_pw)
    assert b"/Encrypt" in Path(src).read_bytes()
    _assert_whole(_save(_editor(env, qtbot, src)))
    assert lock.asked == []


@missing_or_damaged
def test_a_missing_or_damaged_info_does_not_prevent_the_save(
        env, qtbot, tmp_path, original, kept):
    src = _form(tmp_path / "estragado ç.pdf", catalog=b"", **original)
    out = _save(_editor(env, qtbot, src))
    assert _value(out) == "depois"
    result = _read_back(out)
    assert result.info == {**kept, "ModDate": SAVED}
    assert "Lang" not in result.catalog
    assert b"pypdf" not in result.raw
    assert env.warnings == []


@pytest.mark.parametrize("from_the_result", [False, True],
                         ids=["the original again", "the saved file"])
def test_a_second_save_only_updates_the_modification_date(
        env, qtbot, tmp_path, monkeypatch, from_the_result):
    editor = _editor(env, qtbot, _form(tmp_path / "formulário ç.pdf"))
    first = _save(editor)
    _assert_whole(first)
    monkeypatch.setattr(metadata, "_now", lambda: NOW + timedelta(days=1))
    if from_the_result:
        editor = _editor(env, qtbot, first)
    second = _save(editor, "outra vez")
    assert (second == first) != from_the_result
    _assert_whole(second, value="outra vez", info={
        **WHOLE, "ModDate": ("string", "D:20261225153005+01'00'")})


# ── nothing to save ──────────────────────────────────────────────────────

def test_cancelling_the_question_on_the_protection_saves_nothing(
        env, qtbot, tmp_path, monkeypatch, lock):
    src = str(tmp_path / "formulário ç.pdf")
    _form(src, lock(src))
    asked = _answer(monkeypatch, "btn.cancel")
    editor = _editor(env, qtbot, src)
    before = sorted(tmp_path.rglob("*"))
    _save(editor)
    assert asked == [t("editor.encrypt.warning_text")]
    assert sorted(tmp_path.rglob("*")) == before
    assert env.infos == []
    assert editor._form_values() != editor._form_loaded     # still to save


@pytest.mark.parametrize("form", [b"", b"/AcroForm<</Fields[]>>"],
                         ids=["no form", "form with no fields"])
def test_a_pdf_with_no_fields_is_not_saved(env, qtbot, tmp_path, form):
    src = tmp_path / "relatório ç.pdf"
    src.write_bytes(_pdf(FULL, catalog=PORTUGUESE + form))
    editor = _editor(env, qtbot, str(src))
    before = sorted(tmp_path.rglob("*"))
    env.statuses.clear()
    editor._run()
    assert env.statuses == [t("editor.forms.no_fields")]
    assert sorted(tmp_path.rglob("*")) == before
    assert env.infos == []
