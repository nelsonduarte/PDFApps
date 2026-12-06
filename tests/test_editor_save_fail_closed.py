"""The editor's save fails closed (PR-SEC1, R2).

A redaction the app cannot prove, in memory or in the written file, saves
nothing: the destination keeps its bytes (or is not created), no temporary
file is left, the user sees a warning with the page and no "save anyway",
the edits stay pending, and the canvas gets its document back. The
document ``_run`` opened is closed either way. A redaction that verifies is
saved and checked on disk first, with the password when the output is
encrypted again.
"""

import logging
import os
from pathlib import Path

import pymupdf
import pytest
from _redaction_fixtures import QUOTE_AFFECTED, QUOTE_UNSURE, geometry_doc, stream_doc
from pypdf import PdfReader
from PySide6.QtWidgets import QMessageBox

from app import utils
from app.editor import tab as tab_mod
from app.editor.tab import TabEditar
from app.i18n import t
from app.page_geometry import PageGeometry
from app.page_write import preserve_rotate_keys
from app.redaction import RedactionVerificationError

_PASSWORD = "sénha ç 1"


def _save(doc, path, **opts):
    doc.save(path, **opts)
    doc.close()
    return path


def _visible_rect(path, word, password=None):
    with pymupdf.open(path) as doc:
        if password:
            doc.authenticate(password)
        page = doc[0]
        geom = PageGeometry.from_page(page)
        with preserve_rotate_keys(doc, [0]):
            hits = page.search_for(word)
        assert len(hits) == 1
        x0, y0, x1, y1 = geom.rect_to_visible(tuple(hits[0]))
    return pymupdf.Rect(x0 - 1, y0 - 1, x1 + 1, y1 + 1)


def _redact(rect):
    return {"type": "redact", "page": 0, "rect": rect, "fill": (0, 0, 0)}


def _listing(folder):
    return sorted(p.name for p in folder.iterdir())


@pytest.fixture
def editor(qapp, tmp_path, monkeypatch):
    """A TabEditar whose dialogs are recorded instead of shown."""
    folder = tmp_path / "pasta ç"
    folder.mkdir()
    shown = {"boxes": [], "infos": [], "warnings": [], "errors": []}

    def _exec(box):
        shown["boxes"].append((box.icon(), box.windowTitle(), box.text(),
                               box.detailedText(), list(box.buttons())))
        return 0

    def _show_error(parent, exc):
        # keep the exception, and with it the frame of _run and its locals
        shown["errors"].append(exc)
        utils.show_error(parent, exc)

    monkeypatch.setattr(QMessageBox, "exec", _exec)
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *a, **k: shown["infos"].append(a)))
    monkeypatch.setattr(QMessageBox, "warning",
                        staticmethod(lambda *a, **k: shown["warnings"].append(a)))
    monkeypatch.setattr(tab_mod, "show_error", _show_error)
    tab = TabEditar(lambda *a, **k: None)
    yield tab, folder, shown
    tab._canvas.release_doc()
    tab.deleteLater()
    qapp.processEvents()


def _open(tab, src, out):
    tab._load_pdf(str(src))
    assert tab._canvas._doc is not None
    tab._drop_out.set_path(str(out))


# ── a redaction refused in memory ────────────────────────────────────────

