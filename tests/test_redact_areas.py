"""app.redaction.redact_areas and verify_saved on whole pages: the box lands
on the target in the 16 geometries, #5152 is rewritten away (or refused
where the rewrite does not apply and the library moves text), so is
#5180, the raw /Rotate survives, and the saved file is checked again."""

import os
import random

import pymupdf
import pytest
from _redaction_fixtures import (
    CTM_ONLY,
    GEOMETRIES,
    HEAD,
    INLINE_IMAGE,
    QUOTE_AFFECTED,
    QUOTE_CLEAN,
    QUOTE_SPLIT,
    QUOTE_UNSURE,
    QUOTES_MOVE,
    REFUSED,
    changed_outside,
    count_dark,
    form_doc,
    geometry_doc,
    geometry_id,
    gray_render,
    grow,
    image_doc,
    inherited_rotate_doc,
    ocg_doc,
    pixels,
    private_data_doc,
    raw_rotate_doc,
    searchable_bytes,
    split_stream_doc,
    stream_doc,
)

from app.page_geometry import PageGeometry, UnsupportedPageGeometry
from app.page_write import preserve_rotate_keys
from app.redaction import (
    MUST_GO,
    RedactionRecord,
    RedactionVerificationError,
    classify,
    redact_areas,
    snapshot_chars,
    take_final_snapshots,
    verify_saved,
)


def _target(page, word="SECRET"):
    hits = page.search_for(word)
    assert hits, word
    return tuple(hits[0])


def _text(page):
    return "".join(snapshot_chars(page).chars)


# ── the app's box in the 16 geometries ───────────────────────────────────

@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_box_covers_the_target_and_nothing_else(geometry):
    page = geometry_doc(*geometry)[0]
    geom = PageGeometry.from_page(page)
    target = _target(page)
    box = geom.rect_to_visible(target)
    before = pixels(gray_render(page))
    redact_areas(page, [target], fill=(0, 0, 0))
    after = pixels(gray_render(page))
    inner = (box[0] + 1, box[1] + 1, box[2] - 1, box[3] - 1)
    inner_area = (int(inner[2]) - int(inner[0])) * (int(inner[3]) - int(inner[1]))
    assert count_dark(after, inner) == inner_area > 0
    assert changed_outside(before, after, grow(box, 1)) == 0
    # the dark area grew by about the box (the word's own ink was inside it)
    added = count_dark(after) - count_dark(before)
    area = (box[2] - box[0]) * (box[3] - box[1])
    assert 0.5 * area < added < 1.2 * area
    assert _text(page) == "Other"


@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_no_fill_draws_no_box(geometry):
    page = geometry_doc(*geometry)[0]
    geom = PageGeometry.from_page(page)
    target = _target(page)
    box = geom.rect_to_visible(target)
    before = pixels(gray_render(page))
    redact_areas(page, [target])
    after = pixels(gray_render(page))
    assert count_dark(after, grow(box, 1)) == 0 < count_dark(before, box)
    assert changed_outside(before, after, grow(box, 1)) == 0
    assert _text(page) == "Other"


@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_random_rectangles_over_text_pass_and_take_what_they_cover(geometry):
    # M-2: rectangles drawn over words, so that each covers glyph centres
    rng = random.Random("-".join(str(v) for v in geometry))
    lines = ["Alpha bravo charlie delta", "Foxtrot golf hotel india",
             "Juliet kilo lima mike"]
    words = [(line, (130, 200 + 40 * i)) for i, line in enumerate(lines)]
    covered = 0
    for _ in range(3):
        page = geometry_doc(*geometry, words=words)[0]
        geom = PageGeometry.from_page(page)
        x0, y0, x1, y1, *_rest = rng.choice(page.get_text("words"))
        rect = (x0 + rng.uniform(-0.3, 0.3) * (x1 - x0),
                y0 + rng.uniform(-2, 3),
                x1 - rng.uniform(-0.3, 0.3) * (x1 - x0),
                y1 + rng.uniform(-3, 2))
        before = snapshot_chars(page)
        covered += classify(before, [geom.rect_to_visible(rect)]).count(MUST_GO)
        redact_areas(page, [rect], fill=(0, 0, 0))
    assert covered > 0


