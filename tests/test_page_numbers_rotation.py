"""Page numbers on rotated pages (PR-SEC1, R4).

The tool works in the visible space: it looks for old numbers in the band
at the visible edge, removes each with the tight band of its line
(strictly, verified, under the app's white box, so the line above stays),
writes the new number upright at the visible position, and checks the
written file before it replaces anything. ``/UserUnit`` other than 1 is
refused. A number PyMuPDF 1.28.2 would move instead of removing (#5152)
is replaced once its quote operator is rewritten (R5a). One whose removal
the checks refuse is refused with the tool's own message.
"""

import os

import pymupdf
import pytest
from _redaction_fixtures import (
    INLINE_IMAGE,
    QUOTES_MOVE,
    first_page_as_read,
    inherit_rotate,
    inherited_rotate_doc,
    own_rotate,
    stream_doc,
)
from PySide6.QtWidgets import QMessageBox

from app import redaction
from app.i18n import t
from app.page_geometry import (
    PageGeometry,
    UnsupportedPageGeometry,
    UserUnitUnsupported,
)
from app.page_write import insert_text_visible
from app.quote_rewrite import NONE, QuoteRewrite
from app.redaction import RedactionRecord, snapshot_chars
from app.tools import _page_numbers_core as core
from app.tools._page_numbers_core import (
    PageNumberReplaceUnverified,
    band_height,
    find_numbers,
    label_point,
    number_pages,
    verify_numbers,
)

GEOMS_UU1 = [(rot, crop) for rot in (0, 90, 180, 270) for crop in (False, True)]
SIZE = 10


def _gid(geometry):
    rot, crop = geometry
    return f"rot{rot}-{'crop' if crop else 'full'}"


def _visible_size(page):
    return page.rect.width, page.rect.height