@pytest.mark.parametrize("target", ["new", "existing", "own input"])
def test_a_refused_redaction_saves_nothing(editor, target, caplog):
    tab, folder, shown = editor
    src = _save(stream_doc(QUOTE_UNSURE),
                folder / "original ç.pdf")
    original = src.read_bytes()
    out = {"new": folder / "saída ç.pdf", "existing": folder / "saída ç.pdf",
           "own input": src}[target]
    if target == "existing":
        out.write_bytes(b"%PDF-1.7 previous\n")
    before_out = out.read_bytes() if out.exists() else None
    _open(tab, src, out)
    tab._add({"type": "note", "page": 0, "point": pymupdf.Point(300, 300),
              "text": "a note"})
    tab._add(_redact(_visible_rect(src, "SECRET")))
    pending = list(tab._pending)
    listing = _listing(folder)

    with caplog.at_level(logging.WARNING):
        tab._run()

    # nothing reached the disk
    assert src.read_bytes() == original
    if before_out is None:
        assert not out.exists()
    else:
        assert out.read_bytes() == before_out
    assert _listing(folder) == listing, "no temporary file left"
    # the warning: the refusal's own text with the page, nothing to bypass it
    assert [type(e) for e in shown["errors"]] == [RedactionVerificationError]
    assert [b[:4] for b in shown["boxes"]] == [
        (QMessageBox.Icon.Warning, t("msg.warning"),
         t("tool.err.redaction_unverified", page=1), "")]
    assert shown["boxes"][0][4] == [], "no extra button (no save anyway)"
    assert "1" in shown["boxes"][0][2]
    assert shown["infos"] == []
    # the edits stay, and the canvas has its document back
    assert tab._pending == pending
    assert tab._pending_list.count() == len(pending)
    assert tab._canvas._doc is not None and not tab._canvas._doc.is_closed
    assert tab._canvas.page_count() == 1
    # the document _run opened is closed: the frame the exception holds
    # still has it
    frame_doc = shown["errors"][0].__traceback__.tb_frame.f_locals["doc"]
    assert frame_doc is not None and frame_doc.is_closed
    # the log names the class and the page, never the page's text
    refused = [r for r in caplog.records
               if r.getMessage().startswith("PDF write refused")]
    assert len(refused) == 1 and refused[0].exc_info is None
    assert "RedactionVerificationError on page 1" in refused[0].getMessage()
    assert "SECRET" not in caplog.text and "Tail" not in caplog.text


def test_after_a_refusal_an_encrypted_document_comes_back_open(
        editor, monkeypatch):
    """The canvas reopens the document with the password it had: a locked
    document would leave the editor with pages it cannot draw."""
    tab, folder, shown = editor
    src = _save(stream_doc(QUOTE_UNSURE),
                folder / "original ç.pdf",
                encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=_PASSWORD,
                owner_pw=_PASSWORD)
    monkeypatch.setattr(utils, "prompt_pdf_password",
                        lambda path, parent=None: (True, _PASSWORD))
    _open(tab, src, folder / "saída ç.pdf")
    monkeypatch.setattr(tab, "_prompt_encryption_choice", lambda: "protect")
    tab._add(_redact(_visible_rect(src, "SECRET", _PASSWORD)))
    tab._run()
    assert [type(e) for e in shown["errors"]] == [RedactionVerificationError]
    doc = tab._canvas._doc
    assert doc is not None and not doc.is_closed
    assert not doc.is_encrypted, "authenticated again"
    assert "SECRET" in doc[0].get_text()


def test_cancelling_the_encryption_question_leaves_everything(
        editor, monkeypatch):
    """The ``finally`` that closes ``_run``'s document runs on this early
    return too, before any document was opened."""
    tab, folder, shown = editor
    src = _save(geometry_doc(0, False, 1), folder / "original ç.pdf",
                encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=_PASSWORD,
                owner_pw=_PASSWORD)
    out = folder / "saída ç.pdf"
    monkeypatch.setattr(utils, "prompt_pdf_password",
                        lambda path, parent=None: (True, _PASSWORD))
    _open(tab, src, out)
    canvas_doc = tab._canvas._doc
    monkeypatch.setattr(tab, "_prompt_encryption_choice", lambda: None)
    tab._add(_redact(_visible_rect(src, "SECRET", _PASSWORD)))
    tab._run()
    assert not out.exists() and shown["errors"] == [] and shown["boxes"] == []
    assert len(tab._pending) == 1
    assert tab._canvas._doc is canvas_doc and not canvas_doc.is_closed


def test_after_a_refusal_the_original_can_be_replaced(editor):
    """On Windows a document left open would hold the file."""
    tab, folder, shown = editor
    src = _save(stream_doc(QUOTE_UNSURE),
                folder / "original ç.pdf")
    _open(tab, src, src)
    tab._add(_redact(_visible_rect(src, "SECRET")))
    tab._run()
    assert len(shown["errors"]) == 1  # held, and _run's frame with it
    tab._canvas.release_doc()
    other = folder / "other.pdf"
    other.write_bytes(b"%PDF-1.7 other\n")
    os.replace(other, src)
    os.remove(src)


