"""N-up: the Info and the language of what it saves.

The result is the same document, with several pages on each sheet, so it
keeps the whole Info. As in ``test_page_tools_metadata``, whose originals and
page these are, every test runs the tool's own ``_run`` and reads the file it
saved with PyMuPDF, which also wrote it: what pypdf finds in there is in
``test_pdf_ops_metadata_pymupdf``.
"""

from datetime import timedelta
from pathlib import Path

import pymupdf
import pytest
import test_page_tools_metadata as page_tools
import test_watermark_encrypt_metadata as watermark_encrypt
from _inline_background import FakeWorker, run_background_inline
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from test_page_tools_metadata import (
    FINAL,
    MODIFIED,
    ONLY_IN_THE_WHOLE,
    PORTUGUESE,
    WHOLE,
    _open,
    _original,
    missing_or_damaged,
)
from test_pdf_ops_metadata import (
    ALL_NAMES,
    FULL,
    KEPT_OF_ALL,
    KEPT_OF_THEM,
    MANY_KEYS_OF_ONE_TEXT,
    NOW,
    SAVED,
    _pdf,
    _read_back,
)

from app.i18n import t
from app.pdf_ops import metadata

env, _clock = page_tools.env, page_tools._clock
lock = watermark_encrypt.lock
TWO_ON_A_SHEET = 0      # in the list of layouts
THREE_PAGES = [["page 1", "page 2"], ["page 3"]]


def _nup_page(env, src):
    page = _open(env, "nup", src)
    page.cmb_layout.setCurrentIndex(TWO_ON_A_SHEET)
    return page


def _nup(env, src):
    page = _nup_page(env, src)
    page._run()
    return page.drop_out.path()


def _sheets(path):
    with pymupdf.open(path) as doc:
        return [page.get_text().splitlines() for page in doc]


def _assert_nothing_of_the_writers(raw):
    """MuPDF is in the header of every file it saves, and nowhere else."""
    assert raw.count(b"MuPDF") == raw.count(b"% Written by MuPDF") == 1
    assert b"pypdf" not in raw


def _assert_whole(path, info=WHOLE):
    assert _sheets(path) == THREE_PAGES
    result = _read_back(path)
    assert result.info == info
    assert result.lang == ("string", "pt-PT")
    assert [text for text in ONLY_IN_THE_WHOLE
            if text not in result.raw] == [MODIFIED]
    _assert_nothing_of_the_writers(result.raw)


# ── what the PDF says ────────────────────────────────────────────────────

def test_nup_keeps_the_whole_info_and_the_language_of_the_original(
        env, tmp_path):
    src = _original(tmp_path / "relatório ç.pdf")
    before = Path(src).read_bytes()
    out = _nup(env, src)
    _assert_whole(out)
    with PdfReader(out, strict=True) as reader:
        assert reader.metadata.title == "Annual report"
        assert reader.metadata.producer == "LibreOffice"
    assert Path(src).read_bytes() == before
    assert env.infos == [(t("msg.done"), t("tool.nup.done", path=out))]
    assert env.boxes[-1]["worker"].emitted == [
        (percent, t("progress.nup.page", current=page, total=3))
        for page, percent in enumerate((33, 66, 100), 1)]


def test_nup_rounds_a_real_and_leaves_out_an_integer_beyond_64_bits(
        env, tmp_path):
    src = tmp_path / "relatório ç.pdf"
    src.write_bytes(_pdf(FULL + b"/Serial 9223372036854775808",
                         catalog=PORTUGUESE))
    result = _read_back(_nup(env, str(src)))
    assert result.info == WHOLE


@pytest.mark.parametrize("opens_freely", [False, True],
                         ids=["password to open", "owner password only"])
def test_nup_of_an_encrypted_original(env, tmp_path, lock, opens_freely):
    src = str(tmp_path / "relatório ç.pdf")
    _original(src, **({"owner": env.owner_pw} if opens_freely
                      else {"password": lock(src)}))
    _assert_whole(_nup(env, src))
    assert lock.asked == ([] if opens_freely else [src])


