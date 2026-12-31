"""The checks of app.redaction (V1 to V7): their contract on synthetic
snapshots, and on PDFs where each one is the check that decides."""

import pymupdf
import pytest
from _redaction_fixtures import (
    HEAD,
    actualtext_inline_doc,
    actualtext_properties_doc,
    actualtext_utf16_doc,
    annotated_doc,
    form_doc,
    geometry_doc,
    image_doc,
    stream_doc,
    unrelated_actualtext_doc,
)

from app import redaction
from app.redaction import (
    MAY_GO,
    MUST_GO,
    MUST_STAY,
    CharSnapshot,
    RedactionOverAnnotations,
    RedactionVerificationError,
    RenderSnapshot,
    check_chars,
    classify,
    hidden_text_leaks,
    hidden_texts,
    redact_areas,
    removed_runs,
    render_changes_outside,
)


def _glyph(char, x, y=100.0, width=10.0, brk=False):
    """A glyph with its baseline origin at (x, y), 10 x 12 points."""
    return (char, (x, y), (x, y - 10.0, x + width, y + 2.0), brk)


def _snap(*glyphs):
    return CharSnapshot.from_glyphs(glyphs)


def _target(page, word="SECRET"):
    hits = page.search_for(word)
    assert hits, word
    return tuple(hits[0])


# ── classification ───────────────────────────────────────────────────────

def test_classify_by_centre_and_by_touch():
    snap = _snap(_glyph("A", 0), _glyph("B", 20), _glyph("C", 40))
    # A's centre (5, 94) inside; B touched at its left edge only; C apart
    assert classify(snap, [(0, 80, 21, 110)]) == bytes((MUST_GO, MAY_GO, MUST_STAY))


def test_classify_includes_the_rectangle_edge():
    snap = _snap(_glyph("A", 0))
    # the centre (5, 96) on the corner of the rectangle
    assert classify(snap, [(5, 96, 6, 97)]) == bytes((MUST_GO,))


# ── V1 to V4 on synthetic snapshots ──────────────────────────────────────

def test_nothing_failed_when_only_the_target_went():
    before = _snap(_glyph("A", 0), _glyph("B", 20))
    after = _snap(_glyph("B", 20))
    failed, _classes, kept = check_chars(before, after, [(0, 80, 10, 110)])
    assert failed == [] and kept == bytes((0, 1))


def test_v1_target_still_in_place():
    before = _snap(_glyph("A", 0), _glyph("B", 20))
    failed, _c, _k = check_chars(before, before, [(0, 80, 10, 110)])
    assert failed == ["V1"]


def test_v2_a_glyph_appeared():
    before = _snap(_glyph("A", 0), _glyph("B", 20))
    after = _snap(_glyph("B", 20), _glyph("A", 0, y=300))
    failed, _c, _k = check_chars(before, after, [(0, 80, 10, 110)])
    assert failed == ["V2"]


def test_v3_a_kept_glyph_moved_by_one_point():
    before = _snap(_glyph("A", 0), _glyph("B", 20))
    after = _snap(_glyph("B", 21))
    failed, _c, _k = check_chars(before, after, [(0, 80, 10, 110)])
    assert failed == ["V2", "V3"]


def test_a_move_within_the_tolerance_is_the_same_glyph():
    before = _snap(_glyph("A", 0), _glyph("B", 20))
    after = _snap(_glyph("B", 20.4))
    assert check_chars(before, after, [(0, 80, 10, 110)])[0] == []


def test_v4_only_when_strict():
    before = _snap(_glyph("A", 0), _glyph("B", 20))
    after = _snap()
    rects = [(0, 80, 21, 110)]  # A must go, B may go
    assert check_chars(before, after, rects)[0] == []
    assert check_chars(before, after, rects, strict=True)[0] == ["V4"]


def test_a_second_glyph_on_top_of_a_kept_one_appeared():
    before = _snap(_glyph("a", 0), _glyph("b", 20))
    after = _snap(_glyph("a", 0), _glyph("a", 0))
    failed, _c, _k = check_chars(before, after, [(20, 80, 30, 110)])
    assert failed == ["V2"]


def test_same_character_twice_is_matched_by_position():
    before = _snap(_glyph("a", 0), _glyph("a", 20), _glyph("a", 40))
    after = _snap(_glyph("a", 40), _glyph("a", 0))
    failed, _c, kept = check_chars(before, after, [(20, 80, 30, 110)])
    assert failed == [] and kept == bytes((1, 0, 1))


