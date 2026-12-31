"""app.page_geometry and the rotation helpers of app.page_write.

The oracle is MuPDF's own render: a box converted from the TextPage space
must hold every dark pixel of the word it came from, in all 16 geometries
(rotation x shifted CropBox x /UserUnit), on a page that is not square.
"""

from types import SimpleNamespace

import pymupdf
import pytest
from _redaction_fixtures import (
    GEOMETRIES,
    count_dark,
    geometry_doc,
    geometry_id,
    gray_render,
    grow,
    indirect_value_doc,
    inherited_rotate_doc,
    own_rotate,
    pixels,
    raw_rotate_doc,
)

from app.page_geometry import (
    PageGeometry,
    PdfSafetyError,
    UnsupportedPageGeometry,
    UserUnitUnsupported,
    annot_rect_to_visible,
    right_angle_rotation,
)
from app.page_write import preserve_rotate_keys, rotation_zero

ONLY_SECRET = (("SECRET", (150, 300)),)


def _close(a, b, tol=1e-6):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ── the matrix R against the render ──────────────────────────────────────

@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_converted_box_holds_every_dark_pixel_of_the_word(geometry):
    doc = geometry_doc(*geometry, words=ONLY_SECRET)
    page = doc[0]
    geom = PageGeometry.from_page(page)
    box = geom.rect_to_visible(page.search_for("SECRET")[0])
    rows = pixels(gray_render(page))
    total = count_dark(rows)
    assert total > 100
    assert count_dark(rows, grow(box, 1)) == total


@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_geometry_reads_the_unrotated_size_and_the_unit(geometry):
    rotation, crop, unit = geometry
    page = geometry_doc(*geometry)[0]
    geom = PageGeometry.from_page(page)
    width, height = (400, 600) if crop else (600, 800)
    assert (geom.rotation, geom.width, geom.height, geom.user_unit) == (
        rotation, width * unit, height * unit, float(unit))


@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_round_trip_of_points_and_rectangles(geometry):
    geom = PageGeometry.from_page(geometry_doc(*geometry)[0])
    for point in ((0, 0), (12.5, 30.25), (geom.width, geom.height)):
        assert _close(geom.point_to_textpage(geom.point_to_visible(point)), point)
        assert _close(geom.point_to_visible(geom.point_to_textpage(point)), point)
    rect = (10.0, 20.0, 110.5, 70.25)
    assert _close(geom.rect_to_textpage(geom.rect_to_visible(rect)), rect)
    vis = geom.rect_to_visible(rect)
    assert vis[0] < vis[2] and vis[1] < vis[3]
    # the visible rectangle has the same area: R is a rotation, no scale
    assert abs((vis[2] - vis[0]) * (vis[3] - vis[1]) - 100.5 * 50.25) < 1e-6


@pytest.mark.parametrize("rotation", [90, 270])
def test_direction_follows_the_rotation(rotation):
    geom = PageGeometry.from_page(geometry_doc(rotation, False, 1)[0])
    # a TextPage line running left to right runs down the screen at 90 and
    # up at 270
    assert _close(geom.dir_to_visible((1, 0)), (0, 1) if rotation == 90 else (0, -1))


def test_media_box_not_at_the_origin():
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    doc.xref_set_key(page.xref, "MediaBox", "[50 50 650 850]")
    page = doc[0]
    page.insert_text((150, 300), "SECRET", fontsize=14)
    page.set_rotation(90)
    page = doc[0]
    geom = PageGeometry.from_page(page)
    assert (geom.width, geom.height) == (600, 800)
    box = geom.rect_to_visible(page.search_for("SECRET")[0])
    rows = pixels(gray_render(page))
    total = count_dark(rows)
    assert total > 100 and count_dark(rows, grow(box, 1)) == total


