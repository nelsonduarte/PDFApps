"""Extract, Split, Reorder and Merge: the Info and the language of what they
save. At the end, every tool that writes them with ``app.pdf_ops.metadata``,
on one PDF and then on another.

Every test runs the tool's own ``_run``, the last one by its button, on the
page and the stand-ins of ``test_overwrite_characterization``, and reads the
file it saved with PyMuPDF. What can be read from an original and what each
decision keeps is in ``test_pdf_ops_metadata``; here, that each tool takes the
right one, on the file as it is when it runs. The Info is compared whole: a
creator, an own key or an old date where there should be none is a failure.
"""

import os
import secrets
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
import test_overwrite_characterization as characterization
from _form_fields import add_text_field
from PySide6.QtWidgets import QPushButton
from test_pdf_ops_metadata import (
    CREATED,
    DESCRIPTION,
    FIRST_EXTRA,
    FULL,
    INFO,
    NOW,
    SAVED,
    _own_length,
    _pdf,
    _read_back,
)

from app.editor.tab import _MODE_FORMS
from app.i18n import t
from app.pdf_ops import metadata
from app.tools.merge import TabJuntar

SPECS = characterization.SPECS
# The fixture: the pages, the fail-closed modals, the recorded boxes.
env = characterization.env

# What the two decisions make of FULL.
PART = {**DESCRIPTION, "Producer": ("string", "LibreOffice"),
        "CreationDate": SAVED, "ModDate": SAVED}
WHOLE = {**PART, "Creator": ("string", "Writer"), "CreationDate": CREATED,
         "Trapped": ("name", "/False"), "Department": ("string", "Finance"),
         "Kind": ("name", "/Draft"), "Version": ("int", "7"),
         "Weight": ("float", "1234567.9"), "Approved": ("bool", "true"),
         "Archived": ("bool", "false")}
# Of FULL, what may be nowhere in the bytes of a part. The dates go without
# their "D:", because pypdf writes the colon as an escape.
MODIFIED = b"20210102030405Z"
ONLY_IN_THE_WHOLE = (b"Writer", b"Finance", b"Draft", b"1234567",
                     b"20200102030405Z", MODIFIED)
PORTUGUESE = b"/Lang(pt-PT)"


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(metadata, "_now", lambda: NOW)


def _original(path, pages=3, info=FULL, password="", *, owner="",
              catalog=PORTUGUESE):
    """A PDF whose pages read "page 1", "page 2"... ``password`` opens it;
    with ``owner`` alone it opens without one, though it is encrypted."""
    lock = {"encryption": pymupdf.PDF_ENCRYPT_AES_256, "user_pw": password,
            "owner_pw": owner or password} if password or owner else {}
    with pymupdf.open(stream=_pdf(info, catalog=catalog)) as doc:
        while doc.page_count < pages:
            doc.new_page()
        for page in doc:
            page.insert_text((20, 100), f"page {page.number + 1}")
        doc.save(path, **lock)
    return str(path)


def _numbers(path):
    """The pages of an :func:`_original` that ``path`` has, in its order; 0
    for a page with no text."""
    with pymupdf.open(path) as doc:
        return [int(page.get_text().removeprefix("page ") or 0)
                for page in doc]


def _assert_part(path, numbers):
    assert _numbers(path) == numbers
    result = _read_back(path)
    assert result.info == PART
    assert result.lang == ("string", "pt-PT")
    assert [text for text in (*ONLY_IN_THE_WHOLE, b"pypdf")
            if text in result.raw] == []


def _assert_whole(path, numbers, info=WHOLE):
    assert _numbers(path) == numbers
    result = _read_back(path)
    assert result.info == info
    assert result.lang == ("string", "pt-PT")
    assert [text for text in (*ONLY_IN_THE_WHOLE, b"pypdf")
            if text not in result.raw] == [MODIFIED, b"pypdf"]


# ── running the tools ────────────────────────────────────────────────────

def _open(env, tool, src):
    page = env.make(SPECS[tool])
    page.drop_in.set_path(src)
    return page


def _extract(env, src, pages):
    page = _open(env, "extract", src)
    page.edit_pages.setText(pages)
    page._run()
    return page.drop_out.path()