# ── #5152 and #5180 ──────────────────────────────────────────────────────

@pytest.mark.parametrize("name", sorted(QUOTE_AFFECTED))
def test_quote_operators_are_refused_only_where_they_move_text(name):
    # the checks alone, without the rewrite of app.quote_rewrite
    checks = _redact_checks(stream_doc(QUOTE_AFFECTED[name])[0], normalize=False)
    if QUOTES_MOVE:
        assert {"V2", "V3"} & set(checks)
    else:
        assert checks == ()


def _redact_checks(page, **kwargs):
    """Redact SECRET: the checks that refused it, or () if it passed, and
    then every other glyph is where it was."""
    before = _glyphs(page)
    try:
        record = redact_areas(page, [_target(page)], **kwargs)
    except RedactionVerificationError as exc:
        assert exc.checks
        return exc.checks
    assert record.removed == ("SECRET",)
    assert _glyphs(page) == before
    return ()


def _glyphs(page):
    """Every glyph but those of SECRET, with its origin and box."""
    snap = snapshot_chars(page)
    text = "".join(snap.chars)
    start = text.find("SECRET")
    keep = [i for i in range(len(text))
            if start < 0 or not start <= i < start + len("SECRET")]
    return [(text[i], snap.origin(i), snap.bbox(i)) for i in keep]


@pytest.mark.parametrize("name", sorted(QUOTE_AFFECTED))
def test_quote_operators_are_rewritten_and_the_redaction_passes(name):
    page = stream_doc(QUOTE_AFFECTED[name])[0]
    before = _glyphs(page)
    record = redact_areas(page, [_target(page)])
    assert record.removed == ("SECRET",)
    assert _glyphs(page) == before, "every other glyph where it was"
    data = page.parent.tobytes(garbage=4, deflate=True)
    assert b"SECRET" not in searchable_bytes(data)


def test_a_page_the_rewrite_is_unsure_of_is_still_refused():
    page = stream_doc(QUOTE_UNSURE)[0]
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [_target(page)])
    assert {"V2", "V3"} & set(info.value.checks)


@pytest.mark.parametrize("name", sorted(QUOTE_CLEAN))
def test_quote_operators_that_redact_cleanly_pass(name):
    page = stream_doc(QUOTE_CLEAN[name])[0]
    before = _text(page)
    record = redact_areas(page, [_target(page)])
    assert _text(page) == before.replace("SECRET", "")
    assert record.removed == ("SECRET",)


def test_text_placed_only_by_the_ctm_is_refused_only_where_it_moves():
    checks = _redact_checks(stream_doc(CTM_ONLY)[0])
    if QUOTES_MOVE:
        assert "V3" in checks
    else:
        assert checks == ()


def test_quote_with_its_operands_in_the_previous_stream_is_checked_too():
    # the rewrite leaves it alone, and either library moves something in it
    first, quote, second = QUOTE_SPLIT.partition(b" ' ")
    page = split_stream_doc(first, quote + second)[0]
    with pytest.raises(RedactionVerificationError):
        redact_areas(page, [_target(page)])


def test_inline_image_before_a_quote_is_checked_too():
    # the rewrite leaves it alone; SECRET is a whole string, which only
    # #5152 moves
    page = stream_doc(INLINE_IMAGE + QUOTE_AFFECTED["quote_last"])[0]
    checks = _redact_checks(page)
    if QUOTES_MOVE:
        assert checks
    else:
        assert checks == ()