def test_the_user_can_drop_the_refused_edit_and_save_the_rest(editor):
    tab, folder, shown = editor
    src = _save(stream_doc(QUOTE_UNSURE),
                folder / "original ç.pdf")
    out = folder / "saída ç.pdf"
    _open(tab, src, out)
    tab._add({"type": "note", "page": 0, "point": pymupdf.Point(300, 300),
              "text": "a note"})
    tab._add(_redact(_visible_rect(src, "SECRET")))
    tab._run()
    assert not out.exists()
    tab._undo()
    tab._run()
    assert out.exists()
    assert len(shown["infos"]) == 1 and len(shown["boxes"]) == 1
    with pymupdf.open(out) as doc:
        assert [a.info["content"] for a in doc[0].annots()] == ["a note"]


# ── a page the editor cannot handle (review D12) ─────────────────────────

def _text_edit(src, needle, new_text):
    with pymupdf.open(src) as doc:
        for block in doc[0].get_text("dict")["blocks"]:
            for line in block.get("lines", ()):
                for span in line["spans"]:
                    if span["text"] == needle:
                        bb = span["bbox"]
                        return {"type": "text_edit", "page": 0,
                                "bbox": list(bb), "old_text": needle,
                                "new_text": new_text,
                                "size": max(span["size"], bb[3] - bb[1]),
                                "font_size": span["size"],
                                "color": span["color"], "font": span["font"],
                                "flags": span["flags"],
                                "ascender": span["ascender"],
                                "descender": span["descender"],
                                "origin": list(span["origin"])}
    raise AssertionError(needle)


def _rotate_45(doc):
    doc.xref_set_key(doc[0].xref, "Rotate", "45")
    return doc


@pytest.mark.parametrize("case, key", [
    ("redact, /Rotate 45", "edit.err.page_geometry_unsupported"),
    ("text edit, /UserUnit 2", "edit.err.user_unit_unsupported"),
])
def test_the_editor_says_the_edits_are_still_pending(editor, case, key):
    tab, folder, shown = editor
    if case.startswith("redact"):
        src = _save(_rotate_45(geometry_doc(0, False, 1)),
                    folder / "original ç.pdf")
        edit = _redact(pymupdf.Rect(100, 100, 300, 400))
    else:
        src = _save(geometry_doc(0, False, 2), folder / "original ç.pdf")
        edit = _text_edit(src, "SECRET", "Public")
    out = folder / "saída ç.pdf"
    _open(tab, src, out)
    tab._add({"type": "note", "page": 0, "point": pymupdf.Point(300, 300),
              "text": "a note"})
    tab._add(edit)
    tab._run()
    assert not out.exists()
    assert [b[2] for b in shown["boxes"]] == [t(key, page=1)]
    assert "1" in shown["boxes"][0][2]
    assert type(shown["errors"][0]).__name__.startswith("Edit")
    assert len(tab._pending) == 2
    tab._undo()  # the way out the text gives
    tab._run()
    assert out.exists() and len(shown["infos"]) == 1


# ── the written file is checked before it replaces anything (S-1) ────────

def test_a_save_that_loses_the_redaction_is_refused(editor, monkeypatch):
    """In memory everything verifies; the bytes written do not. Only the
    check of the written file can see it."""
    tab, folder, shown = editor
    src = _save(geometry_doc(90, True, 1), folder / "original ç.pdf")
    original = src.read_bytes()
    out = folder / "saída ç.pdf"
    _open(tab, src, out)
    tab._add(_redact(_visible_rect(src, "SECRET")))
    real_save = pymupdf.Document.save

    def save_the_original(self, path, *args, **kwargs):
        Path(path).write_bytes(original)

    with monkeypatch.context() as m:
        m.setattr(pymupdf.Document, "save", save_the_original)
        tab._run()
    assert pymupdf.Document.save is real_save
    assert not out.exists()
    assert _listing(folder) == ["original ç.pdf"]
    assert len(shown["errors"]) == 1
    assert shown["errors"][0].checks == ("saved",)
    assert [b[2] for b in shown["boxes"]] == [
        t("tool.err.redaction_unverified", page=1)]
    assert len(tab._pending) == 1