def _split(env, src, rows):
    """``rows`` are (first page, last page, name)."""
    page = _open(env, "split", src)
    while page.table.rowCount() < len(rows):
        page._add_row()
    for row, (first, last, name) in enumerate(rows):
        page.table.cellWidget(row, 0).setValue(first)
        page.table.cellWidget(row, 1).setValue(last)
        page.table.item(row, 2).setText(name)
    page._run()
    return [os.path.join(page.drop_out.path(), name) for *_, name in rows]


def _last_page_first(page):
    page.lst.setCurrentRow(page.lst.count() - 1)
    while page.lst.currentRow() > 0:
        page._up()


def _remove(page, number):
    page.lst.setCurrentRow(number - 1)
    page._del()


def _reorder(env, src):
    page = _open(env, "reorder", src)
    _last_page_first(page)
    page._run()
    return page.drop_out.path()


# Each tool that takes one PDF, on one of two pages: the files it saves, and
# what they are.
each_tool = pytest.mark.parametrize("run, whole", [
    (lambda env, src: [_extract(env, src, "2")], False),
    (lambda env, src: _split(env, src, [(1, 1, "a.pdf"), (2, 2, "b.pdf")]),
     False),
    (lambda env, src: [_reorder(env, src)], True),
], ids=["extract", "split", "reorder"])


# The arguments of _pdf for an original, and what its Info gives.
missing_or_damaged = pytest.mark.parametrize("original, kept", [
    ({"info": None}, {}),
    ({"info": b"/Title(t)"}, {"Title": ("string", "t")}),
    ({"info": b"[1 2]"}, {}),
    ({"info": _own_length(INFO, b"/Title(t)")}, {}),
    ({"info": b"/Title 8 0 R/Author(Ana)",
      "extra": [_own_length(FIRST_EXTRA)]}, {"Author": ("string", "Ana")}),
], ids=["no Info", "no producer", "Info of the wrong type",
        "Info over a pypdf limit", "damaged title"])


# ── what each tool saves ─────────────────────────────────────────────────

@pytest.mark.parametrize("pages, numbers", [
    ("2", [2]), ("1, 3", [1, 3]), ("1-3", [1, 2, 3])],
    ids=["one page", "some pages", "every page"])
def test_extract_saves_a_part_even_with_every_page(
        env, tmp_path, pages, numbers):
    src = _original(tmp_path / "relatório ç.pdf")
    _assert_part(_extract(env, src, pages), numbers)


def test_every_file_split_saves_is_a_part(env, tmp_path):
    src = _original(tmp_path / "relatório ç.pdf")
    one, two, all_pages = _split(env, src, [
        (1, 1, "one.pdf"), (2, 3, "two.pdf"), (1, 3, "all.pdf")])
    _assert_part(one, [1])
    _assert_part(two, [2, 3])
    _assert_part(all_pages, [1, 2, 3])
    assert env.warnings == []


def test_split_still_reports_a_bad_row_and_saves_the_others(env, tmp_path):
    src = _original(tmp_path / "original.pdf")
    before = Path(src).read_bytes()
    first, missing, _src, last = _split(env, src, [
        (1, 1, "first.pdf"), (2, 9, "missing.pdf"),
        (2, 2, "original.pdf"), (3, 3, "last.pdf")])
    _assert_part(first, [1])
    _assert_part(last, [3])
    assert not os.path.exists(missing)
    assert Path(src).read_bytes() == before
    ((_title, text),) = env.warnings
    assert t("tool.split.row_invalid", r=2, start=2, end=9) in text
    assert t("tool.split.row_invalid", r=3, start=2, end=2) in text
    assert t("tool.err.same_source_output") in text


def test_reorder_with_every_page_saves_the_whole_document(env, tmp_path):
    src = _original(tmp_path / "relatório ç.pdf")
    _assert_whole(_reorder(env, src), [3, 1, 2])


def test_reorder_with_a_page_removed_saves_a_part(env, tmp_path):
    page = _open(env, "reorder", _original(tmp_path / "relatório ç.pdf"))
    _remove(page, 2)
    page._run()
    _assert_part(page.drop_out.path(), [1, 3])


# ── Reorder on a file that changed after its list was filled ─────────────

FINAL = FULL.replace(b"(Annual report)", b"(Final report)")
FINAL_TITLE = {"Title": ("string", "Final report")}