def test_removed_runs_are_cut_at_breaks_and_kept_glyphs():
    before = _snap(_glyph("S", 0, brk=True), _glyph("E", 10), _glyph("C", 20),
                   _glyph("R", 30, brk=True), _glyph("E", 40), _glyph("T", 50),
                   _glyph("x", 60), _glyph("A", 70), _glyph("B", 80),
                   _glyph("C", 90))
    kept = bytes((0, 0, 0, 0, 0, 0, 1, 0, 0, 1))
    assert removed_runs(before, kept) == ("SEC", "RET")


# ── V5 ───────────────────────────────────────────────────────────────────

def _render(rows):
    width = len(rows[0])
    return RenderSnapshot(width, len(rows), width + 3,
                          b"".join(bytes(r) + b"\0\0\0" for r in rows))


def test_render_changes_counted_only_outside_the_boxes_and_above_48():
    before = _render([[255] * 8 for _ in range(4)])
    rows = [[255] * 8 for _ in range(4)]
    rows[1][1] = 0      # inside the box
    rows[2][6] = 0      # outside, 255 levels
    rows[3][7] = 255 - 48  # outside, exactly the threshold: not counted
    rows[0][0] = 255 - 49  # outside, above it
    after = _render(rows)
    assert render_changes_outside(before, after, [(0, 1, 3, 3)]) == 2


def test_render_of_another_size_is_a_change():
    assert render_changes_outside(_render([[0] * 2]), _render([[0] * 3]), []) > 0


def test_mask_covers_the_glyphs_that_may_or_must_go():
    snap = _snap(_glyph("A", 0), _glyph("B", 20), _glyph("C", 40))
    classes = bytes((MUST_GO, MAY_GO, MUST_STAY))
    boxes = redaction._mask_boxes([(1.5, 80.2, 2.5, 81.0)], snap, classes, 100, 200)
    m = redaction.RENDER_MASK_MARGIN
    # clamped at the page edge
    assert boxes == [(0, 80 - m, 3 + m, 81 + m), (0, 90 - m, 10 + m, 102 + m),
                     (20 - m, 90 - m, 30 + m, 102 + m)]


# ── V6 ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("data, texts", [
    (b"/Span <</ActualText (SECRET)>> BDC", ["SECRET"]),
    (b"/Span<</Alt(a \\(b\\))/E<414243>>>BDC", ["a (b)", "ABC"]),
    (b"/ActualText <FEFF0053>", ["S"]),
    (b"/ActualText (\xef\xbb\xbfS\xc3\xa9)", ["Sé"]),
    (b"/ActualText (caf\xe9)", ["café"]),
    (b"/EF (x) /Encoding (y) /Alternate (z)", []),
    (b"/E <</Sub (x)>>", []),
    (b"/ActualText (unterminated", [None]),
    (b"/Alt 12 0 R", [None]),
])
def test_strings_after_hidden_keys(data, texts):
    assert redaction._strings_after_hidden_keys(data) == texts


def test_indirect_hidden_string_is_resolved():
    sources = {12: b"(SECRET)", 13: b"<</A 1>>"}
    data = b"/Alt 12 0 R /ActualText 13 0 R"
    assert redaction._strings_after_hidden_keys(data, sources.get) == ["SECRET", None]


@pytest.mark.parametrize("texts, runs, leak", [
    (["SECRET"], ("SECRET",), True),
    (["the secret word"], ("SECRET",), True),  # case and spaces folded
    (["SEC"], ("SECRET",), True),               # the hidden text inside the run
    (["SE"], ("SECRET",), False),               # too short to tell
    (["banana"], ("a",), False),                # a run shorter than 3
    (["banana"], (), False),
    ([None], ("SECRET",), True),                # unreadable counts as a leak
    ([None], (), False),
    (["other"], ("SECRET",), False),
])
def test_hidden_text_leaks(texts, runs, leak):
    assert hidden_text_leaks(texts, runs) is leak