@pytest.mark.parametrize("locked", [False, True], ids=["plain", "locked"])
def test_nup_changes_the_text_of_no_name(env, tmp_path, lock, locked):
    src = str(tmp_path / "relatório ç.pdf")
    _original(src, info=ALL_NAMES, password=lock(src) if locked else "")
    result = _read_back(_nup(env, src))
    assert result.info == {**KEPT_OF_ALL, "ModDate": SAVED}
    assert lock.asked == ([src] if locked else [])


def test_nup_leaves_out_a_title_and_own_keys_over_the_limits(
        env, tmp_path):
    src = tmp_path / "relatório ç.pdf"
    src.write_bytes(_pdf(**MANY_KEYS_OF_ONE_TEXT))
    result = _read_back(_nup(env, str(src)))
    assert result.info == {**KEPT_OF_THEM, "ModDate": SAVED}


@missing_or_damaged
def test_a_missing_or_damaged_info_does_not_prevent_the_save(
        env, tmp_path, original, kept):
    src = tmp_path / "estragado ç.pdf"
    src.write_bytes(_pdf(**original))
    out = _nup(env, str(src))
    result = _read_back(out)
    assert result.info == {**kept, "ModDate": SAVED}
    assert "Lang" not in result.catalog
    _assert_nothing_of_the_writers(result.raw)
    assert env.warnings == []


def test_an_original_that_only_pymupdf_opens_is_saved_without_metadata(
        env, tmp_path):
    src = tmp_path / "cortado ç.pdf"
    whole = _pdf(FULL, catalog=PORTUGUESE)
    src.write_bytes(whole[:whole.index(b"xref\n0 ")])
    with pytest.raises(PdfReadError):
        PdfReader(src)
    out = _nup(env, str(src))
    assert len(_sheets(out)) == 1
    result = _read_back(out)
    assert result.info == {"ModDate": SAVED}
    assert "Lang" not in result.catalog
    _assert_nothing_of_the_writers(result.raw)


# ── while the pages are placed ───────────────────────────────────────────

class _Worker(FakeWorker):
    """``on_page``, called with N, is what else happens at the Nth page."""

    def __init__(self, on_page):
        super().__init__()
        self.on_page = on_page

    def emit(self, *args):
        super().emit(*args)
        self.on_page(len(self.emitted))


def test_the_metadata_is_of_the_version_whose_pages_were_placed(
        env, tmp_path):
    src = _original(tmp_path / "relatório ç.pdf")
    page = _nup_page(env, src)

    def replace_after_the_last_page(number):
        if number == 3:
            Path(src).write_bytes(_pdf(FINAL, catalog=b"/Lang(en)"))

    run_background_inline(page, env.monkeypatch,
                          _Worker(replace_after_the_last_page))
    page._run()
    with pymupdf.open(src) as doc:
        assert doc.metadata["title"] == "Final report"
    _assert_whole(page.drop_out.path())


def test_the_modification_date_is_that_of_the_save(
        env, tmp_path, monkeypatch):
    page = _nup_page(env, _original(tmp_path / "relatório ç.pdf"))
    worker = FakeWorker()
    run_background_inline(page, env.monkeypatch, worker)
    monkeypatch.setattr(metadata, "_now", lambda: NOW + timedelta(
        minutes=len(worker.emitted)))           # one for each page placed
    page._run()
    _assert_whole(page.drop_out.path(), {
        **WHOLE, "ModDate": ("string", "D:20261224153305+01'00'")})


@pytest.mark.parametrize("after", [0, 2, 3], ids=[
    "before the first page", "midway", "after the last page"])
def test_a_cancelled_nup_leaves_no_file(env, tmp_path, after):
    page = _nup_page(env, _original(tmp_path / "relatório ç.pdf"))
    run = run_background_inline(page, env.monkeypatch,
                                FakeWorker(cancel_after=after))
    before = sorted(tmp_path.rglob("*"))
    page._run()
    assert "error" not in run
    assert run["result"] is None
    assert len(run["worker"].emitted) == after
    assert sorted(tmp_path.rglob("*")) == before
    assert env.infos == []
