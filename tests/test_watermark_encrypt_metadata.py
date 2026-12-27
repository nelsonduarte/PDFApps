"""Watermark, and Encrypt in its two modes: the Info and the language of what
they save.

The result is the same document, stamped or with other protection, so it
keeps the whole Info. As in ``test_page_tools_metadata``, whose originals and
page these are, every test runs the tool's own ``_run`` and reads the file it
saved with PyMuPDF.
"""

import os
import re
import secrets
from datetime import timedelta
from pathlib import Path

import pymupdf
import pytest
import test_page_tools_metadata as page_tools
from _inline_background import FakeWorker, run_background_inline
from pypdf import PdfReader
from pypdf.errors import LimitReachedError, PyPdfError
from test_page_tools_metadata import (
    MODIFIED,
    WHOLE,
    _assert_whole,
    _open,
    _original,
    missing_or_damaged,
)
from test_pdf_ops_metadata import (
    ALL_NAMES,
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
UNPROTECT = 1      # in Encrypt's list of modes

# The Info of the PDF of the stamp: each field of FULL with another value,
# and a key of its own.
STAMP = (b"/Title(Paid in full)/Author(Rui)/Subject(Stamps)/Keywords(c, d)"
         b"/Creator(Inkscape)/Producer(Cairo)"
         b"/CreationDate(D:20100203040506Z)/ModDate(D:20110203040506Z)"
         b"/Trapped/True/Department(Design)/Kind/Final/Version 3"
         b"/Weight 2.5/Approved false/Archived true/Stamped(yes)")
ONLY_IN_THE_STAMP = (b"Paid in full", b"Stamps", b"Inkscape", b"Cairo",
                     b"20100203040506Z", b"20110203040506Z", b"Design",
                     b"/Stamped")


# ── running the tools ────────────────────────────────────────────────────

@pytest.fixture
def lock(monkeypatch):
    """Give a file its password in the prompt, which is not shown.
    ``lock.asked`` are the files it was asked for."""
    passwords, asked = {}, []
    monkeypatch.setattr(
        "app.utils.prompt_pdf_password",
        lambda path, _parent: asked.append(path) or (
            True, passwords.get(path, "")))

    def add(path):
        passwords[path] = secrets.token_hex(8)
        return passwords[path]

    add.asked = asked
    return add


def _write(path, password="", *, text="", **original):
    """The PDF of ``_pdf(**original)``, locked if there is a password."""
    kind = pymupdf.PDF_ENCRYPT_AES_256 if password else pymupdf.PDF_ENCRYPT_NONE
    with pymupdf.open(stream=_pdf(**original)) as doc:
        if text:
            doc[0].insert_text((20, 150), text)
        doc.save(path, encryption=kind, user_pw=password, owner_pw=password)


def _stamp(folder, password=""):
    """A PDF that says "stamp" on its first page."""
    path = str(folder / "marca ç.pdf")
    _write(path, password, info=STAMP, catalog=b"/Lang(en)", text="stamp")
    return path


def _watermark_page(env, src, stamp):
    page = _open(env, "watermark", src)
    page.drop_wm.set_path(stamp)
    return page


def _watermark(env, src):
    page = _watermark_page(env, src, _stamp(env.tmp))
    page._run()
    return page.drop_out.path()


def _protect(env, src, password=""):
    """``password`` opens the result; without one it opens freely, and only
    the owner's password lifts its restrictions."""
    page = _open(env, "encrypt", src)
    page.edit_owner.setText(env.owner_pw)
    page.edit_owner_confirm.setText(env.owner_pw)
    page.edit_user.setText(password)
    page._run()
    return page.drop_out.path()


def _unprotect(env, src):
    page = _open(env, "encrypt", src)
    page.cmb_mode.setCurrentIndex(UNPROTECT)
    page._run()
    return page.drop_out.path()


# ── Watermark ────────────────────────────────────────────────────────────

def _assert_watermarked(path, lines):
    """``lines`` are those of each page, from the bottom layer up."""
    with pymupdf.open(path) as doc:
        assert [page.get_text().splitlines() for page in doc] == lines
    result = _read_back(path)
    assert result.info == WHOLE
    assert result.lang == ("string", "pt-PT")
    assert [text for text in (*ONLY_IN_THE_STAMP, MODIFIED, b"pypdf")
            if text in result.raw] == []


def test_the_stamp_of_these_tests_shares_nothing_with_the_original(tmp_path):
    stamp = _read_back(_stamp(tmp_path))
    assert stamp.info.keys() > WHOLE.keys()
    assert not stamp.info.items() & WHOLE.items()
    assert stamp.lang == ("string", "en")
    assert all(text in stamp.raw for text in ONLY_IN_THE_STAMP)


@pytest.mark.parametrize("pages, stamped", [("", {1, 2, 3}), ("2", {2})],
                         ids=["every page", "one page"])
@pytest.mark.parametrize("above", [False, True], ids=["below", "above"])
def test_watermark_keeps_what_the_original_says_and_nothing_of_the_stamp(
        env, tmp_path, pages, stamped, above):
    src = _original(tmp_path / "relatório ç.pdf")
    stamp = _stamp(tmp_path)
    before = [Path(path).read_bytes() for path in (src, stamp)]
    page = _watermark_page(env, src, stamp)
    page.edit_pages.setText(pages)
    page.cmb_layer.setCurrentIndex(int(above))
    page._run()
    _assert_watermarked(page.drop_out.path(), [
        ([f"page {n}", "stamp"] if above else ["stamp", f"page {n}"])
        if n in stamped else [f"page {n}"] for n in (1, 2, 3)])
    assert [Path(path).read_bytes() for path in (src, stamp)] == before


@pytest.mark.parametrize("locked", [{"original"}, {"stamp"},
                                    {"original", "stamp"}],
                         ids=["original", "stamp", "both"])
def test_watermark_with_locked_files(env, tmp_path, lock, locked):
    src, stamp = str(tmp_path / "relatório ç.pdf"), str(tmp_path / "marca ç.pdf")
    _original(src, pages=2,
              password=lock(src) if "original" in locked else "")
    _stamp(tmp_path, lock(stamp) if "stamp" in locked else "")
    page = _watermark_page(env, src, stamp)
    page._run()
    _assert_watermarked(page.drop_out.path(),
                        [["stamp", "page 1"], ["stamp", "page 2"]])
    # The tool asks about the stamp whether or not it is locked.
    assert lock.asked == ([src] if "original" in locked else []) + [stamp]


@pytest.mark.parametrize("locked", [False, True], ids=["plain", "locked"])
def test_watermark_changes_the_text_of_no_name(env, tmp_path, lock, locked):
    src = str(tmp_path / "relatório ç.pdf")
    _original(src, info=ALL_NAMES, password=lock(src) if locked else "")
    result = _read_back(_watermark(env, src))
    assert result.info == {**KEPT_OF_ALL, "ModDate": SAVED}


def test_watermark_leaves_out_a_title_and_own_keys_over_the_limits(
        env, tmp_path):
    src = tmp_path / "relatório ç.pdf"
    src.write_bytes(_pdf(**MANY_KEYS_OF_ONE_TEXT))
    result = _read_back(_watermark(env, str(src)))
    assert result.info == {**KEPT_OF_THEM, "ModDate": SAVED}


@pytest.mark.parametrize("after", [1, 3], ids=["midway", "after the last page"])
def test_a_cancelled_watermark_leaves_no_file(env, tmp_path, after):
    page = _watermark_page(env, _original(tmp_path / "relatório ç.pdf"),
                           _stamp(tmp_path))
    run = run_background_inline(page, env.monkeypatch,
                                FakeWorker(cancel_after=after))
    before = sorted(tmp_path.rglob("*"))
    page._run()
    assert run["result"] is None
    assert len(run["worker"].emitted) == after
    assert sorted(tmp_path.rglob("*")) == before
    assert env.infos == []


# ── Encrypt: protect ─────────────────────────────────────────────────────

# Every text of WHOLE and the language, as pypdf writes them when nothing is
# encrypted. A PDF never encrypts names, numbers and booleans.
TEXTS = (b"Annual report", b"/Author (Ana)", b"Accounts", b"/Keywords (a",
         b"Writer", b"LibreOffice", b"20200102030405Z", b"/ModDate (D",
         b"Finance", b"/Lang (pt")


@pytest.mark.parametrize("opens_freely", [False, True],
                         ids=["password to open", "owner password only"])
@pytest.mark.parametrize("was_locked", [False, True],
                         ids=["plain original", "locked original"])
def test_protect_keeps_the_whole_info_and_encrypts_its_texts(
        env, tmp_path, lock, was_locked, opens_freely):
    src = str(tmp_path / "relatório ç.pdf")
    _original(src, password=lock(src) if was_locked else "")
    password = "" if opens_freely else secrets.token_hex(8)
    out = _protect(env, src, password)
    result = _read_back(out, password)
    assert result.info == WHOLE
    assert result.lang == ("string", "pt-PT")
    assert [text for text in TEXTS if text in result.raw] == []
    with pymupdf.open(out) as doc:
        assert doc.authenticate(env.owner_pw) & 4   # as the owner
        assert "256-bit AES" in doc.metadata["encryption"]
        assert [page.get_text() for page in doc] == [
            "page 1\n", "page 2\n", "page 3\n"]
    assert lock.asked == ([src] if was_locked else [])


# ── Encrypt: remove the protection ───────────────────────────────────────

def _assert_unprotected(path, info=WHOLE):
    _assert_whole(path, [1, 2, 3], info)
    raw = Path(path).read_bytes()
    assert b"/Encrypt" not in raw
    assert [text for text in TEXTS if text not in raw] == []


def test_unprotect_with_the_password_given_on_loading(env, tmp_path, lock):
    src = str(tmp_path / "relatório ç.pdf")
    _original(src, password=lock(src))
    _assert_unprotected(_unprotect(env, src))
    assert lock.asked == [src]


def test_unprotect_with_the_password_typed_in_the_panel(env, tmp_path, lock):
    """The file was locked after it was loaded, so the prompt never asked."""
    password = secrets.token_hex(8)
    src = _original(tmp_path / "relatório ç.pdf")
    page = _open(env, "encrypt", src)
    page.cmb_mode.setCurrentIndex(UNPROTECT)
    _original(src, password=password)

    page.edit_pwd.setText("not " + password)
    page._run()
    assert env.warnings == [(t("msg.warning"), t("tool.encrypt.wrong_pass"))]
    assert not os.path.exists(page.drop_out.path())
    assert page.edit_pwd.text() == "not " + password

    page.edit_pwd.setText(password)
    page._run()
    _assert_unprotected(page.drop_out.path())
    assert page.edit_pwd.text() == ""
    assert lock.asked == []


@pytest.mark.parametrize("typed", [False, True],
                         ids=["no password", "owner password typed"])
def test_unprotect_an_original_that_only_restricts_its_use(
        env, tmp_path, typed):
    src = _original(tmp_path / "relatório ç.pdf", owner=env.owner_pw)
    page = _open(env, "encrypt", src)
    page.cmb_mode.setCurrentIndex(UNPROTECT)
    page.edit_pwd.setText(env.owner_pw if typed else "")
    page._run()
    _assert_unprotected(page.drop_out.path())


def test_unprotect_on_the_result_of_protect(env, tmp_path, monkeypatch, lock):
    """On the same panel, which remembers the password it has just set."""
    src = _original(tmp_path / "relatório ç.pdf")
    page = _open(env, "encrypt", src)
    for field in (page.edit_owner, page.edit_owner_confirm, page.edit_user):
        field.setText(env.owner_pw)
    page._run()
    monkeypatch.setattr(metadata, "_now", lambda: NOW + timedelta(days=1))
    page.drop_in.set_path(page.drop_out.path())
    page.cmb_mode.setCurrentIndex(UNPROTECT)
    page._run()
    _assert_unprotected(page.drop_out.path(), {
        **WHOLE, "ModDate": ("string", "D:20261225153005+01'00'")})
    assert lock.asked == []


# ── the three on other originals ─────────────────────────────────────────

# The cases of missing_or_damaged, each with the Info pypdf finds in it.
missing_or_damaged_as_found = pytest.mark.parametrize(
    "original, kept, found",
    [(*case, found) for case, found in zip(missing_or_damaged.args[1], [
        KeyError,
        {"/Title": "t"},
        [1, 2],
        LimitReachedError,
        {"/Title": LimitReachedError, "/Author": "Ana"},
    ], strict=True)], ids=missing_or_damaged.kwargs["ids"])


def _write_damaged(path, password="", **original):
    """``_pdf(**original)`` as it is, or locked and with the same damage."""
    data = _pdf(**original)
    if password:
        _write(path, password, **original)
        locked = Path(path).read_bytes()
        # A stream that was its own /Length got the true one from MuPDF, of
        # two digits. It is its own again, and no object moves: the three
        # bytes this adds come out of the stream.
        for number in re.findall(rb"\n(\d+) 0 obj\n.*/Length \1 0 R", data):
            locked = re.sub(
                rb"(\n%s 0 obj\n.*?/Length )\d\d(>>\nstream\n)..." % number,
                rb"\g<1>%s 0 R\g<2>" % number, locked, count=1,
                flags=re.DOTALL)
        data = locked
    Path(path).write_bytes(data)


def _info_as_found(path, password=""):
    """The Info as pypdf reads it, with the class of the error in place of
    what it cannot read."""
    def attempt(read, key):
        try:
            return read(key)
        except (KeyError, PyPdfError) as exc:
            return type(exc)

    with PdfReader(path) as reader:
        assert reader.is_encrypted == bool(password)
        if password:
            assert reader.decrypt(password)
        info = attempt(reader.trailer.__getitem__, "/Info")
        if isinstance(info, dict):
            return {key: attempt(info.__getitem__, key) for key in info}
        return info


@pytest.mark.parametrize("run", [_watermark, _protect, _unprotect],
                         ids=["watermark", "protect", "unprotect"])
@pytest.mark.parametrize("locked", [False, True], ids=["plain", "locked"])
@missing_or_damaged_as_found
def test_a_missing_or_damaged_info_does_not_prevent_the_save(
        env, tmp_path, lock, run, locked, original, kept, found):
    src = str(tmp_path / "estragado ç.pdf")
    password = lock(src) if locked else ""
    _write_damaged(src, password, **original)
    assert _info_as_found(src, password) == found
    result = _read_back(run(env, src))
    assert result.info == {**kept, "ModDate": SAVED}
    assert "Lang" not in result.catalog
    assert b"pypdf" not in result.raw
    assert env.warnings == []