def test_hidden_texts_reach_properties_and_nested_forms():
    assert "SECRET" in hidden_texts(*_doc_page(actualtext_properties_doc()))
    assert "SECRET" in hidden_texts(*_doc_page(actualtext_properties_doc(indirect=True)))
    nested = form_doc(b"/Span <</ActualText (SECRET)>> BDC " + HEAD
                      + b"72 700 Td (SECRET) Tj ET EMC", depth=2)
    assert "SECRET" in hidden_texts(*_doc_page(nested))


def _doc_page(doc):
    return doc, doc[0]


# ── each check deciding on a real page ───────────────────────────────────

def test_v2_alone_sees_the_target_pushed_off_the_page(monkeypatch):
    # What #5152 did to SECRET on 1.28.2: nothing changes in the render or
    # in place, only an infinite clip sees it appear above the page. The
    # library is replaced, so the check is tested on any version.
    page = stream_doc(HEAD + b"72 700 Td (SECRET) Tj ET")[0]
    xref = page.get_contents()[0]

    def push_off_the_page(**_options):
        page.delete_annot(next(page.annots()))
        page.parent.update_stream(xref, HEAD + b"72 900 Td (SECRET) Tj ET")
        return True

    target = _target(page)
    monkeypatch.setattr(page, "apply_redactions", push_off_the_page)
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [target])
    assert info.value.checks == ("V2",)


LINE_ACROSS = HEAD + b"72 700 Td (SECRET) Tj ET 0 G 2 w 40 706 m 300 706 l S"


def test_v5_damage_outside_the_area():
    # graphics=1 keeps a line that is not inside the area; graphics=2
    # removes the whole line, outside the area too
    page = stream_doc(LINE_ACROSS)[0]
    redact_areas(page, [_target(page)], graphics=1)
    page = stream_doc(LINE_ACROSS)[0]
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [_target(page)], graphics=2)
    assert info.value.checks == ("V5",)


@pytest.mark.parametrize("make", [actualtext_inline_doc, actualtext_utf16_doc,
                                  actualtext_properties_doc,
                                  lambda: actualtext_properties_doc(indirect=True)],
                         ids=["inline", "utf16", "properties", "indirect"])
def test_v6_removed_text_kept_as_actual_text(make):
    page = make()[0]
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [_target(page)])
    assert info.value.checks == ("V6",)
    assert "SECRET" not in str(info.value)


def test_v6_in_a_nested_form():
    doc = form_doc(b"/Span <</ActualText (SECRET)>> BDC " + HEAD
                   + b"72 700 Td (SECRET) Tj ET EMC " + HEAD
                   + b"72 600 Td (Keep) Tj ET", depth=2)
    page = doc[0]
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [_target(page)])
    assert info.value.checks == ("V6",)


def test_v6_ignores_a_single_letter_found_in_another_actual_text():
    page = unrelated_actualtext_doc()[0]
    lone_a = [r for r in page.search_for("a") if r.y0 > 150]
    assert len(lone_a) == 1
    record = redact_areas(page, [tuple(lone_a[0])])
    assert record.removed == ()


@pytest.mark.parametrize("kind", ["note", "highlight_comment", "widget",
                                  "stamp_without_contents"])
def test_v7_text_over_the_area_survives(kind):
    page = annotated_doc(kind)[0]
    with pytest.raises(RedactionOverAnnotations) as info:
        redact_areas(page, [_target(page)])
    assert "V7" in info.value.checks


@pytest.mark.parametrize("kind", ["note_far", "highlight", "widget_empty",
                                  "freetext"])
def test_v7_and_v5_pass_annotations_without_text_or_removed(kind):
    # a FreeText under the area goes with the redaction: the render without
    # annotations does not count it as damage
    page = annotated_doc(kind)[0]
    redact_areas(page, [_target(page)])


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("crop", [False, True])
def test_v7_with_user_unit_and_rotation(rotation, crop):
    doc = geometry_doc(rotation, crop, 2)
    page = doc[0]
    target = page.search_for("SECRET")[0]
    page.add_text_annot((target.x0 + 5, target.y0 + 2), "a comment")
    with pytest.raises(RedactionOverAnnotations):
        redact_areas(page, [tuple(target)])
    doc = geometry_doc(rotation, crop, 2)
    page = doc[0]
    other = page.search_for("Other")[0]
    page.add_text_annot((other.x0, other.y0), "a comment")
    redact_areas(page, [_target(page)])