# ── a redaction that verifies ────────────────────────────────────────────

@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_a_verified_redaction_is_saved(editor, monkeypatch, rotation):
    tab, folder, shown = editor
    src = _save(geometry_doc(rotation, True, 1), folder / "original ç.pdf")
    out = folder / "saída ç.pdf"
    _open(tab, src, out)
    tab._add(_redact(_visible_rect(src, "SECRET")))
    calls = []
    real_write = tab_mod.atomic_pdf_write
    real_verify = tab_mod.verify_saved

    def spy_write(doc, dst, **kwargs):
        calls.append(("write", kwargs.get("save_opts"), kwargs.get("verify")))
        return real_write(doc, dst, **kwargs)

    def spy_verify(path, records, **kwargs):
        calls.append(("verify", path, len(records)))
        return real_verify(path, records, **kwargs)

    monkeypatch.setattr(tab_mod, "atomic_pdf_write", spy_write)
    monkeypatch.setattr(tab_mod, "verify_saved", spy_verify)
    tab._run()

    assert shown["errors"] == [] and len(shown["infos"]) == 1
    assert [c[0] for c in calls] == ["write", "verify"]
    assert calls[0][1]["garbage"] >= 1, "S-8: the orphans must go"
    assert calls[1][2] == 1 and calls[1][1] != str(out)
    assert tab._pending == []
    with pymupdf.open(out) as doc:
        text = doc[0].get_text()
        assert doc[0].rotation == rotation
    assert "SECRET" not in text and "Other" in text
    assert "SECRET" not in PdfReader(out).pages[0].extract_text()


def test_a_page_with_quote_operators_is_saved(editor):
    """Ghostscript's ' after TL (#5152): rewritten first (R5a), so the
    redaction verifies and the file is written."""
    tab, folder, shown = editor
    src = _save(stream_doc(QUOTE_AFFECTED["quote_tail"]),
                folder / "original ç.pdf")
    out = folder / "saída ç.pdf"
    _open(tab, src, out)
    tab._add(_redact(_visible_rect(src, "SECRET")))
    tab._run()
    assert shown["errors"] == [] and len(shown["infos"]) == 1
    assert tab._pending == []
    with pymupdf.open(out) as doc:
        words = doc[0].get_text().split()
    assert "SECRET" not in words and {"Line1", "Tail"} <= set(words)
    assert "SECRET" not in PdfReader(out).pages[0].extract_text()


def test_a_save_with_no_removal_is_not_checked(editor, monkeypatch):
    tab, folder, shown = editor
    src = _save(geometry_doc(0, False, 1), folder / "original ç.pdf")
    out = folder / "saída ç.pdf"
    _open(tab, src, out)
    tab._add({"type": "note", "page": 0, "point": pymupdf.Point(300, 300),
              "text": "a note"})
    seen = []
    real_write = tab_mod.atomic_pdf_write

    def spy_write(doc, dst, **kwargs):
        seen.append(kwargs.get("verify"))
        return real_write(doc, dst, **kwargs)

    monkeypatch.setattr(tab_mod, "atomic_pdf_write", spy_write)
    tab._run()
    assert seen == [None]
    assert out.exists() and shown["errors"] == []


def test_an_encrypted_output_is_checked_with_its_password(editor, monkeypatch):
    tab, folder, shown = editor
    doc = geometry_doc(90, False, 1)
    src = _save(doc, folder / "original ç.pdf",
                encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=_PASSWORD,
                owner_pw=_PASSWORD)
    out = folder / "saída ç.pdf"
    monkeypatch.setattr(utils, "prompt_pdf_password",
                        lambda path, parent=None: (True, _PASSWORD))
    _open(tab, src, out)
    assert tab._pdf_password == _PASSWORD
    monkeypatch.setattr(tab, "_prompt_encryption_choice", lambda: "protect")
    tab._add(_redact(_visible_rect(src, "SECRET", _PASSWORD)))
    tab._run()
    assert shown["errors"] == [], shown["errors"]
    with pymupdf.open(out) as saved:
        assert saved.needs_pass
        assert saved.authenticate(_PASSWORD)
        text = saved[0].get_text()
    assert "SECRET" not in text and "Other" in text
