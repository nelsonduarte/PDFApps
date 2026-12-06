"""app.page_write: writing at a visible position lands there, upright, in
the 16 geometries and on a MediaBox off the origin; text refuses a
/UserUnit other than 1, images do not."""

import pymupdf
import pytest
from _redaction_fixtures import (
    GEOMETRIES,
    changed_outside,
    count_dark,
    geometry_doc,
    geometry_id,
    gray_render,
    grow,
    inherited_rotate_doc,
    media_offset_doc,
    pixels,
)

from app.page_geometry import PageGeometry, UnsupportedPageGeometry, UserUnitUnsupported
from app.page_write import (
    insert_htmlbox_visible,
    insert_image_visible,
    insert_text_visible,
    preserve_rotate_keys,
)
from app.redaction import snapshot_chars

UNIT_ONE = [g for g in GEOMETRIES if g[2] == 1]
UNIT_TWO = [g for g in GEOMETRIES if g[2] == 2]
ROTATIONS = [0, 90, 180, 270]


def _blank(geometry):
    doc = geometry_doc(*geometry, words=())
    page = doc[0]
    return doc, page, PageGeometry.from_page(page)


def _media_offset(rotation):
    page = media_offset_doc(rotation, words=())[0]
    return page, PageGeometry.from_page(page)


def _half_black():
    """20 x 10 pixels: the left half black, the right half white."""
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 20, 10), False)
    pix.set_rect(pix.irect, (255,))
    pix.set_rect(pymupdf.IRect(0, 0, 10, 10), (0,))
    return pix


def _check_text(page, geom):
    rotation = page.rotation
    point = (page.rect.width * 0.25, page.rect.height * 0.3)
    insert_text_visible(page, geom, point, "ABCDEFG", fontsize=20)
    assert page.rotation == rotation
    snap = snapshot_chars(page)
    assert "".join(snap.chars) == "ABCDEFG"
    first, last = snap.origin(0), snap.origin(len(snap) - 1)
    assert abs(first[0] - point[0]) < 0.5 and abs(first[1] - point[1]) < 0.5
    assert last[0] - first[0] > 50 and abs(last[1] - first[1]) < 0.5


def _check_htmlbox(page, geom):
    rotation = page.rotation
    vr = page.rect
    box = (vr.width * 0.1, vr.height * 0.75, vr.width * 0.1 + 300,
           vr.height * 0.75 + 60)
    insert_htmlbox_visible(page, geom, box, "<p>HTMLBOX</p>",
                           css="* {font-size: 20px;}")
    assert page.rotation == rotation
    snap = snapshot_chars(page)
    assert "".join(snap.chars) == "HTMLBOX"
    for i in range(len(snap)):
        x, y = snap.origin(i)
        assert box[0] <= x <= box[2] and box[1] <= y <= box[3]
    first, last = snap.origin(0), snap.origin(len(snap) - 1)
    assert last[0] - first[0] > 50 and abs(last[1] - first[1]) < 0.5


def _check_image(page, geom):
    rotation = page.rotation
    vr = page.rect
    box = (vr.width * 0.5, vr.height * 0.6, vr.width * 0.5 + 100,
           vr.height * 0.6 + 50)
    before = pixels(gray_render(page))
    insert_image_visible(page, geom, box, pixmap=_half_black(),
                         keep_proportion=False)
    assert page.rotation == rotation
    after = pixels(gray_render(page))
    left = (box[0] + 2, box[1] + 2, box[0] + 48, box[3] - 2)
    right = (box[0] + 52, box[1] + 2, box[2] - 2, box[3] - 2)
    assert count_dark(after, left) == 46 * 46
    assert count_dark(after, right) == 0
    assert changed_outside(before, after, grow(box, 1)) == 0


@pytest.mark.parametrize("geometry", UNIT_ONE, ids=geometry_id)
def test_text_starts_at_the_visible_point_and_runs_right(geometry):
    _doc, page, geom = _blank(geometry)
    _check_text(page, geom)


@pytest.mark.parametrize("geometry", UNIT_ONE, ids=geometry_id)
def test_htmlbox_lands_in_the_visible_box_and_runs_right(geometry):
    _doc, page, geom = _blank(geometry)
    _check_htmlbox(page, geom)


@pytest.mark.parametrize("geometry", GEOMETRIES, ids=geometry_id)
def test_image_fills_the_visible_box_upright(geometry):
    _doc, page, geom = _blank(geometry)
    _check_image(page, geom)


@pytest.mark.parametrize("check", [_check_text, _check_htmlbox, _check_image],
                         ids=["text", "htmlbox", "image"])
@pytest.mark.parametrize("rotation", ROTATIONS)
def test_media_box_off_the_origin(check, rotation):
    page, geom = _media_offset(rotation)
    check(page, geom)


def test_text_leaves_an_inherited_rotate_alone():
    # no toggle around insert_text: the raw key is not made explicit
    doc, _pages = inherited_rotate_doc("90", words=())
    page = doc[0]
    with preserve_rotate_keys(doc, [0]):
        geom = PageGeometry.from_page(page)
    assert doc.xref_get_key(page.xref, "Rotate")[0] == "null"
    insert_text_visible(page, geom, (100, 100), "ABC")
    assert doc.xref_get_key(page.xref, "Rotate")[0] == "null"


@pytest.mark.parametrize("geometry", UNIT_TWO, ids=geometry_id)
def test_text_and_htmlbox_refuse_a_user_unit(geometry):
    doc, page, geom = _blank(geometry)
    contents = [doc.xref_stream(x) for x in page.get_contents()]
    with pytest.raises(UserUnitUnsupported):
        insert_text_visible(page, geom, (100, 100), "ABC")
    with pytest.raises(UserUnitUnsupported):
        insert_htmlbox_visible(page, geom, (100, 100, 300, 200), "<p>ABC</p>")
    assert [doc.xref_stream(x) for x in page.get_contents()] == contents
    assert page.rotation == geometry[0]


def test_rotate_cannot_be_passed():
    _doc, page, geom = _blank((90, False, 1))
    with pytest.raises(TypeError, match="rotate is set from the page"):
        insert_text_visible(page, geom, (100, 100), "ABC", rotate=0)
    with pytest.raises(TypeError, match="rotate is set from the page"):
        insert_image_visible(page, geom, (100, 100, 200, 200),
                             pixmap=_half_black(), rotate=0)
    assert page.rotation == 90


def test_a_stale_geometry_is_refused():
    _doc, page, geom = _blank((90, False, 1))
    page.set_rotation(180)
    with pytest.raises(UnsupportedPageGeometry):
        insert_text_visible(page, geom, (100, 100), "ABC")
    with pytest.raises(UnsupportedPageGeometry):
        insert_htmlbox_visible(page, geom, (100, 100, 300, 200), "<p>ABC</p>")
    with pytest.raises(UnsupportedPageGeometry):
        insert_image_visible(page, geom, (100, 100, 200, 200),
                             pixmap=_half_black())
    assert page.rotation == 180