def test_text_inside_a_form_is_removed():
    page = form_doc(HEAD + b"72 700 Td (SECRET) Tj ET " + HEAD
                    + b"72 600 Td (Keep) Tj ET", depth=2)[0]
    redact_areas(page, [_target(page)])
    assert _text(page) == "Keep"


def test_apostrophe_in_a_string_is_harmless():
    page = stream_doc(HEAD + b"72 700 Td (it's) Tj 0 -40 Td (SECRET) Tj ET")[0]
    redact_areas(page, [_target(page)])
    assert _text(page) == "it's"


# ── what is not checked passes, and what the page keeps ──────────────────

@pytest.mark.parametrize("under", [False, True])
def test_content_of_a_layer_that_is_off_passes(under):
    page = ocg_doc(under=under)[0]
    redact_areas(page, [_target(page)])


def test_full_page_image_is_blanked_only_under_the_area():
    page = image_doc()[0]
    target = _target(page)
    before = pixels(gray_render(page))
    redact_areas(page, [target])
    after = pixels(gray_render(page))
    assert changed_outside(before, after, grow(target, 1)) == 0
    assert all(v == 255 for row in after[int(target[1]) + 1:int(target[3]) - 1]
               for v in row[int(target[0]) + 1:int(target[2]) - 1])


def test_thumbnail_and_private_data_are_dropped():
    doc = private_data_doc()
    page = doc[0]
    redact_areas(page, [_target(page)])
    assert doc.xref_get_key(page.xref, "Thumb")[0] == "null"
    assert doc.xref_get_key(page.xref, "PieceInfo")[0] == "null"
    data = doc.tobytes(garbage=4, deflate=False)
    assert b"SECRET" not in searchable_bytes(data)


# ── /Rotate and the refusals ─────────────────────────────────────────────

def test_inherited_rotate_is_kept():
    doc, pages = inherited_rotate_doc("90")
    page = doc[0]
    with preserve_rotate_keys(doc, [0]):
        target = _target(page)  # search_for makes /Rotate explicit
    assert doc.xref_get_key(page.xref, "Rotate")[0] == "null"
    redact_areas(page, [target], fill=(0, 0, 0))
    assert doc.xref_get_key(page.xref, "Rotate")[0] == "null"
    doc.xref_set_key(pages, "Rotate", "180")
    assert doc[0].rotation == 180


def test_inherited_rotate_is_kept_when_the_check_fails():
    doc, _pages = inherited_rotate_doc("90", content=REFUSED)
    page = doc[0]
    with preserve_rotate_keys(doc, [0]):
        target = _target(page)
    with pytest.raises(RedactionVerificationError):
        redact_areas(page, [target])
    assert doc.xref_get_key(page.xref, "Rotate")[0] == "null"
    assert page.rotation == 90


def test_an_exception_midway_leaves_the_rotation_and_the_key():
    doc, _pages = inherited_rotate_doc("270")
    page = doc[0]
    with preserve_rotate_keys(doc, [0]):
        target = _target(page)

    def boom(*args, **kwargs):
        assert page.rotation == 0
        raise RuntimeError("apply failed")

    page.apply_redactions = boom
    # Any other exception is a refusal too, with the original kept as the
    # cause: the caller handles one type, and the message is the refusal's.
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [target])
    assert info.value.checks == ("error",)
    assert info.value.page_index == 0
    assert isinstance(info.value.__cause__, RuntimeError)
    assert str(info.value.__cause__) == "apply failed"
    assert "apply failed" not in str(info.value)
    assert page.rotation == 270
    assert doc.xref_get_key(page.xref, "Rotate")[0] == "null"


def test_geometry_refused_before_the_page_is_touched():
    doc = raw_rotate_doc("45")
    page = doc[0]
    contents = [doc.xref_stream(x) for x in page.get_contents()]
    with pytest.raises(UnsupportedPageGeometry):
        redact_areas(page, [(90, 80, 150, 110)])
    assert [doc.xref_stream(x) for x in page.get_contents()] == contents
    assert not list(page.annots())


