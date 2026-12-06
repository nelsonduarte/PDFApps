"""The Redact mode through ``apply_pending_edits`` (PR-SEC1, R2).

Edits carry visible coordinates, the canvas's; ``redact`` is converted to
the TextPage space and goes through ``app.redaction.redact_areas``, so the
word under the visible rectangle leaves the file, and only that word, in
the 16 geometries (rotation x shifted CropBox x UserUnit). Each removal
gives a record whose "final" snapshot is taken after every other edit and
before ``subset_fonts``; a refusal leaves the pending edits as they were.
"""

import copy
import io
import os
import unicodedata

import pymupdf
import pytest
from _redaction_fixtures import (
    GEOMETRIES,
    QUOTE_UNSURE,
    changed_outside,
    count_dark,
    geometry_doc,
    geometry_id,
    gray_render,
    grow,
    inherited_rotate_doc,
    pixels,
    stream_doc,
)
from pypdf import PdfReader

from app.editor import apply_edits
from app.editor.apply_edits import apply_pending_edits
from app.page_geometry import PageGeometry, UnsupportedPageGeometry
from app.page_write import preserve_rotate_keys
from app.redaction import RedactionRecord, RedactionVerificationError, verify_saved

_DEJAVU = next((p for p in ("C:/Windows/Fonts/DejaVuSans.ttf",
                            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
                if os.path.exists(p)), "")


def _visible_rect(page, word):
    """The visible rectangle of ``word``, as the canvas would draw it."""
    geom = PageGeometry.from_page(page)
    with preserve_rotate_keys(page.parent, [page.number]):
        hits = page.search_for(word)
    assert len(hits) == 1, (word, hits)
    return geom.rect_to_visible(tuple(hits[0]))


def _redact(page_idx, rect, fill=(0, 0, 0)):
    return {"type": "redact", "page": page_idx,
            "rect": pymupdf.Rect(rect), "fill": fill}


def _texts(data):
    """The page texts as PyMuPDF and pypdf read the saved bytes."""
    with pymupdf.open("pdf", data) as doc:
        mu = [page.get_text() for page in doc]
    reader = PdfReader(io.BytesIO(data))
    return mu, [page.extract_text() for page in reader.pages]


def _streams(data):
    with pymupdf.open("pdf", data) as doc:
        return [doc.xref_stream(x) or b"" for x in range(1, doc.xref_length())
                if doc.xref_is_stream(x)]


# ── the visible rectangle, in the 16 geometries ──────────────────────────

@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_redact_takes_the_word_under_the_visible_rectangle(geometry):
    rotation, _crop, _unit = geometry
    doc = geometry_doc(*geometry)
    page = doc[0]
    box = _visible_rect(page, "SECRET")
    before = pixels(gray_render(page))
    pending = [_redact(0, grow(box, 1))]
    snapshot = copy.deepcopy(pending)

    result = apply_pending_edits(doc, pending)

    assert pending == snapshot, "the pending edits are read, never changed"
    assert len(result.redaction_records) == 1
    record = result.redaction_records[0]
    assert record.page_index == 0 and record.removed == ("SECRET",)
    assert record.final is not None
    # the box is in place, over the word, and nothing else changed
    after = pixels(gray_render(page))
    inner = (box[0] + 1, box[1] + 1, box[2] - 1, box[3] - 1)
    inner_area = (int(inner[2]) - int(inner[0])) * (int(inner[3]) - int(inner[1]))
    assert count_dark(after, inner) == inner_area > 0
    assert changed_outside(before, after, grow(box, 2)) == 0
    assert page.rotation == rotation

    data = doc.tobytes(garbage=4, deflate=True)
    mu, py = _texts(data)
    assert "SECRET" not in mu[0] and "Other" in mu[0]
    assert "SECRET" not in py[0] and "Other" in py[0]
    assert not any(b"SECRET" in s for s in _streams(data))
    with pymupdf.open("pdf", data) as out:
        assert out[0].rotation == rotation


@pytest.mark.parametrize("geometry", [g for g in GEOMETRIES if g[0]],
                         ids=geometry_id)
def test_a_rectangle_over_the_other_word_does_not_take_the_target(geometry):
    """The rectangle is visible, not TextPage: given as is to the TextPage
    on a rotated page it would land somewhere else."""
    doc = geometry_doc(*geometry)
    page = doc[0]
    box = _visible_rect(page, "Other")
    apply_pending_edits(doc, [_redact(0, grow(box, 1))])
    mu, py = _texts(doc.tobytes(garbage=4, deflate=True))
    assert "SECRET" in mu[0] and "Other" not in mu[0]
    assert "SECRET" in py[0] and "Other" not in py[0]


def test_each_page_is_converted_with_its_own_geometry():
    """Two pages shown differently, one redaction on each: the geometry
    the conversion uses is the page's own."""
    doc = geometry_doc(0, False, 1)
    second = geometry_doc(90, True, 1)
    doc.insert_pdf(second)
    assert [p.rotation for p in doc] == [0, 90]
    boxes = [_visible_rect(page, "SECRET") for page in doc]
    apply_pending_edits(doc, [_redact(i, grow(box, 1))
                              for i, box in enumerate(boxes)])
    mu, py = _texts(doc.tobytes(garbage=4, deflate=True))
    for text in mu + py:
        assert "SECRET" not in text and "Other" in text


def test_an_inherited_rotation_stays_inherited():
    doc, pages_xref = inherited_rotate_doc("90")
    page = doc[0]
    box = _visible_rect(page, "SECRET")
    apply_pending_edits(doc, [_redact(0, grow(box, 1))])
    assert doc.xref_get_key(page.xref, "Rotate")[0] == "null"
    assert doc.xref_get_key(pages_xref, "Rotate") == ("int", "90")
    assert page.rotation == 90
    assert "SECRET" not in page.get_text()


def test_the_raw_rotate_comes_back_whatever_an_edit_does(monkeypatch):
    """The docstring's promise, held by ``preserve_rotate_keys`` around the
    edits rather than by each edit: an edit that writes ``/Rotate`` (here a
    stand-in for ``redact_areas`` that does) leaves an inherited rotation
    inherited."""
    doc, pages_xref = inherited_rotate_doc("90")
    page = doc[0]

    def rotating_redaction(pg, rects, **kwargs):
        pg.set_rotation(0)
        return RedactionRecord(pg.number, tuple(rects))

    monkeypatch.setattr(apply_edits, "redact_areas", rotating_redaction)
    apply_pending_edits(doc, [_redact(0, (10, 10, 20, 20))])
    assert doc.xref_get_key(page.xref, "Rotate")[0] == "null"
    assert doc.xref_get_key(pages_xref, "Rotate") == ("int", "90")
    assert page.rotation == 90


def test_a_page_with_a_rotation_it_cannot_handle_is_refused():
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((150, 300), "SECRET", fontsize=14)
    doc.xref_set_key(page.xref, "Rotate", "45")
    with pytest.raises(UnsupportedPageGeometry) as info:
        apply_pending_edits(doc, [_redact(0, (100, 100, 300, 400))])
    assert info.value.page_index == 0
    assert "SECRET" in doc[0].get_text()
    # the editor's text (review D12), the tool's refusal as its cause
    assert type(info.value) is apply_edits.EditPageGeometryUnsupported
    assert info.value.message_key == "edit.err.page_geometry_unsupported"
    assert type(info.value.__cause__) is UnsupportedPageGeometry
    assert info.value.reason == info.value.__cause__.reason == "/Rotate 45"


def test_a_text_edit_where_the_unit_is_not_1_has_the_editors_text():
    doc = geometry_doc(0, False, 2)
    page = doc[0]
    span = next(s for b in page.get_text("dict")["blocks"]
                for line in b.get("lines", ()) for s in line["spans"]
                if s["text"] == "SECRET")
    edit = {"type": "text_edit", "page": 0, "bbox": list(span["bbox"]),
            "old_text": "SECRET", "new_text": "Public",
            "size": span["size"], "font_size": span["size"],
            "color": span["color"], "font": span["font"],
            "flags": span["flags"], "ascender": span["ascender"],
            "descender": span["descender"], "origin": list(span["origin"])}
    with pytest.raises(apply_edits.EditUserUnitUnsupported) as info:
        apply_pending_edits(doc, [edit])
    assert info.value.message_key == "edit.err.user_unit_unsupported"
    assert info.value.page_index == 0
    assert "SECRET" in doc[0].get_text()


# ── refusals ─────────────────────────────────────────────────────────────

def test_a_redaction_that_moves_other_text_is_refused_and_pending_kept():
    doc = stream_doc(QUOTE_UNSURE)
    page = doc[0]
    box = _visible_rect(page, "SECRET")
    pending = [{"type": "note", "page": 0, "point": pymupdf.Point(300, 300),
                "text": "a note"},
               _redact(0, grow(box, 1))]
    snapshot = copy.deepcopy(pending)
    with pytest.raises(RedactionVerificationError) as info:
        apply_pending_edits(doc, pending)
    assert info.value.page_index == 0
    assert pending == snapshot
    assert "SECRET" not in str(info.value)


def test_a_redaction_already_in_the_file_is_not_applied_again():
    doc = geometry_doc(0, False, 1)
    box = _visible_rect(doc[0], "SECRET")
    existing = dict(_redact(0, grow(box, 1)), _existing=True)
    result = apply_pending_edits(doc, [existing])
    assert result.redaction_records == []
    assert "SECRET" in doc[0].get_text()


# ── the final snapshot: after every edit, before subset_fonts ────────────

def test_the_final_snapshot_sees_the_edits_made_after_the_redaction(tmp_path):
    doc = geometry_doc(90, True, 1)
    box = _visible_rect(doc[0], "SECRET")
    pending = [_redact(0, grow(box, 1)),
               {"type": "text", "page": 0, "point": pymupdf.Point(120, 200),
                "text": "Added later", "size": 12, "color": (0, 0, 0),
                "font": "helv"}]
    result = apply_pending_edits(doc, pending)
    record = result.redaction_records[0]
    assert "".join(record.final.chars).count("Addedlater") == 1
    path = tmp_path / "saída ç.pdf"
    doc.save(path, garbage=4, deflate=True)
    doc.close()
    verify_saved(path, result.redaction_records)
    os.replace(path, tmp_path / "moved.pdf")


def test_what_subset_fonts_does_is_checked_on_disk(tmp_path, monkeypatch):
    """S-4: the final snapshot comes before ``subset_fonts``, so a subset
    that changed the redacted page makes the written file fail."""
    doc = geometry_doc(0, False, 1)
    box = _visible_rect(doc[0], "SECRET")

    def fake_reinsert(pymupdf_mod, doc_, page, edit, warn_fn=None,
                      records=None):
        return True  # as if a text edit had embedded its font

    def subset_that_changes_the_page(self, *args, **kwargs):
        self[0].insert_text((300, 500), "Changed", fontsize=12)

    monkeypatch.setattr(apply_edits, "_reinsert_edited_text", fake_reinsert)
    monkeypatch.setattr(pymupdf.Document, "subset_fonts",
                        subset_that_changes_the_page)
    pending = [_redact(0, grow(box, 1)),
               {"type": "text_edit", "page": 0}]
    result = apply_pending_edits(doc, pending)
    assert result.embedded_font is True
    path = tmp_path / "out.pdf"
    doc.save(path, garbage=4, deflate=True)
    doc.close()
    with pytest.raises(RedactionVerificationError) as info:
        verify_saved(path, result.redaction_records)
    assert info.value.checks == ("saved",)


@pytest.mark.skipif(not os.path.exists(_DEJAVU),
                    reason="DejaVuSans.ttf not available on this platform")
def test_a_real_subset_after_a_text_edit_is_not_a_false_refusal(tmp_path):
    """The other side of S-4: subsetting the font a text edit embedded
    does not change the glyphs of the redacted page as read back."""
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    page.insert_font(fontname="DVS", fontfile=_DEJAVU)
    page.insert_text((30, 100), "Original", fontsize=16, fontname="DVS")
    page.insert_text((30, 200), "SECRET", fontsize=14)
    span = next(s for b in page.get_text("dict")["blocks"] if b["type"] == 0
                for line in b["lines"] for s in line["spans"]
                if s["text"] == "Original")
    bb = span["bbox"]
    text_edit = {
        "type": "text_edit", "page": 0, "bbox": list(bb),
        "old_text": "Original", "new_text": "Modified",
        "size": max(span["size"], bb[3] - bb[1]), "font_size": span["size"],
        "color": span["color"], "font": span["font"], "flags": span["flags"],
        "ascender": span["ascender"], "descender": span["descender"],
        "origin": list(span["origin"]),
    }
    box = _visible_rect(page, "SECRET")
    result = apply_pending_edits(doc, [_redact(0, grow(box, 1)), text_edit])
    assert result.embedded_font is True
    path = tmp_path / "out.pdf"
    doc.save(path, garbage=4, deflate=True)
    doc.close()
    verify_saved(path, result.redaction_records)
    with pymupdf.open(path) as out:
        # NFKC: the font maps "fi" to its ligature glyph
        text = unicodedata.normalize("NFKC", out[0].get_text())
    assert "Modified" in text and "SECRET" not in text