def test_crop_box_beyond_the_media_box_is_cut_by_it():
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    doc.xref_set_key(page.xref, "CropBox", "[-50 -50 700 900]")
    geom = PageGeometry.from_page(doc[0])
    assert (geom.width, geom.height) == (600, 800)


# ── what from_page refuses and accepts ───────────────────────────────────

@pytest.mark.parametrize("value", ["45", "135", "-45", "90.5", "/Ninety"])
def test_rotate_that_is_not_a_multiple_of_90_is_refused(value):
    with pytest.raises(UnsupportedPageGeometry) as info:
        PageGeometry.from_page(raw_rotate_doc(value)[0])
    assert info.value.page_index == 0
    assert str(info.value).startswith("page 1: ")


def test_inherited_rotate_45_is_refused():
    doc, _pages = inherited_rotate_doc("45")
    with pytest.raises(UnsupportedPageGeometry):
        PageGeometry.from_page(doc[0])


def test_indirect_rotate_45_is_refused():
    with pytest.raises(UnsupportedPageGeometry):
        PageGeometry.from_page(indirect_value_doc("Rotate", "45")[0])


@pytest.mark.parametrize("value, expected", [("-90", 270), ("450", 90),
                                             ("90.0", 90), ("360", 0),
                                             ("180", 180)])
def test_rotate_that_normalises_is_accepted(value, expected):
    page = raw_rotate_doc(value)[0]
    assert PageGeometry.from_page(page).rotation == expected == page.rotation


def test_inherited_and_indirect_rotate_90_are_accepted():
    doc, _pages = inherited_rotate_doc("90")
    assert PageGeometry.from_page(doc[0]).rotation == 90
    assert PageGeometry.from_page(indirect_value_doc("Rotate", "90")[0]).rotation == 90


@pytest.mark.parametrize("value", ["0", "-1", "/Two"])
def test_user_unit_that_is_not_a_positive_number_is_refused(value):
    doc = raw_rotate_doc("0")
    doc.xref_set_key(doc[0].xref, "UserUnit", value)
    with pytest.raises(UnsupportedPageGeometry):
        PageGeometry.from_page(doc[0])


def test_indirect_user_unit_is_read():
    geom = PageGeometry.from_page(indirect_value_doc("UserUnit", "2")[0])
    assert (geom.user_unit, geom.width, geom.height) == (2.0, 1200, 1600)


def test_inherited_user_unit_is_ignored_as_mupdf_ignores_it():
    doc, pages = inherited_rotate_doc("0")
    doc.xref_set_key(pages, "UserUnit", "2")
    page = doc[0]
    geom = PageGeometry.from_page(page)
    assert geom.user_unit == 1.0
    assert (page.rect.width, page.rect.height) == (600, 800)


class _StubDoc:
    def __init__(self, rotate):
        self.rotate = rotate

    def xref_get_key(self, xref, key):
        if key == "Rotate" and self.rotate is not None:
            return ("int", str(self.rotate))
        return ("null", "null")


class _StubPage:
    """What from_page reads, where PyMuPDF's readings (page.rotation,
    page.rect) need not agree with the raw keys and the boxes: what a
    future PyMuPDF might report, which this module does not trust."""

    number = 0
    xref = 5

    def __init__(self, rect, crop=(0, 0, 600, 800), media=(0, 0, 600, 800),
                 *, rotate=None, rotation=0):
        self.parent = _StubDoc(rotate)
        self.rotation = rotation
        self.rect = pymupdf.Rect(rect)
        self.cropbox = pymupdf.Rect(crop)
        self.mediabox = pymupdf.Rect(media)


def test_stub_page_that_agrees_is_accepted():
    geom = PageGeometry.from_page(_StubPage((0, 0, 600, 800)))
    assert (geom.width, geom.height) == (600, 800)
    geom = PageGeometry.from_page(_StubPage((0, 0, 800, 600), rotate=90,
                                            rotation=90))
    assert (geom.rotation, geom.width, geom.height) == (90, 600, 800)


