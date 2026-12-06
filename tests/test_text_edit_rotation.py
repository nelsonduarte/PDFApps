"""The text edit on rotated pages, R3a part (PR-SEC1).

* The click is converted to the TextPage space before the spans are
  searched, so a click on a span shown on a rotated page finds it; the
  text edit then refuses it with a message (rotated page, ``/UserUnit``
  other than 1, a line whose visible direction is not (1, 0)), before any
  pending edit exists. The save refuses those pages too.
* The old text leaves through a strict, verified redaction with the tight
  band: neighbours stay, no white box, and a removal that cannot be proven
  raises instead of painting over (fail closed).
* The log never holds the text (D10).
"""

import copy
import logging

import pymupdf
import pytest
from _redaction_fixtures import (
    GEOMETRIES,
    QUOTE_UNSURE,
    geometry_doc,
    geometry_id,
    raw_rotate_doc,
    stream_doc,
)

from app.editor import text_reinsert
from app.editor.apply_edits import apply_pending_edits
from app.editor.text_reinsert import (
    _reinsert_edited_text,
    _text_edit_redaction_rect,
    _text_edit_size,
    span_near,
    text_edit_target,
)
from app.page_geometry import (
    PageGeometry,
    PdfSafetyError,
    UnsupportedPageGeometry,
    UserUnitUnsupported,
)
from app.page_write import insert_text_visible
from app.redaction import RedactionVerificationError, tight_text_band


def _span_with(page, needle):
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            for span in line["spans"]:
                if needle in span["text"]:
                    return span
    raise AssertionError(needle)


def _edit_from_span(span, new_text, page_idx=0):
    """As canvas._commit_inline builds it."""
    bb = span["bbox"]
    return {
        "type": "text_edit", "page": page_idx,
        "bbox": list(bb), "old_text": span.get("text", ""),
        "new_text": new_text,
        "size": max(float(span.get("size") or 0), float(bb[3] - bb[1])),
        "font_size": float(span.get("size") or 0),
        "color": span.get("color", 0),
        "font": span.get("font", ""),
        "flags": int(span.get("flags", 0) or 0),
        "ascender": float(span.get("ascender") or 0),
        "descender": float(span.get("descender") or 0),
        "origin": list(span.get("origin", (bb[0], bb[3]))),
    }


def _visible_centre(page, needle):
    geom = PageGeometry.from_page(page)
    x0, y0, x1, y1 = geom.rect_to_visible(tuple(_span_with(page, needle)["bbox"]))
    return pymupdf.Point((x0 + x1) / 2, (y0 + y1) / 2)


# ── the click ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_a_click_on_a_span_finds_it_and_refuses_what_it_cannot_edit(geometry):
    rotation, _crop, unit = geometry
    page = geometry_doc(*geometry)[0]
    span, refused = text_edit_target(page, _visible_centre(page, "SECRET"))
    assert span is not None and "SECRET" in span["text"]
    assert refused is (rotation != 0 or unit != 1)


@pytest.mark.parametrize("geometry", [g for g in GEOMETRIES if g[0]],
                         ids=geometry_id)
def test_the_other_word_is_not_taken_for_the_one_clicked(geometry):
    page = geometry_doc(*geometry)[0]
    span, _refused = text_edit_target(page, _visible_centre(page, "Other"))
    assert span is not None and "Other" in span["text"]


