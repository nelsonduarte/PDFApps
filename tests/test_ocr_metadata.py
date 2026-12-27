"""OCR to PDF: the Info and the language of what it saves.

The result is the same document, with text that can be searched, so it keeps
the whole Info, and nothing of the PDFs that Tesseract makes, one for each
page. As in ``test_page_tools_metadata``, whose originals and page these are,
every test runs the tool's own ``_run`` and reads the file it saved with
PyMuPDF. Tesseract is a stand-in.
"""

import os
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
import test_page_tools_metadata as page_tools
import test_watermark_encrypt_metadata as watermark_encrypt
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from test_page_tools_metadata import (
    FINAL,
    PORTUGUESE,
    WHOLE,
    _assert_whole,
    _numbers,
    _open,
    _original,
    missing_or_damaged,
)
from test_pdf_ops_metadata import FULL, NOW, SAVED, _pdf, _read_back

from app.i18n import t
from app.pdf_ops import metadata

env, _clock = page_tools.env, page_tools._clock
lock = watermark_encrypt.lock
TO_PDF = 0      # in the list of formats

# The Info of each PDF of the stand-in.
PAGE = (b"/Title(Scan)/Author(Engine)/Creator(LSTM)/Producer(Tesseract 5.5.0)"
        b"/CreationDate(D:20110203040506Z)/ModDate(D:20120203040506Z)"
        b"/Recognised(yes)")
NOT_OF_THE_ORIGINAL = (b"Scan", b"Engine", b"LSTM", b"Tesseract",
                       b"20110203040506Z", b"20120203040506Z", b"/Recognised",
                       b"pypdf")


@pytest.fixture(autouse=True)
def tesseract(env, monkeypatch):
    """Reads "page N" in the Nth image and gives a PDF in English with that
    text and its own Info. ``on_page``, called with N, is what else happens
    in the meantime."""
    ns = SimpleNamespace(on_page=lambda number: None)

    def read(lang):
        env.ocr_langs.append(lang)
        number = len(env.ocr_langs)
        ns.on_page(number)
        return f"page {number}"

    def to_pdf(_img, lang=None, extension="pdf"):
        assert extension == "pdf"
        with pymupdf.open(stream=_pdf(PAGE, catalog=b"/Lang(en)")) as doc:
            doc.delete_page(1)
            doc[0].insert_text((20, 100), read(lang))
            data = doc.tobytes()
        assert [text for text in NOT_OF_THE_ORIGINAL
                if text not in data] == [b"pypdf"]
        return data

    pytesseract = sys.modules["pytesseract"]
    monkeypatch.setattr(pytesseract, "image_to_pdf_or_hocr", to_pdf,
                        raising=False)
    monkeypatch.setattr(pytesseract, "image_to_string",
                        lambda _img, lang=None: read(lang) + " ç €\n")
    return ns


def _to_pdf(env, src):
    page = _open(env, "ocr", src)
    page.cmb_fmt.setCurrentIndex(TO_PDF)
    return page


def _ocr(env, src):
    page = _to_pdf(env, src)
    page._run()
    return page.drop_out.path()


def _assert_only_the_original(path):
    raw = Path(path).read_bytes()
    assert [text for text in NOT_OF_THE_ORIGINAL if text in raw] == []


# ── what the PDF says ────────────────────────────────────────────────────

def test_ocr_keeps_the_whole_info_and_the_language_of_the_original(
        env, tmp_path):
    src = _original(tmp_path / "relatório ç.pdf")
    before = Path(src).read_bytes()
    out = _ocr(env, src)
    _assert_whole(out, [1, 2, 3])               # in Portuguese
    _assert_only_the_original(out)
    assert env.ocr_langs == ["eng"] * 3
    assert Path(src).read_bytes() == before
    assert env.infos == [(t("msg.done"), t("tool.ocr.done", path=out))]


@pytest.mark.parametrize("opens_freely", [False, True],
                         ids=["password to open", "owner password only"])
def test_ocr_of_an_encrypted_original(env, tmp_path, lock, opens_freely):
    src = str(tmp_path / "relatório ç.pdf")
    _original(src, **({"owner": env.owner_pw} if opens_freely
                      else {"password": lock(src)}))
    out = _ocr(env, src)
    _assert_whole(out, [1, 2, 3])
    _assert_only_the_original(out)
    assert lock.asked == ([] if opens_freely else [src])


@missing_or_damaged
def test_a_missing_or_damaged_info_does_not_prevent_the_save(
        env, tmp_path, original, kept):
    src = tmp_path / "estragado ç.pdf"
    src.write_bytes(_pdf(**original))
    out = _ocr(env, str(src))
    result = _read_back(out)
    assert result.info == {**kept, "ModDate": SAVED}
    assert "Lang" not in result.catalog
    _assert_only_the_original(out)
    assert env.warnings == []


def test_an_original_that_only_pymupdf_opens_is_saved_without_metadata(
        env, tmp_path):
    src = tmp_path / "cortado ç.pdf"
    whole = _pdf(FULL, catalog=PORTUGUESE)
    src.write_bytes(whole[:whole.index(b"xref\n0 ")])
    with pytest.raises(PdfReadError):
        PdfReader(src)
    out = _ocr(env, str(src))
    assert _numbers(out) == [1, 2]
    result = _read_back(out)
    assert result.info == {"ModDate": SAVED}
    assert "Lang" not in result.catalog
    _assert_only_the_original(out)
    assert env.warnings == []


# ── while the OCR runs ───────────────────────────────────────────────────

def test_the_metadata_is_of_the_version_whose_pages_were_read(
        env, tmp_path, tesseract):
    src = _original(tmp_path / "relatório ç.pdf")

    def replace_during_the_last_page(number):
        if number == 3:
            Path(src).write_bytes(_pdf(FINAL, catalog=b"/Lang(en)"))

    tesseract.on_page = replace_during_the_last_page
    out = _ocr(env, src)
    with pymupdf.open(src) as doc:
        assert doc.metadata["title"] == "Final report"
    _assert_whole(out, [1, 2, 3])


def test_the_modification_date_is_that_of_the_save(
        env, tmp_path, monkeypatch):
    monkeypatch.setattr(metadata, "_now", lambda: NOW + timedelta(
        minutes=len(env.ocr_langs)))            # one for each page read
    out = _ocr(env, _original(tmp_path / "relatório ç.pdf"))
    _assert_whole(out, [1, 2, 3], {
        **WHOLE, "ModDate": ("string", "D:20261224153305+01'00'")})


@pytest.mark.parametrize("during", [1, 2])
def test_a_cancelled_ocr_leaves_no_file(env, tmp_path, tesseract, during):
    page = _to_pdf(env, _original(tmp_path / "relatório ç.pdf"))
    before = sorted(tmp_path.rglob("*"))
    tesseract.on_page = lambda number: (number == during
                                        and page._runner.cancel())
    page._run()
    assert len(env.ocr_langs) == during
    assert sorted(tmp_path.rglob("*")) == before
    assert env.infos == []
    assert env.statuses[-1] == t("progress.cancelled")


# ── the other format ─────────────────────────────────────────────────────

def test_the_text_output_is_only_the_text_tesseract_read(env, tmp_path):
    page = _open(env, "ocr", _original(tmp_path / "relatório ç.pdf"))
    page._run()
    expected = "page 1 ç €\n\fpage 2 ç €\n\fpage 3 ç €\n"
    assert Path(page.drop_out.path()).read_bytes() == (
        expected.replace("\n", os.linesep).encode("utf-8"))