def test_raw_rotate_45_is_refused_even_if_page_rotation_agrees():
    with pytest.raises(UnsupportedPageGeometry):
        PageGeometry.from_page(_StubPage((0, 0, 600, 800), rotate=45,
                                         rotation=45))


def test_raw_rotate_that_page_rotation_does_not_report_is_refused():
    # the 45-degree pattern of 1.28.2: page.rect rotated, rotation 0
    with pytest.raises(UnsupportedPageGeometry):
        PageGeometry.from_page(_StubPage((0, 0, 800, 600), rotate=90,
                                         rotation=0))


@pytest.mark.parametrize("rect, crop", [
    ((0, 0, 800, 600), (0, 0, 600, 800)),   # rotated rect, rotation 0
    ((0, 0, 1200, 1600), (0, 0, 600, 800)),  # scaled by a unit not read
    ((10, 0, 610, 800), (0, 0, 600, 800)),   # rect not at the origin
    ((0, 0, 600, 800), (700, 0, 800, 800)),  # CropBox outside the MediaBox
])
def test_page_rect_that_disagrees_with_the_boxes_is_refused(rect, crop):
    with pytest.raises(UnsupportedPageGeometry):
        PageGeometry.from_page(_StubPage(rect, crop))


# ── right_angle_rotation: the rotation alone, as from_page reads it ──────

def _refused(read, page):
    with pytest.raises(UnsupportedPageGeometry) as info:
        read(page)
    return info.value.page_index, info.value.reason


_REFUSED_PAGES = {
    "45": lambda: raw_rotate_doc("45")[0],
    "135": lambda: raw_rotate_doc("135")[0],
    "-45": lambda: raw_rotate_doc("-45")[0],
    "90.5": lambda: raw_rotate_doc("90.5")[0],
    "/Ninety": lambda: raw_rotate_doc("/Ninety")[0],
    "inherited 45": lambda: inherited_rotate_doc("45")[0][0],
    "indirect 45": lambda: indirect_value_doc("Rotate", "45")[0],
    "45 agreed": lambda: _StubPage((0, 0, 600, 800), rotate=45, rotation=45),
    "90 read as 0": lambda: _StubPage((0, 0, 800, 600), rotate=90, rotation=0),
}


@pytest.mark.parametrize("case", sorted(_REFUSED_PAGES))
def test_right_angle_rotation_refuses_with_the_reasons_of_from_page(case):
    page = _REFUSED_PAGES[case]()
    assert (_refused(right_angle_rotation, page)
            == _refused(PageGeometry.from_page, page))


def test_right_angle_rotation_reasons():
    assert _refused(right_angle_rotation, raw_rotate_doc("45")[0]) == (
        0, "/Rotate 45")
    assert _refused(right_angle_rotation, raw_rotate_doc("/Ninety")[0]) == (
        0, "unreadable Rotate /Ninety")
    assert _refused(right_angle_rotation, _REFUSED_PAGES["90 read as 0"]()) == (
        0, "/Rotate 90 read as 0")


@pytest.mark.parametrize("value, expected", [("-90", 270), ("450", 90),
                                             ("90.0", 90), ("360", 0),
                                             ("180", 180), ("0", 0)])
def test_right_angle_rotation_normalises_as_from_page(value, expected):
    page = raw_rotate_doc(value)[0]
    assert right_angle_rotation(page) == expected
    assert PageGeometry.from_page(page).rotation == expected


def test_right_angle_rotation_reads_inherited_and_indirect_values():
    doc, _pages = inherited_rotate_doc("270")
    assert right_angle_rotation(doc[0]) == 270
    assert right_angle_rotation(indirect_value_doc("Rotate", "90")[0]) == 90
    blank = pymupdf.open()
    assert right_angle_rotation(blank.new_page()) == 0