def test_reorder_saves_a_part_if_the_file_gained_a_page(env, tmp_path):
    src = _original(tmp_path / "relatório ç.pdf", pages=2)
    page = _open(env, "reorder", src)
    _original(src, pages=3)
    page._run()
    _assert_part(page.drop_out.path(), [1, 2])


def test_reorder_saves_the_whole_document_if_the_file_lost_the_removed_page(
        env, tmp_path):
    src = _original(tmp_path / "relatório ç.pdf", pages=3)
    page = _open(env, "reorder", src)
    _remove(page, 3)
    _original(src, pages=2, info=FINAL)
    page._run()
    _assert_whole(page.drop_out.path(), [1, 2], {**WHOLE, **FINAL_TITLE})


# ── other originals ──────────────────────────────────────────────────────

@each_tool
def test_a_locked_original(env, tmp_path, monkeypatch, run, whole):
    password = secrets.token_hex(8)
    src = _original(tmp_path / "relatório ç.pdf", pages=2, password=password)
    asked = []
    monkeypatch.setattr(
        "app.utils.prompt_pdf_password",
        lambda path, _parent: asked.append(path) or (True, password))
    for path in run(env, src):
        result = _read_back(path)
        assert result.info == (WHOLE if whole else PART)
        assert result.lang == ("string", "pt-PT")
    assert len(asked) == 1


@each_tool
@missing_or_damaged
def test_a_missing_or_damaged_info_does_not_prevent_the_save(
        env, tmp_path, run, whole, original, kept):
    src = tmp_path / "estragado ç.pdf"
    src.write_bytes(_pdf(**original))
    dates = {} if whole else {"CreationDate": SAVED}
    for path in run(env, str(src)):
        result = _read_back(path)
        assert result.info == {**kept, **dates, "ModDate": SAVED}
        assert "Lang" not in result.catalog
        assert b"pypdf" not in result.raw
    assert env.warnings == []


# ── one tool after another ───────────────────────────────────────────────

def test_reorder_on_the_result_of_extract_keeps_what_that_result_says(
        env, tmp_path, monkeypatch):
    """In the compact mode of a tool opened on the viewer's PDF, where each
    one saves to a temp file and hands it over."""
    done = []
    extract, reorder = env.make(SPECS["extract"]), env.make(SPECS["reorder"])
    for number, page in enumerate((extract, reorder)):
        page._pipeline_tmp_dir = str(tmp_path / f"pipeline {number}")
        os.mkdir(page._pipeline_tmp_dir)
        page.pipeline_done.connect(done.append)

    extract.set_compact_mode(True, _original(tmp_path / "relatório ç.pdf"))
    extract.edit_pages.setText("2-3")
    extract._run()
    monkeypatch.setattr(metadata, "_now", lambda: NOW + timedelta(days=1))
    reorder.set_compact_mode(True, done[0])
    _last_page_first(reorder)
    reorder._run()

    extracted, reordered = done
    _assert_part(extracted, [2, 3])
    assert _numbers(reordered) == [3, 2]
    assert _read_back(reordered).info == {
        **PART, "ModDate": ("string", "D:20261225153005+01'00'")}


# ── Merge ────────────────────────────────────────────────────────────────

# What a merge says whatever its originals do.
NEW = {"Producer": ("string", "PDFApps"), "CreationDate": SAVED,
       "ModDate": SAVED}
MERGE = characterization._spec("merge", TabJuntar, None)


def _originals(tmp_path, *changes):
    """An :func:`_original` for each of ``changes``, its other arguments. The
    first has two pages, the second three, and so on."""
    return [_original(tmp_path / f"parte {number} ç.pdf", number, **change)
            for number, change in enumerate(changes, 2)]


def _merge(env, paths):
    page = env.make(MERGE)
    page._on_drop(paths)
    page.drop_out.set_path(str(env.tmp / "junção ç.pdf"))
    page._run()
    return page.drop_out.path()


def _assert_merged(path, numbers, shared, lang=("string", "pt-PT")):
    """``shared`` are the fields of FULL the result keeps."""
    assert _numbers(path) == numbers
    result = _read_back(path)
    assert result.info == {**{key: DESCRIPTION[key] for key in shared}, **NEW}
    assert result.lang == lang
    assert [text for text in (*ONLY_IN_THE_WHOLE, b"LibreOffice", b"pypdf")
            if text in result.raw] == []