def test_a_click_in_empty_space_finds_nothing_and_refuses_nothing():
    page = geometry_doc(90, False, 1)[0]
    assert text_edit_target(page, (5, 5)) == (None, False)


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_a_line_that_is_not_horizontal_is_refused(rotate):
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((300, 400), "Vertical", fontsize=14, rotate=rotate)
    page.insert_text((72, 100), "Level", fontsize=14)
    geom = PageGeometry.from_page(page)
    bbox = geom.rect_to_visible(tuple(_span_with(page, "Vertical")["bbox"]))
    centre = ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)
    span, refused = text_edit_target(page, centre)
    assert "Vertical" in span["text"] and refused is True
    span, refused = text_edit_target(page, _visible_centre(page, "Level"))
    assert "Level" in span["text"] and refused is False


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_upright_text_on_a_rotated_page_is_refused_too(rotation):
    """Text written upright on a rotated page reads (1, 0) as shown: the
    rotation alone refuses it (rewriting it waits for 1.15.4)."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.set_rotation(rotation)
    insert_text_visible(page, PageGeometry.from_page(page), (100, 200),
                        "Upright", fontsize=14)
    geom = PageGeometry.from_page(page)
    span = _span_with(page, "Upright")
    line = next(ln for b in page.get_text("dict")["blocks"] if b["type"] == 0
                for ln in b["lines"] if span in ln["spans"])
    assert geom.dir_to_visible(line["dir"]) == pytest.approx((1.0, 0.0),
                                                            abs=1e-3)
    found, refused = text_edit_target(page, _visible_centre(page, "Upright"))
    assert "Upright" in found["text"] and refused is True


def test_a_page_with_a_geometry_it_cannot_read_is_refused():
    page = raw_rotate_doc("45")[0]
    assert text_edit_target(page, (100, 100)) == (None, True)


def test_span_near_keeps_the_hit_rule_of_the_canvas():
    """Inside a bbox wins at once (half-open on the far edges, as MuPDF);
    otherwise the closest within the distance."""
    page = geometry_doc(0, False, 1)[0]
    x0, y0, x1, y1 = _span_with(page, "SECRET")["bbox"]
    assert span_near(page, (x0, y0), 3.0)[0]["text"].startswith("SECRET")
    assert span_near(page, (x1 + 2, (y0 + y1) / 2), 3.0)[0]["text"].startswith("SECRET")
    assert span_near(page, (x1 + 4, (y0 + y1) / 2), 3.0) == (None, None)
    span, line = span_near(page, ((x0 + x1) / 2, (y0 + y1) / 2), 0.0)
    assert span["text"].startswith("SECRET") and line["dir"] == (1.0, 0.0)
    # with no distance allowed, only "inside" counts: the near edges are in,
    # the far edges out (pymupdf.Rect.contains, which the canvas used)
    assert span_near(page, (x0, y0), 0.0)[0]["text"].startswith("SECRET")
    assert span_near(page, (x1, (y0 + y1) / 2), 0.0) == (None, None)
    assert span_near(page, ((x0 + x1) / 2, y1), 0.0) == (None, None)
    assert not pymupdf.Rect(x0, y0, x1, y1).contains(pymupdf.Point(x1, y0))


# ── through the tab: the refusal is a message, not a pending edit ─────────

@pytest.fixture
def tab(qapp, tmp_path):
    from app.editor.tab import TabEditar

    statuses = []
    tab = TabEditar(lambda text, *a, **k: statuses.append(text))
    tab.statuses = statuses
    yield tab
    tab._canvas.release_doc()
    tab.deleteLater()
    qapp.processEvents()


def _open(tab, tmp_path, doc):
    path = tmp_path / "página ç.pdf"
    doc.save(path)
    doc.close()
    tab._load_pdf(str(path))
    return tab._canvas._doc[0]


def test_the_tab_refuses_a_span_on_a_rotated_page(tab, tmp_path):
    from app.i18n import t

    page = _open(tab, tmp_path, geometry_doc(90, False, 1))
    tab._on_point(0, _visible_centre(page, "SECRET"))
    assert tab.statuses[-1] == t("edit.err.text_edit_unsupported_here")
    assert tab._canvas._inline_mode is None, "no inline editor opened"
    assert tab._user_pending == []


def test_the_tab_edits_a_span_on_a_page_without_rotation(tab, tmp_path):
    from app.i18n import t

    page = _open(tab, tmp_path, geometry_doc(0, True, 1))
    tab._on_point(0, _visible_centre(page, "SECRET"))
    assert t("edit.err.text_edit_unsupported_here") not in tab.statuses
    assert tab._canvas._inline_mode == "edit"
    assert "SECRET" in tab._canvas._inline_original


def test_a_click_beside_a_line_inserts_in_its_style(tab, tmp_path,
                                                    monkeypatch):
    """A click in empty space inserts new text with the font, size and
    baseline of the nearest span (``get_span_at``, which now runs on
    ``span_near``): the refactor keeps that."""
    doc = pymupdf.open()
    doc.new_page(width=600, height=800).insert_text(
        (100, 300), "Hello", fontsize=14, fontname="tiro")
    page = _open(tab, tmp_path, doc)
    span = _span_with(page, "Hello")
    calls = []
    monkeypatch.setattr(tab._canvas, "begin_inline_text_insert",
                        lambda *args: calls.append(args))
    x = span["bbox"][2] + 40
    tab._on_point(0, pymupdf.Point(x, 296))
    assert len(calls) == 1
    page_idx, point, size, _color, font = calls[0]
    assert page_idx == 0 and font == span["font"] == "Times-Roman"
    assert (point.x, point.y) == pytest.approx((x, span["origin"][1]))
    bb = span["bbox"]
    assert size == pytest.approx(max(span["size"], bb[3] - bb[1]))


# ── the save ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("geometry,error", [
    ((90, False, 1), UnsupportedPageGeometry),
    ((180, True, 1), UnsupportedPageGeometry),
    ((270, False, 2), UnsupportedPageGeometry),
    ((0, False, 2), UserUnitUnsupported),
    ((0, True, 2), UserUnitUnsupported),
], ids=["rot90", "rot180-crop", "rot270-uu2", "uu2", "uu2-crop"])
def test_the_save_refuses_a_text_edit_it_cannot_place(geometry, error):
    doc = geometry_doc(*geometry)
    page = doc[0]
    edit = _edit_from_span(_span_with(page, "SECRET"), "Public")
    pending = [edit]
    snapshot = copy.deepcopy(pending)
    with pytest.raises(error) as info:
        apply_pending_edits(doc, pending)
    assert info.value.page_index == 0
    assert pending == snapshot
    assert "SECRET" in page.get_text(), "refused before touching the page"


def test_a_text_edit_on_a_plain_page_is_recorded_and_saved(tmp_path):
    from app.redaction import verify_saved

    doc = geometry_doc(0, True, 1)
    edit = _edit_from_span(_span_with(doc[0], "SECRET"), "Public")
    result = apply_pending_edits(doc, [edit])
    assert len(result.redaction_records) == 1
    assert result.redaction_records[0].removed == ("SECRET",)
    path = tmp_path / "saída ç.pdf"
    doc.save(path, garbage=4, deflate=True)
    doc.close()
    verify_saved(path, result.redaction_records)
    with pymupdf.open(path) as out:
        words = out[0].get_text().split()
    assert "SECRET" not in words and "Public" in words and "Other" in words


def test_the_removal_is_strict_with_no_box_and_text_only(monkeypatch):
    calls = []
    real = text_reinsert.redact_areas

    def spy(page, rects, **kwargs):
        calls.append(kwargs)
        return real(page, rects, **kwargs)

    monkeypatch.setattr(text_reinsert, "redact_areas", spy)
    doc = geometry_doc(0, False, 1)
    edit = _edit_from_span(_span_with(doc[0], "SECRET"), "Public")
    records = []
    _reinsert_edited_text(pymupdf, doc, doc[0], edit, records=records)
    assert calls == [{"fill": None, "images": 0, "graphics": 0,
                      "strict": True}]
    assert len(records) == 1


def test_a_removal_that_cannot_be_proven_raises_and_paints_nothing():
    """The white box that used to cover a failed removal is gone."""
    doc = stream_doc(QUOTE_UNSURE)
    page = doc[0]
    edit = _edit_from_span(_span_with(page, "SECRET"), "Public")
    with pytest.raises(RedactionVerificationError):
        _reinsert_edited_text(pymupdf, doc, page, edit)
    drawings = [d for d in page.get_drawings() if d.get("fill") == (1.0, 1.0, 1.0)]
    assert drawings == []
    assert "Public" not in page.get_text()


def test_editing_the_middle_line_keeps_its_neighbours():
    doc = pymupdf.open()
    page = doc.new_page(width=320, height=220)
    for i, text in enumerate(["Above line", "Middle line", "Below line"]):
        page.insert_text((30, 60 + i * 1.2 * 12), text, fontsize=12)
    edit = _edit_from_span(_span_with(page, "Middle"), "Changed")
    records = []
    _reinsert_edited_text(pymupdf, doc, page, edit, records=records)
    words = page.get_text().split()
    assert sorted(words) == sorted(["Above", "line", "Changed", "Below", "line"])
    assert records[0].removed == ("Middle", "line")


def test_the_log_never_has_the_text(caplog):
    """An edit too long for its line logs the scale, not the words."""
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=60)
    page.insert_text((10, 40), "Original words", fontsize=14)
    edit = _edit_from_span(_span_with(page, "Original"), "W" * 400)
    with caplog.at_level(logging.DEBUG):
        _reinsert_edited_text(pymupdf, doc, page, edit, warn_fn=lambda e: None)
    assert "did not fit" in caplog.text
    assert "Original" not in caplog.text and "WWW" not in caplog.text


# ── the shared band ──────────────────────────────────────────────────────

def test_the_band_is_the_old_arithmetic():
    bbox, origin, size, asc, desc = (10, 20, 110, 44), (10, 40), 18, 1.075, -0.299
    y1 = 40 - size * desc / (asc - desc)
    assert tight_text_band(bbox, origin, size, asc, desc) == pytest.approx(
        (10, y1 - size, 110, y1))


@pytest.mark.parametrize("asc,desc,origin", [
    (0, -0.3, (10, 40)), (1.0, 0, (10, 40)), (None, None, (10, 40)),
    (1.0, -0.3, (10, 90)),  # the band would leave the bbox
    (1.0, -0.3, (10, 10)),
])
def test_the_band_falls_back_to_the_bbox(asc, desc, origin):
    assert tight_text_band((10, 20, 110, 44), origin, 12, asc, desc) == (
        10.0, 20.0, 110.0, 44.0)


def test_no_origin_means_the_bottom_left_corner():
    # small enough that the band from the bottom edge stays in the slack
    band = tight_text_band((10, 20, 110, 44), None, 2, 1.0, -0.25)
    assert band == pytest.approx((10, 42.4, 110, 44.4))


def test_the_editor_rectangle_is_the_shared_band():
    doc = geometry_doc(0, False, 1)
    span = _span_with(doc[0], "SECRET")
    edit = _edit_from_span(span, "x")
    size = _text_edit_size(edit)
    rect = _text_edit_redaction_rect(pymupdf, edit, size)
    assert tuple(rect) == pytest.approx(tight_text_band(
        span["bbox"], span["origin"], size, span["ascender"], span["descender"]))


def test_the_refusals_reach_the_user_as_safety_errors():
    assert issubclass(UnsupportedPageGeometry, PdfSafetyError)
    assert issubclass(UserUnitUnsupported, PdfSafetyError)