def test_right_angle_rotation_ignores_what_a_rotation_does_not_need():
    """from_page refuses these; a rotation does not depend on them."""
    doc = raw_rotate_doc("90")
    doc.xref_set_key(doc[0].xref, "UserUnit", "/Two")
    assert right_angle_rotation(doc[0]) == 90
    stub = _StubPage((10, 0, 610, 800))
    assert right_angle_rotation(stub) == 0
    for page in (doc[0], stub):
        with pytest.raises(UnsupportedPageGeometry):
            PageGeometry.from_page(page)


def test_from_page_still_reads_both_keys_before_checking_either():
    """Its reason when /Rotate and /UserUnit are both wrong is the
    unreadable /UserUnit, as before right_angle_rotation was split out."""
    doc = raw_rotate_doc("45")
    doc.xref_set_key(doc[0].xref, "UserUnit", "/Two")
    assert _refused(PageGeometry.from_page, doc[0]) == (
        0, "unreadable UserUnit /Two")
    doc = raw_rotate_doc("/Ninety")
    doc.xref_set_key(doc[0].xref, "UserUnit", "/Two")
    assert _refused(PageGeometry.from_page, doc[0]) == (
        0, "unreadable Rotate /Ninety")


def test_safety_errors_are_not_value_errors_and_carry_only_the_page():
    assert not issubclass(PdfSafetyError, ValueError)
    assert issubclass(UnsupportedPageGeometry, PdfSafetyError)
    assert issubclass(UserUnitUnsupported, PdfSafetyError)
    exc = UserUnitUnsupported(2, "/UserUnit 2")
    assert (exc.page_index, exc.reason, str(exc)) == (2, "/UserUnit 2",
                                                     "page 3: /UserUnit 2")
    assert str(PdfSafetyError(0)) == "page 1"


def test_require_unit_scale():
    PageGeometry(0, 600, 800, 1.0).require_unit_scale(0)
    with pytest.raises(UserUnitUnsupported) as info:
        PageGeometry(0, 1200, 1600, 2.0).require_unit_scale(4)
    assert info.value.page_index == 4


# ── annotations read back: the other matrix ──────────────────────────────

@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_annotation_rect_read_back_maps_to_the_visible_box(geometry):
    doc = geometry_doc(*geometry)
    page = doc[0]
    geom = PageGeometry.from_page(page)
    target = page.search_for("SECRET")[0]
    annot = page.add_highlight_annot(target)
    want = geom.rect_to_visible(target)
    got = annot_rect_to_visible(page, annot.rect)
    # a highlight's rect is a few unscaled points wider than its quad
    tol = 6 * geom.user_unit
    assert all(abs(g - w) < tol for g, w in zip(got, want)), (got, want)


# ── rotation_zero and preserve_rotate_keys ───────────────────────────────

def test_rotation_zero_sets_zero_and_restores():
    page = geometry_doc(90, True, 1)[0]
    with rotation_zero(page) as saved:
        assert (saved, page.rotation) == (90, 0)
    assert page.rotation == 90


def _boom():
    # Raised from a call, not by a bare ``raise`` in the ``with``: CodeQL's
    # control flow does not see pytest.raises swallow the exception, so it
    # took the asserts after such a block for unreachable code.
    raise RuntimeError("boom")


def test_rotation_zero_restores_after_an_exception():
    page = geometry_doc(270, False, 1)[0]
    with pytest.raises(RuntimeError), rotation_zero(page):
        _boom()
    assert page.rotation == 270


def test_preserve_rotate_keys_gives_the_inheritance_back():
    doc, pages = inherited_rotate_doc("90")
    page = doc[0]
    with preserve_rotate_keys(doc, [0]):
        with rotation_zero(page):
            pass
        assert doc.xref_get_key(page.xref, "Rotate") == ("int", "90")
    assert not own_rotate(doc)
    assert page.rotation == 90
    # the page follows its /Pages node again (A15)
    doc.xref_set_key(pages, "Rotate", "180")
    assert doc[0].rotation == 180