def test_merge_keeps_what_every_original_says(env, tmp_path):
    paths = _originals(tmp_path, {}, {}, {})
    before = [Path(path).read_bytes() for path in paths]
    out = _merge(env, paths)
    _assert_merged(out, [1, 2, 1, 2, 3, 1, 2, 3, 4], DESCRIPTION)
    assert [Path(path).read_bytes() for path in paths] == before
    ((_title, text),) = env.infos
    assert text == t("tool.merge.done", path=out)


@pytest.mark.parametrize("odd", [0, 1, 2], ids=["first", "middle", "last"])
@pytest.mark.parametrize("change, lost", [
    ({"info": FINAL}, {"Title"}),
    ({"info": FULL.replace(b"/Author(Ana)", b"")}, {"Author"}),
    ({"info": None}, set(DESCRIPTION)),
    ({"catalog": b"/Lang(en)"}, {"Lang"}),
    ({"catalog": b""}, {"Lang"}),
], ids=["other title", "no author", "no Info", "other language",
        "no language"])
def test_merge_leaves_out_only_what_one_original_does_not_share(
        env, tmp_path, change, lost, odd):
    changes = [{}, {}, {}]
    changes[odd] = change
    out = _merge(env, _originals(tmp_path, *changes))
    _assert_merged(out, [1, 2, 1, 2, 3, 1, 2, 3, 4], DESCRIPTION.keys() - lost,
                   ("null", "null") if "Lang" in lost else ("string", "pt-PT"))


def test_merge_of_a_pdf_with_itself(env, tmp_path):
    src = _original(tmp_path / "relatório ç.pdf", pages=2)
    _assert_merged(_merge(env, [src, src]), [1, 2, 1, 2], DESCRIPTION)


@pytest.mark.parametrize("locked", [{0}, {1}, {0, 1}],
                         ids=["first", "last", "both"])
def test_merge_reads_a_locked_original_with_its_own_password(
        env, tmp_path, monkeypatch, locked):
    passwords = [secrets.token_hex(8) if index in locked else ""
                 for index in range(2)]
    paths = _originals(tmp_path, *({"password": p} for p in passwords))
    asked = []
    monkeypatch.setattr(
        "app.utils.prompt_pdf_password",
        lambda path, _parent: asked.append(path) or (
            True, passwords[paths.index(path)]))
    _assert_merged(_merge(env, paths), [1, 2, 1, 2, 3], DESCRIPTION)
    assert asked == [paths[index] for index in sorted(locked)]


def test_merge_reads_an_original_that_only_restricts_its_use(env, tmp_path):
    """Encrypted, but it opens without a password: nothing is asked."""
    paths = _originals(tmp_path, {"owner": env.owner_pw}, {})
    with pymupdf.open(paths[0]) as doc:
        assert doc.metadata["encryption"] and not doc.needs_pass
    _assert_merged(_merge(env, paths), [1, 2, 1, 2, 3], DESCRIPTION)


@pytest.mark.parametrize("first", [True, False],
                         ids=["damaged first", "damaged last"])
@pytest.mark.parametrize("damage, shared", [
    ({"info": b"[1 2]"}, []),
    ({"info": _own_length(INFO, FULL)}, []),
    ({"info": FULL.replace(b"(Annual report)", b" %d 0 R" % FIRST_EXTRA),
      "extra": [_own_length(FIRST_EXTRA)]},
     ["Author", "Subject", "Keywords"]),
], ids=["Info of the wrong type", "Info over a pypdf limit",
        "damaged title"])
def test_merge_with_a_damaged_info_saves_every_page(
        env, tmp_path, damage, shared, first):
    damaged = tmp_path / "estragado ç.pdf"
    damaged.write_bytes(_pdf(**damage, catalog=PORTUGUESE))
    good = _original(tmp_path / "relatório ç.pdf", pages=3)
    if first:
        paths, numbers = [str(damaged), good], [0, 0, 1, 2, 3]
    else:
        paths, numbers = [good, str(damaged)], [1, 2, 3, 0, 0]
    _assert_merged(_merge(env, paths), numbers, shared)
    assert env.warnings == []


# ── one PDF after another on the same panel ──────────────────────────────