def numbered_doc(rotation=0, crop=False, *, top=False, number="7",
                 draft=True, unit=1):
    """A 600 x 800 page shown at ``rotation``, with an old ``number`` (if
    any) at the visible bottom (or top) centre, upright, and "Draft" one
    tight line above it (below it at the top). ``unit`` is set last."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((150, 300), "Body text", fontsize=14)
    if crop:
        page.set_cropbox(pymupdf.Rect(100, 100, 500, 700))
    if rotation:
        page.set_rotation(rotation)
    geom = PageGeometry.from_page(page)
    width, height = _visible_size(page)
    num_y, draft_y = (25, 36) if top else (height - 19, height - 30)
    if number:
        insert_text_visible(page, geom, (width / 2 - 3, num_y), number,
                            fontsize=SIZE, fontname="helv")
    if draft:
        insert_text_visible(page, geom, (width / 2 - 15, draft_y), "Draft",
                            fontsize=SIZE, fontname="helv")
    if unit != 1:
        doc.xref_set_key(page.xref, "UserUnit", str(unit))
    return doc


def _visible_spans(page):
    """(text, visible bbox, visible direction) of every span."""
    geom = PageGeometry.from_page(page)
    out = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            direction = geom.dir_to_visible(line["dir"])
            for span in line["spans"]:
                out.append((span["text"].strip(),
                            geom.rect_to_visible(span["bbox"]), direction))
    return out


def _only(spans, text):
    found = [s for s in spans if s[0] == text]
    assert len(found) == 1, (text, spans)
    return found[0]


# ── finding the old numbers ──────────────────────────────────────────────

@pytest.mark.parametrize("top", [False, True], ids=["bottom", "top"])
@pytest.mark.parametrize("geometry", GEOMS_UU1, ids=_gid)
def test_the_search_finds_the_number_at_the_visible_edge(geometry, top):
    page = numbered_doc(*geometry, top=top)[0]
    bands = find_numbers(page, top=top, band_h=band_height(SIZE))
    assert len(bands) == 1
    geom = PageGeometry.from_page(page)
    band = geom.rect_to_visible(bands[0])
    number = _only(_visible_spans(page), "7")[1]
    # the band is the number's line, tight: inside its box, about one size
    assert number[0] - 0.01 <= band[0] and band[2] <= number[2] + 0.01
    assert band[3] - band[1] == pytest.approx(SIZE, abs=0.01)
    # the other edge holds no number
    assert find_numbers(page, top=not top, band_h=band_height(SIZE)) == []


def test_text_that_is_not_horizontal_is_not_a_number():
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((300, 790), "12", fontsize=SIZE, rotate=90)
    assert find_numbers(page, top=False, band_h=band_height(SIZE)) == []


def test_a_page_with_its_own_unit_is_refused():
    page = numbered_doc(unit=2)[0]
    with pytest.raises(UserUnitUnsupported) as info:
        find_numbers(page, top=False, band_h=band_height(SIZE))
    assert info.value.page_index == 0


def test_a_rotation_it_cannot_read_is_refused():
    doc = numbered_doc()
    doc.xref_set_key(doc[0].xref, "Rotate", "45")
    with pytest.raises(UnsupportedPageGeometry):
        find_numbers(doc[0], top=False, band_h=band_height(SIZE))


# ── replacing and writing ────────────────────────────────────────────────

@pytest.mark.parametrize("geometry", GEOMS_UU1, ids=_gid)
def test_replace_takes_the_old_number_and_keeps_the_line_above(
        geometry, tmp_path):
    doc = numbered_doc(*geometry)
    page = doc[0]
    before = _visible_spans(page)
    bands = find_numbers(page, top=False, band_h=band_height(SIZE))
    records = number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                           pos_code="bc", replace=[(0, bands)])
    # one record, with the tight band of the old number and the final
    # snapshot the written file must match
    assert [(r.page_index, r.rects) for r in records] == [(0, tuple(bands))]
    assert records[0].final is not None
    after = _visible_spans(page)
    assert [s for s in after if s[0] == "7"] == []
    draft_before, draft_after = _only(before, "Draft"), _only(after, "Draft")
    assert draft_after[1] == pytest.approx(draft_before[1], abs=0.5)
    _only(after, "Body text")
    # the new number: upright, at the visible bottom centre
    _text, box, direction = _only(after, "1")
    width, height = _visible_size(page)
    assert direction == pytest.approx((1.0, 0.0), abs=1e-3)
    assert box[0] == pytest.approx((width - 0.5 * SIZE) / 2, abs=1.0)
    assert height - band_height(SIZE) <= box[1] < box[3] <= height
    assert page.rotation == geometry[0]
    # the written file matches the page with its new number (M-5)
    path = tmp_path / "numerado ç.pdf"
    doc.save(path, garbage=4, deflate=True)
    doc.close()
    verify_numbers(path, records)
    with pymupdf.open(path) as out:
        words = out[0].get_text().split()
    assert "7" not in words and "Draft" in words and "1" in words


@pytest.mark.parametrize("pos_code", ["tl", "tc", "tr", "bl", "bc", "br"])
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_the_number_lands_where_it_is_asked_as_shown(rotation, pos_code):
    doc = numbered_doc(rotation, True, draft=False, number=None)
    page = doc[0]
    number_pages(doc, pages=[0], labels=["12"], font_size=SIZE,
                 pos_code=pos_code)
    _text, box, direction = _only(_visible_spans(page), "12")
    geom = PageGeometry.from_page(page)
    x, y = label_point(geom, "12", SIZE, pos_code)
    assert direction == pytest.approx((1.0, 0.0), abs=1e-3)
    assert box[0] == pytest.approx(x, abs=0.5)
    assert box[1] < y < box[3], "the baseline is inside the text's box"


def test_label_point_is_the_old_arithmetic():
    geom = PageGeometry(0, 600.0, 800.0, 1.0)
    assert label_point(geom, "Page 3", 12, "bc") == (
        (600 - 6 * 12 * 0.5) / 2, 800 - 20 + 12 * 0.3)
    assert label_point(geom, "3", 30, "tl") == (38, 38)
    assert label_point(geom, "33", 10, "tr") == (600 - 18 - 10, 18)
    rotated = PageGeometry(90, 600.0, 800.0, 1.0)
    assert label_point(rotated, "3", 10, "br") == (800 - 18 - 5,
                                                    600 - 18 + 3)


def test_writing_is_refused_where_the_unit_is_not_1():
    doc = numbered_doc(unit=2)
    with pytest.raises(UserUnitUnsupported):
        number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                     pos_code="bc")


def test_an_inherited_rotation_stays_inherited():
    doc, pages_xref = inherited_rotate_doc("90")
    page = doc[0]
    number_pages(doc, pages=[0], labels=["1"], font_size=SIZE, pos_code="bc")
    assert not own_rotate(doc)
    assert doc.xref_get_key(pages_xref, "Rotate") == ("int", "90")
    _text, _box, direction = _only(_visible_spans(page), "1")
    assert direction == pytest.approx((1.0, 0.0), abs=1e-3)


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_a_replaced_number_leaves_an_inherited_rotation_in_the_file(
        rotation, tmp_path, qapp):
    doc, _pages = inherit_rotate(numbered_doc(rotation), str(rotation))
    data = doc.tobytes()
    before = first_page_as_read(data)
    assert before[:2] == (False, rotation)
    # as the tool: the look for old numbers has a document of its own
    with pymupdf.open("pdf", data) as looked:
        bands = find_numbers(looked[0], top=False, band_h=band_height(SIZE))
    assert len(bands) == 1
    records = number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                           pos_code="bc", replace=[(0, bands)])
    path = tmp_path / "numerado ç.pdf"
    doc.save(path, garbage=4, deflate=True)
    verify_numbers(path, records)
    assert first_page_as_read(path.read_bytes()) == before


def test_the_raw_rotate_comes_back_whatever_a_step_does(monkeypatch):
    """Held by ``preserve_rotate_keys`` around the whole run, not by each
    step: a removal that writes ``/Rotate`` (a stand-in for
    ``redact_areas`` that does) leaves an inherited rotation inherited."""
    doc, pages_xref = inherited_rotate_doc("90")
    page = doc[0]

    def rotating_removal(pg, rects, **kwargs):
        pg.set_rotation(0)
        return RedactionRecord(pg.number, tuple(rects))

    monkeypatch.setattr(core, "redact_areas", rotating_removal)
    number_pages(doc, pages=[0], labels=["1"], font_size=SIZE, pos_code="bc",
                 replace=[(0, [(10, 10, 20, 20)])])
    assert not own_rotate(doc)
    assert doc.xref_get_key(pages_xref, "Rotate") == ("int", "90")
    assert page.rotation == 90


def test_the_removal_is_strict_under_the_apps_white_box(monkeypatch):
    calls = []
    real = core.redact_areas

    def spy(page, rects, **kwargs):
        calls.append(kwargs)
        return real(page, rects, **kwargs)

    monkeypatch.setattr(core, "redact_areas", spy)
    doc = numbered_doc(90, True)
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                 pos_code="bc", replace=[(0, bands)])
    assert calls == [{"fill": (1, 1, 1), "strict": True}]


# ── what cannot be replaced safely ───────────────────────────────────────

# The number drawn by a quote operator after a Td, one tight line under
# "Draft": PyMuPDF 1.28.2 rewrites the Td as TD and the number moves
# instead of leaving (#5152), unless app.quote_rewrite rewrote the quote
# operator first.
_BODY = b"BT /helv 14 Tf 150 400 Td (Body text) Tj ET"
PN_QUOTE = b"BT /helv 10 Tf 290 70 Td 11 TL (Draft) Tj 0 -30 Td (7) ' ET " + _BODY
PN_QUOTES = {
    "quote": PN_QUOTE,
    "dquote": (b"BT /helv 10 Tf 290 70 Td 11 TL (Draft) Tj 0 -30 Td "
               b"2 1 (7) \" ET " + _BODY),
    "quote_tm": (b"BT /helv 10 Tf 11 TL 1 0 0 1 290 70 Tm (Draft) Tj "
                 b"1 0 0 1 290 40 Tm (7) ' ET " + _BODY),
    "quote_big_td": (b"BT /helv 10 Tf 290 140 Td 11 TL (Draft) Tj 0 -100 Td "
                     b"(7) ' ET " + _BODY),
}
# The same lines drawn with Tj only: replaced cleanly.
PN_TJ_TIGHT = (b"BT /helv 10 Tf 290 41 Td (Draft) Tj ET "
               b"BT /helv 10 Tf 297 30 Td (7) Tj ET "
               b"BT /helv 14 Tf 150 400 Td (Body text) Tj ET")
# The /Alt of the body still says the number once it is removed: refused
# by a check of the app (V6), whatever the library does.
PN_REFUSED = (b"BT /helv 10 Tf 290 41 Td (Draft) Tj ET "
              b"BT /helv 10 Tf 292 30 Td (107) Tj ET "
              b"/Figure <</Alt (107)>> BDC " + _BODY + b" EMC")


def _no_rewrite(page, view, **kwargs):
    return QuoteRewrite(NONE)


def _glyphs_but(page, text):
    snap = snapshot_chars(page)
    return [(c, snap.origin(i), snap.bbox(i))
            for i, c in enumerate(snap.chars) if c not in text]


@pytest.mark.parametrize("name", sorted(PN_QUOTES))
def test_a_number_drawn_by_a_quote_operator_is_replaced(name):
    doc = stream_doc(PN_QUOTES[name])
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    assert len(bands) == 1
    kept = _glyphs_but(doc[0], "7")
    number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                 pos_code="bc", replace=[(0, bands)])
    words = doc[0].get_text().split()
    assert "7" not in words and "Draft" in words and "1" in words
    assert _glyphs_but(doc[0], "1") == kept, "the other lines did not move"


@pytest.mark.parametrize("name", [*sorted(PN_QUOTES), "inline image"])
def test_without_the_rewrite_a_number_the_library_moves_is_refused(
        name, monkeypatch):
    # the control: these pages are the ones #5152 hits, on 1.28.2. The
    # rewrite is off, or on and leaves the page alone (an inline image).
    # Where the library moves nothing the number is replaced.
    if name == "inline image":
        doc = stream_doc(INLINE_IMAGE + PN_QUOTE)
    else:
        doc = stream_doc(PN_QUOTES[name])
        monkeypatch.setattr(redaction, "normalize_quote_operators", _no_rewrite)
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    assert len(bands) == 1
    kept = _glyphs_but(doc[0], "7")

    def replace():
        number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                     pos_code="bc", replace=[(0, bands)])

    if QUOTES_MOVE:
        with pytest.raises(PageNumberReplaceUnverified) as info:
            replace()
        assert "V2" in info.value.checks
    else:
        replace()
        assert "7" not in doc[0].get_text().split()
        assert _glyphs_but(doc[0], "1") == kept, "the other lines did not move"


def test_a_number_the_checks_refuse_is_refused_with_the_tools_text():
    doc = stream_doc(PN_REFUSED)
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    assert len(bands) == 1
    with pytest.raises(PageNumberReplaceUnverified) as info:
        number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                     pos_code="bc", replace=[(0, bands)])
    assert info.value.page_index == 0
    assert info.value.message_key == "tool.page_numbers.err.replace_unverified"
    assert isinstance(info.value.__cause__, core.RedactionVerificationError)


def test_a_number_drawn_with_tj_close_under_a_line_is_replaced():
    doc = stream_doc(PN_TJ_TIGHT)
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    records = number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                           pos_code="bc", replace=[(0, bands)])
    words = doc[0].get_text().split()
    assert "7" not in words and "Draft" in words and "1" in words
    assert [(r.page_index, r.rects) for r in records] == [(0, tuple(bands))]


def test_a_line_right_under_a_number_at_the_top_is_refused_not_deleted():
    """The tight band reaches 0.22 of the size under the baseline; a line
    1.1 sizes below has the top of its glyphs in it, and MuPDF would take
    it too. The strict check refuses instead (the old code took the whole
    span box and deleted that line without a word)."""
    doc = numbered_doc(top=True)
    bands = find_numbers(doc[0], top=True, band_h=band_height(SIZE))
    assert len(bands) == 1
    with pytest.raises(PageNumberReplaceUnverified) as info:
        number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                     pos_code="tc", replace=[(0, bands)])
    assert "V4" in info.value.checks


def test_a_file_without_the_replacement_is_refused_with_the_tools_text(
        tmp_path):
    doc = numbered_doc()
    original = doc.tobytes()
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    records = number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                           pos_code="bc", replace=[(0, bands)])
    path = tmp_path / "out.pdf"
    path.write_bytes(original)
    with pytest.raises(PageNumberReplaceUnverified) as info:
        verify_numbers(path, records)
    assert info.value.checks == ("saved",)


def test_cancel_before_anything_leaves_the_page_alone():
    doc = numbered_doc(90, True)
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    before = _visible_spans(doc[0])
    result = number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                          pos_code="bc", replace=[(0, bands)],
                          should_cancel=lambda: True)
    assert result is None
    assert _visible_spans(doc[0]) == before


def test_a_final_snapshot_that_fails_is_the_tools_refusal(monkeypatch):
    def failing(doc, records):
        raise core.RedactionVerificationError(0, ("final",))

    monkeypatch.setattr(core, "take_final_snapshots", failing)
    doc = numbered_doc(90, True)
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    with pytest.raises(PageNumberReplaceUnverified) as info:
        number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                     pos_code="bc", replace=[(0, bands)])
    assert info.value.checks == ("final",) and info.value.page_index == 0


def test_cancel_stops_before_the_next_page():
    doc = pymupdf.open()
    for _ in range(3):
        doc.new_page(width=300, height=400)
    asked, reported = [], []

    def should_cancel():
        asked.append(1)
        return len(asked) > 2

    result = number_pages(doc, pages=[0, 1, 2], labels=["1", "2", "3"],
                          font_size=SIZE, pos_code="bc",
                          report=lambda done, label: reported.append((done, label)),
                          should_cancel=should_cancel)
    assert result is None
    assert reported == [(1, None), (2, None)]
    assert "3" not in doc[2].get_text()


# ── through the tab ──────────────────────────────────────────────────────

class _FakeWorker:
    def __init__(self, cancelled=False):
        self.emitted = []
        self.cancelled = cancelled
        worker = self

        class _Signal:
            def emit(self, *args):
                worker.emitted.append(args)

        self.progress = _Signal()

    def is_cancelled(self):
        return self.cancelled


@pytest.fixture
def tool(qapp, tmp_path, monkeypatch):
    from app.tools.page_numbers import TabPageNumbers

    folder = tmp_path / "pasta ç"
    folder.mkdir()
    shown = {"boxes": [], "asked": [],
             "answer": QMessageBox.StandardButton.Yes}

    def _exec(box):
        shown["boxes"].append((box.icon(), box.text()))
        return 0

    def _question(*args, **kwargs):
        shown["asked"].append(args[2])
        return shown["answer"]

    monkeypatch.setattr(QMessageBox, "exec", _exec)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(_question))
    page = TabPageNumbers(lambda *a, **k: None)
    captured = {}

    def _fake_bg(do_work, *args, **kwargs):
        captured["do_work"] = do_work

    page._run_background = _fake_bg
    yield page, folder, shown, captured
    page.deleteLater()
    qapp.processEvents()


def _run_tool(page, src, out, captured):
    page.drop_in.set_path(str(src))
    page.drop_out.set_path(str(out))
    page._run()
    return captured.get("do_work")


def test_the_tab_replaces_on_a_rotated_page_and_checks_the_file(
        tool, monkeypatch):
    from app.tools import page_numbers as tab_mod

    page, folder, shown, captured = tool
    src = folder / "entrada ç.pdf"
    numbered_doc(90, True).save(src)
    out = folder / "saída ç.pdf"
    checked = []
    real_verify = tab_mod.verify_numbers

    def spy(path, records, **kwargs):
        checked.append((path, len(records), kwargs))
        return real_verify(path, records, **kwargs)

    monkeypatch.setattr(tab_mod, "verify_numbers", spy)
    do_work = _run_tool(page, src, out, captured)
    assert len(shown["asked"]) == 1
    worker = _FakeWorker()
    assert do_work(worker) == str(out)
    assert len(checked) == 1 and checked[0][1] == 1
    assert checked[0][0] != str(out) and checked[0][2] == {"password": None}
    assert worker.emitted == [
        (1, t("progress.page_numbers.page", current=1, total=1))]
    with pymupdf.open(out) as doc:
        spans = _visible_spans(doc[0])
        assert doc[0].rotation == 90
    assert [s for s in spans if s[0] == "7"] == []
    _only(spans, "Draft")
    assert _only(spans, "1")[2] == pytest.approx((1.0, 0.0), abs=1e-3)


def test_the_tab_refuses_and_writes_nothing(tool):
    page, folder, _shown, captured = tool
    src = folder / "entrada ç.pdf"
    stream_doc(PN_REFUSED).save(src)
    out = folder / "saída ç.pdf"
    out.write_bytes(b"%PDF-1.7 previous\n")
    listing = sorted(p.name for p in folder.iterdir())
    do_work = _run_tool(page, src, out, captured)
    with pytest.raises(PageNumberReplaceUnverified):
        do_work(_FakeWorker())
    assert out.read_bytes() == b"%PDF-1.7 previous\n"
    assert sorted(p.name for p in folder.iterdir()) == listing


def test_the_tab_refuses_a_page_with_its_own_unit_before_asking(tool):
    page, folder, shown, captured = tool
    src = folder / "entrada ç.pdf"
    numbered_doc(unit=2).save(src)
    do_work = _run_tool(page, src, folder / "saída ç.pdf", captured)
    assert do_work is None and shown["asked"] == []
    assert shown["boxes"] == [(QMessageBox.Icon.Warning,
                               t("tool.err.user_unit_unsupported", page=1))]


def test_without_old_numbers_the_file_is_not_checked(tool):
    page, folder, shown, captured = tool
    src = folder / "entrada ç.pdf"
    doc = pymupdf.open()
    doc.new_page(width=600, height=800).insert_text((72, 72), "Hello")
    doc.save(src)
    out = folder / "saída ç.pdf"
    seen = []
    real_write = page._atomic_pdf_write

    def spy(doc, dst, **kwargs):
        seen.append(kwargs.get("verify"))
        return real_write(doc, dst, **kwargs)

    page._atomic_pdf_write = spy
    do_work = _run_tool(page, src, out, captured)
    assert shown["asked"] == []
    assert do_work(_FakeWorker()) == str(out)
    assert seen == [None]
    assert os.path.exists(out)


def test_the_pending_labels_are_built_before_the_worker(tool):
    """Two pages from number 5: "5" and "6" (the old in-loop arithmetic)."""
    page, folder, _shown, captured = tool
    src = folder / "entrada ç.pdf"
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page(width=300, height=400)
    doc.save(src)
    page.spin_start_number.setValue(5)
    out = folder / "saída ç.pdf"
    do_work = _run_tool(page, src, out, captured)
    do_work(_FakeWorker())
    with pymupdf.open(out) as result:
        assert [p.get_text().split() for p in result] == [["5"], ["6"]]


def test_answering_no_keeps_the_old_number_and_checks_nothing(tool):
    page, folder, shown, captured = tool
    shown["answer"] = QMessageBox.StandardButton.No
    src = folder / "entrada ç.pdf"
    numbered_doc(90, True).save(src)
    out = folder / "saída ç.pdf"
    seen = []
    real_write = page._atomic_pdf_write

    def spy(doc, dst, **kwargs):
        seen.append(kwargs.get("verify"))
        return real_write(doc, dst, **kwargs)

    page._atomic_pdf_write = spy
    do_work = _run_tool(page, src, out, captured)
    assert len(shown["asked"]) == 1
    assert do_work(_FakeWorker()) == str(out)
    assert seen == [None]
    with pymupdf.open(out) as doc:
        spans = _visible_spans(doc[0])
    _only(spans, "7")
    _only(spans, "1")


def test_the_search_follows_the_position_chosen(tool):
    """Numbers at the top, asked for at the top: found, and asked about."""
    page, folder, shown, captured = tool
    src = folder / "entrada ç.pdf"
    numbered_doc(270, True, top=True, draft=False).save(src)
    page.cmb_position.setCurrentIndex(1)  # top centre
    out = folder / "saída ç.pdf"
    do_work = _run_tool(page, src, out, captured)
    assert len(shown["asked"]) == 1
    assert do_work(_FakeWorker()) == str(out)
    with pymupdf.open(out) as doc:
        spans = _visible_spans(doc[0])
    assert [s for s in spans if s[0] == "7"] == []
    _only(spans, "1")


def test_a_cancelled_run_writes_nothing(tool):
    page, folder, _shown, captured = tool
    src = folder / "entrada ç.pdf"
    numbered_doc(90, True).save(src)
    out = folder / "saída ç.pdf"
    do_work = _run_tool(page, src, out, captured)
    listing = sorted(p.name for p in folder.iterdir())
    assert do_work(_FakeWorker(cancelled=True)) is None
    assert not out.exists()
    assert sorted(p.name for p in folder.iterdir()) == listing


_PASSWORD = "sénha ç 1"


def _encrypted(doc, path):
    doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256,
             user_pw=_PASSWORD, owner_pw=_PASSWORD)
    doc.close()


def test_an_encrypted_file_is_checked_with_its_password(tmp_path):
    doc = numbered_doc(90, True)
    bands = find_numbers(doc[0], top=False, band_h=band_height(SIZE))
    records = number_pages(doc, pages=[0], labels=["1"], font_size=SIZE,
                           pos_code="bc", replace=[(0, bands)])
    path = tmp_path / "cifrado ç.pdf"
    _encrypted(doc, path)
    verify_numbers(path, records, password=_PASSWORD)
    with pytest.raises(PageNumberReplaceUnverified) as info:
        verify_numbers(path, records)
    assert info.value.checks == ("password",)


def test_the_tab_checks_an_encrypted_file_with_its_password(
        tool, monkeypatch):
    """The written file is checked with the password of the input. (The
    tool saves with PyMuPDF's default, which in 1.28.2 writes the copy
    without encryption: measured, not changed here.)"""
    from app.tools import page_numbers as tab_mod

    page, folder, shown, captured = tool
    src = folder / "entrada ç.pdf"
    _encrypted(numbered_doc(90, True), src)
    page._pdf_password = _PASSWORD  # tried silently on load
    out = folder / "saída ç.pdf"
    checked = []
    real_verify = tab_mod.verify_numbers

    def spy(path, records, **kwargs):
        checked.append(kwargs)
        return real_verify(path, records, **kwargs)

    monkeypatch.setattr(tab_mod, "verify_numbers", spy)
    do_work = _run_tool(page, src, out, captured)
    assert page._pdf_password == _PASSWORD
    assert len(shown["asked"]) == 1
    assert do_work(_FakeWorker()) == str(out)
    assert checked == [{"password": _PASSWORD}]
    with pymupdf.open(out) as doc:
        if doc.needs_pass:
            assert doc.authenticate(_PASSWORD)
        spans = _visible_spans(doc[0])
    assert [s for s in spans if s[0] == "7"] == []
    _only(spans, "1")