def test_partly_covered_glyph_may_stay():
    # A1: MuPDF keeps a glyph covered at 5 % of its width; it is not a leak
    page = stream_doc(HEAD + b"72 700 Td (SECRETX) Tj ET")[0]
    s, x = page.search_for("SECRET")[0], page.search_for("X")[0]
    rect = (s.x0, s.y0, x.x0 + 0.05 * (x.x1 - x.x0), s.y1)
    redact_areas(page, [rect], strict=True)
    assert "X" in "".join(redaction.snapshot_chars(page).chars)


def test_partly_covered_glyph_that_went_fails_only_strict():
    for strict in (False, True):
        page = stream_doc(HEAD + b"72 700 Td (SECRETX) Tj ET")[0]
        s, x = page.search_for("SECRET")[0], page.search_for("X")[0]
        rect = (s.x0, s.y0, x.x0 + 0.45 * (x.x1 - x.x0), s.y1)
        if strict:
            with pytest.raises(RedactionVerificationError) as info:
                redact_areas(page, [rect], strict=True)
            assert info.value.checks == ("V4",)
        else:
            redact_areas(page, [rect])
            assert "X" not in "".join(redaction.snapshot_chars(page).chars)


def test_error_lists_every_failed_check_and_the_first():
    exc = RedactionVerificationError(1, ["V2", "V3"])
    assert exc.checks == ("V2", "V3") and exc.check == "V2"
    assert str(exc) == "page 2: redaction not verified (V2, V3)"
    assert issubclass(RedactionOverAnnotations, RedactionVerificationError)


def test_removed_text_is_kept_out_of_repr():
    page = stream_doc(HEAD + b"72 700 Td (SECRET) Tj ET")[0]
    record = redact_areas(page, [_target(page)])
    assert record.removed == ("SECRET",)
    assert "SECRET" not in repr(record)
    assert repr(redaction.snapshot_chars(page)) == "CharSnapshot(0 glyphs)"


def test_snapshot_sees_text_off_the_page_and_not_annotations():
    page = stream_doc(HEAD + b"72 900 Td (Above) Tj ET " + HEAD
                      + b"72 700 Td (Body) Tj ET")[0]
    page.add_freetext_annot(pymupdf.Rect(60, 300, 300, 330), "Free words")
    assert "".join(redaction.snapshot_chars(page).chars) == "AboveBody"


# ── false refusals the module documents ──────────────────────────────────

def test_low_resolution_image_under_the_area_is_refused_by_v5():
    # 10 points per image pixel: images=2 blanks whole pixels, past the mask
    page = image_doc(pixels_per_point=0.1)[0]
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [_target(page)])
    assert info.value.checks == ("V5",)


def test_actual_text_over_removed_and_kept_glyphs_is_refused_by_v2():
    page = unrelated_actualtext_doc()[0]
    first_a = page.search_for("a")[0]  # inside "banana"
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [tuple(first_a)])
    assert info.value.checks == ("V2",)


def test_stamp_fixture_has_text_only_in_its_appearance():
    page = annotated_doc("stamp_without_contents")[0]
    annot = next(iter(page.annots()))
    assert annot.info.get("content") == ""
    assert annot.get_text().strip() == "APPROVED"


class _UnreadableAnnot:
    def __init__(self):
        self.info = {"content": ""}
        self.rect = pymupdf.Rect(10, 10, 50, 50)

    def get_text(self):
        raise RuntimeError("appearance cannot be read")


class _PageWithUnreadableAnnot:
    rotation_matrix = pymupdf.Identity

    def annots(self):
        return [_UnreadableAnnot()]

    def widgets(self):
        return []


def test_v7_counts_an_annotation_whose_appearance_cannot_be_read():
    # fail closed, as V6 does with a hidden string it cannot read
    page = _PageWithUnreadableAnnot()
    assert redaction.annotations_over(page, [(0, 0, 100, 100)]) == 1
    assert redaction.annotations_over(page, [(200, 200, 300, 300)]) == 0


def test_snapshot_flags_a_break_after_a_space_and_at_each_line():
    page = stream_doc(HEAD + b"72 700 Td (AB CD) Tj 0 -20 Td (EF) Tj ET")[0]
    snap = redaction.snapshot_chars(page)
    assert "".join(snap.chars) == "ABCDEF"
    assert list(snap.breaks) == [1, 0, 1, 0, 1, 0]