def test_preserve_rotate_keys_survives_a_save():
    doc, pages = inherited_rotate_doc("90")
    with preserve_rotate_keys(doc, [0, 0]):
        doc[0].get_text()
    saved = pymupdf.open("pdf", doc.tobytes(garbage=4))
    assert not own_rotate(saved)
    assert saved[0].rotation == 90
    pages = int(saved.xref_get_key(saved[0].xref, "Parent")[1].split()[0])
    saved.xref_set_key(pages, "Rotate", "270")
    assert saved[0].rotation == 270


def test_preserve_rotate_keys_restores_after_an_exception():
    doc, _pages = inherited_rotate_doc("90")
    with pytest.raises(RuntimeError), preserve_rotate_keys(doc, [0]):
        doc[0].set_rotation(180)
        _boom()
    assert not own_rotate(doc)
    assert doc[0].rotation == 90


# A null too, if the page came with it: the raw value is not ours to judge.
@pytest.mark.parametrize("value", ["270", "-90", "450", "90.5", "/Ninety",
                                   "null", "a reference"])
def test_preserve_rotate_keys_keeps_the_value_of_the_page(value):
    doc = (indirect_value_doc("Rotate", "90") if value == "a reference"
           else raw_rotate_doc(value))
    written = doc.xref_object(doc.page_xref(0))
    assert own_rotate(doc)
    with preserve_rotate_keys(doc, [0]):
        doc[0].set_rotation(180)
        assert doc.xref_object(doc.page_xref(0)) != written
    assert doc.xref_object(doc.page_xref(0)) == written


class _Doc:
    """Two pages, the second with its own /Rotate 90; the first cannot be
    changed. ``keys`` has the pages with a key only, and ``writes`` what
    each was asked to become, None for no key."""

    def __init__(self, first):
        self.keys = {11: ("int", "90")} | ({10: first} if first else {})
        self.writes = []
        self.this = self

    def page_xref(self, index):
        return 10 + index

    def xref_get_keys(self, xref):
        return ["Type", "Rotate"] if xref in self.keys else ["Type"]

    def xref_get_key(self, xref, key):
        return self.keys.get(xref, ("null", "null"))

    def xref_set_key(self, xref, key, value):
        self.writes.append((xref, value))
        if xref == 10:
            raise OSError("first page")
        self.keys[xref] = ("int", value)

    # MuPDF's own document, where a key is deleted
    def pdf_specifics(self):
        return self

    def pdf_load_object(self, xref):
        return SimpleNamespace(
            pdf_dict_dels=lambda key: self.xref_set_key(xref, key, None))


@pytest.mark.parametrize("first, back", [(None, None), (("int", "270"), "270")],
                         ids=["inherited", "own"])
def test_preserve_rotate_keys_restores_every_page_then_raises_the_first_error(
        first, back):
    doc = _Doc(first)
    restoring = preserve_rotate_keys(doc, [0, 1])
    with pytest.raises(OSError, match="first page"), restoring:
        doc.keys = {10: ("int", "0"), 11: ("int", "0")}
    assert doc.writes == [(10, back), (11, "90")]
    assert doc.keys[11] == ("int", "90")


class _NoPageChanges(_Doc):
    """As ``_Doc``, but neither page can be changed."""

    def xref_set_key(self, xref, key, value):
        self.writes.append((xref, value))
        raise OSError(f"page of object {xref}")


@pytest.mark.parametrize("first", [None, ("int", "270")],
                         ids=["inherited", "own"])
def test_when_two_pages_fail_the_first_error_is_raised(first):
    doc = _NoPageChanges(first)
    restoring = preserve_rotate_keys(doc, [0, 1])
    with pytest.raises(OSError, match="page of object 10"), restoring:
        doc.keys = {10: ("int", "0"), 11: ("int", "0")}
    assert [xref for xref, _value in doc.writes] == [10, 11]