# The second PDF: other values, a key of its own and no language.
SECOND = b"/Title(Minutes)/Author(Rui)/Producer(Word)/Room(B12)"
MINUTES = {"Title": ("string", "Minutes"), "Author": ("string", "Rui"),
           "Producer": ("string", "Word"), "ModDate": SAVED}
# What each decision makes of FULL, and of SECOND.
AS_WHOLE = WHOLE, {**MINUTES, "Room": ("string", "B12")}
AS_PART = PART, {**MINUTES, "CreationDate": SAVED}
AS_MERGED = {**DESCRIPTION, **NEW}, {**MINUTES, **NEW}


def _restricted(path, **original):
    """An :func:`_original` with a protection to remove, that opens without a
    password."""
    return _original(path, owner=secrets.token_hex(8), **original)


def _form(path, **original):
    """An :func:`_original` with a field to fill in."""
    src = _original(path, **original)
    with pymupdf.open(src) as doc:
        add_text_field(doc)
        doc.saveIncr()
    return src


def _load(page, path, _qtbot):
    page.drop_in.set_path(path)


def _load_merge(page, path, _qtbot):
    page._clear_all()
    page._on_drop([path, path])
    page.drop_out.set_path(str(Path(path).with_name("junção ç.pdf")))


def _load_form(editor, path, qtbot):
    # The editor reads the fields from a timer, after it shows the pages.
    with qtbot.waitSignal(editor._form_table.model().rowsInserted):
        editor._drop_in.set_path(path)
    # On the output of the PDF before, it would ask where to save this one.
    editor._drop_out.set_path(path.replace(".pdf", "_edited.pdf"))


def _choose_unprotect(page, _env):
    page.cmb_mode.setCurrentIndex(characterization._DECRYPT)


def _choose_forms(editor, _env):
    editor._mode_btns[_MODE_FORMS].click()


def _choose_ocr_to_pdf(page, env):
    """OCR's other format. What Tesseract makes of a page is a PDF with no
    Info: what it says is in ``test_ocr_metadata``."""
    page.cmb_fmt.setCurrentIndex(0)
    env.monkeypatch.setattr(sys.modules["pytesseract"], "image_to_pdf_or_hocr",
                            lambda *_args, **_kwargs: _pdf(), raising=False)


def _changed_spec(tool, **changes):
    """How ``test_overwrite_characterization`` drives ``tool``, but for
    ``changes``."""
    return SimpleNamespace(**{**vars(SPECS[tool]), **changes})


NOTHING = characterization._no_setup


@pytest.mark.parametrize("spec, original, load, infos", [
    (SPECS["extract"], _original, _load, AS_PART),
    (SPECS["split"], _original, _load, AS_PART),
    (SPECS["reorder"], _original, _load, AS_WHOLE),
    (MERGE, _original, _load_merge, AS_MERGED),
    (SPECS["watermark"], _original, _load, AS_WHOLE),
    (SPECS["encrypt"], _original, _load, AS_WHOLE),
    (_changed_spec("encrypt", before_load=_choose_unprotect,
                   before_run=NOTHING), _restricted, _load, AS_WHOLE),
    (SPECS["nup"], _original, _load, AS_WHOLE),
    (_changed_spec("ocr", before_load=_choose_ocr_to_pdf),
     _original, _load, AS_WHOLE),
    (_changed_spec("editor", before_load=_choose_forms, before_run=NOTHING),
     _form, _load_form, AS_WHOLE),
], ids=["extract", "split", "reorder", "merge", "watermark", "protect",
        "unprotect", "nup", "ocr", "forms"])
def test_the_second_pdf_on_a_panel_gets_nothing_from_the_first(
        env, qtbot, tmp_path, spec, original, load, infos):
    """A panel lives as long as the window, and what it kept of one PDF would
    go, without a warning, into the next. Not as in the app: what runs in the
    background there runs here on the thread of the test."""
    page = env.make(spec)
    button = page._action_bar.findChild(QPushButton, "btn_primary")

    def save(path):
        load(page, path, qtbot)
        spec.before_run(page, env)
        button.click()
        return _read_back(spec.produced(characterization._out(page, spec)))

    first = save(original(tmp_path / "um ç.pdf"))
    second = save(original(tmp_path / "dois ç.pdf", info=SECOND, catalog=b""))
    assert (first.info, second.info) == infos
    assert first.lang == ("string", "pt-PT")
    assert "Lang" not in second.catalog