@pytest.mark.parametrize("rects", [[], [(10, 10, 10, 20)], [(10, 10, 5, 20)],
                                   [(float("nan"), 0, 10, 10)],
                                   [(0, 0, float("inf"), 10)]])
def test_bad_rectangles_are_refused(rects):
    page = stream_doc(HEAD + b"72 700 Td (SECRET) Tj ET")[0]
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, rects)
    assert info.value.checks == ("error",)
    assert isinstance(info.value.__cause__, ValueError)
    assert _text(page) == "SECRET"


# ── the saved file ───────────────────────────────────────────────────────

def _redacted(doc_maker=None):
    doc = (doc_maker or (lambda: stream_doc(
        HEAD + b"72 700 Td (SECRET) Tj ET " + HEAD + b"72 600 Td (Other) Tj ET")))()
    page = doc[0]
    record = redact_areas(page, [_target(page)])
    return doc, record


def test_verify_saved_accepts_the_saved_redaction(tmp_path):
    doc, record = _redacted()
    take_final_snapshots(doc, [record])
    path = tmp_path / "out file ç.pdf"
    doc.save(path, garbage=4)
    verify_saved(path, [record])
    os.replace(path, tmp_path / "moved.pdf")  # closed: Windows can move it


def test_verify_saved_refuses_a_file_without_the_redaction(tmp_path):
    doc, record = _redacted()
    take_final_snapshots(doc, [record])
    original = stream_doc(HEAD + b"72 700 Td (SECRET) Tj ET " + HEAD
                          + b"72 600 Td (Other) Tj ET")
    path = tmp_path / "out.pdf"
    original.save(path)
    with pytest.raises(RedactionVerificationError) as info:
        verify_saved(path, [record])
    assert info.value.checks == ("saved",)
    os.remove(path)


def test_verify_saved_needs_the_final_snapshot(tmp_path):
    _doc, record = _redacted()
    with pytest.raises(RedactionVerificationError) as info:
        verify_saved(tmp_path / "never opened.pdf", [record])
    assert info.value.checks == ("final",)


def test_verify_saved_with_a_password(tmp_path):
    doc, record = _redacted()
    take_final_snapshots(doc, [record])
    path = tmp_path / "locked.pdf"
    doc.save(path, garbage=4, encryption=pymupdf.PDF_ENCRYPT_AES_256,
             user_pw="päss", owner_pw="owner")
    verify_saved(path, [record], password="päss")
    for wrong in (None, "wrong"):
        with pytest.raises(RedactionVerificationError) as info:
            verify_saved(path, [record], password=wrong)
        assert info.value.checks == ("password",)
    os.remove(path)


def test_verify_saved_finds_hidden_text_in_the_file(tmp_path):
    doc = stream_doc(b"/Span <</ActualText (SECRET)>> BDC " + HEAD
                     + b"72 700 Td (Other) Tj ET EMC")
    record = RedactionRecord(0, ((0, 0, 1, 1),), removed=("SECRET",))
    take_final_snapshots(doc, [record])
    path = tmp_path / "out.pdf"
    doc.save(path)
    with pytest.raises(RedactionVerificationError) as info:
        verify_saved(path, [record])
    assert info.value.checks == ("V6",)


def test_verify_saved_finds_private_data_in_the_file(tmp_path):
    doc = private_data_doc()
    record = RedactionRecord(0, ((0, 0, 1, 1),))
    take_final_snapshots(doc, [record])
    path = tmp_path / "out.pdf"
    doc.save(path)
    with pytest.raises(RedactionVerificationError) as info:
        verify_saved(path, [record])
    assert info.value.checks == ("private",)


def test_final_snapshot_is_taken_once_per_page():
    doc, record = _redacted()
    other = RedactionRecord(0, ((0, 0, 1, 1),))
    take_final_snapshots(doc, [record, other])
    assert record.final is other.final
    assert "".join(record.final.chars) == "Other"
