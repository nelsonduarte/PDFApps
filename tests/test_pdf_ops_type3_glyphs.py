"""Compress keeps the glyphs of the Type 3 fonts, an emoji in colour among
them, and still shrinks the other images.

``app.pdf_ops.type3_glyphs`` reads the glyphs before the images of a
document are rewritten and puts them back afterwards. The first tests go
through ``_compress_pdf``, with Ghostscript and pikepdf disabled, so the
output is that of PyMuPDF, saved with ``garbage=4`` and opened again. The
others call ``shrink_images`` itself.

Every page has two glyphs, "ab", in its upper half and, in most, a photo in
the lower one. What is compared is the page as drawn.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pymupdf
import pytest
from test_pdf_ops_image_rewrite import (  # noqa: F401
    LEVELS,
    MAX_BLOCK_DIFF,
    PAGE,
    SIDE,
    WIDE,
    _add,
    _draw,
    _icc,
    _image,
    _key,
    _samples,
    _save,
    _worst_blocks,
    compress,
    document,
)

from app.pdf_ops import type3_glyphs
from app.pdf_ops.image_rewrite import shrink_images
from app.pdf_ops.type3_glyphs import _called, save_glyphs

GLYPHS = pymupdf.Rect(0, 0, PAGE, 52)
FIRST_GLYPH = pymupdf.Rect(10, 10, 48, 50)
SECOND_GLYPH = pymupdf.Rect(50, 10, 90, 50)
TEXT = b"BT /F1 40 Tf 10 50 Td (ab) Tj ET "
PHOTO = b"q 80 0 0 40 10 5 cm /Photo Do Q "

LINES = b"1 0 0 0 1 1 d1 .1 .1 .6 .6 re f"
IMAGE = b"1 0 d0 q .9 0 0 .9 0 0 cm /Im Do Q"
FORM = b"1 0 d0 /Fm Do"
PATTERN = b"1 0 d0 /Pattern cs /P scn .1 .1 .8 .8 re f"
NAMED_SPACE = b"1 0 d0 /C cs 1 0 0 scn .1 .1 .6 .6 re f"
GRAPHICS_STATE = b"1 0 d0 /G gs 1 0 0 rg .1 .1 .6 .6 re f"
CAL_RGB = "/ColorSpace<</C[/CalRGB<</WhitePoint[.95 1 1.09]>>]>>"
CAL_GRAY = "/ColorSpace<</C[/CalGray<</WhitePoint[.95 1 1.09]>>]>>"
TRANSPARENT = "/ExtGState<</G<</ca .5>>>>"


# ── documents ────────────────────────────────────────────────────────────


def _inline_image(keys: bytes) -> bytes:
    """A glyph with an image of 100 x 100 pixels within the stream."""
    samples = bytes((2 * x + y) % 256 for y in range(100) for x in range(100))
    return (b"1 0 d0 q .9 0 0 .9 0 0 cm BI /W 100 /H 100 /BPC 8 " + keys
            + b" ID " + samples + b" EI Q")


def _glyph(doc: pymupdf.Document, content: bytes) -> str:
    return f"{_add(doc, '<<>>', content)} 0 R"


def _font(first: str, second: str, resources: str = "") -> str:
    """A Type 3 font with the glyphs a and b, as PDF source."""
    return ("<</Type/Font/Subtype/Type3/FontBBox[0 0 1 1]"
            "/FontMatrix[1 0 0 1 0 0]/FirstChar 97/LastChar 98/Widths[1 1]"
            "/Encoding<</Type/Encoding/Differences[97/a/b]>>"
            f"/CharProcs<</a {first}/b {second}>>{resources}>>")


def _emoji(doc: pymupdf.Document) -> int:
    return _image(doc, "/DeviceRGB", _samples(3))


def _emoji_mask(doc: pymupdf.Document) -> int:
    return _add(doc, f"<</Type/XObject/Subtype/Image/Width {SIDE}/Height {SIDE}"
                     "/BitsPerComponent 1/ImageMask true>>",
                bytes(0xF0 if row % 80 < 40 else 0x3C for row in range(SIDE)
                      for _ in range(SIDE // 8)))


def _emoji_form(doc: pymupdf.Document, resources: str | None = None) -> int:
    if resources is None:
        resources = f"/Resources<</XObject<</Im {_emoji(doc)} 0 R>>>>"
    return _add(doc, "<</Type/XObject/Subtype/Form/BBox[0 0 1 1]"
                     f"{resources}>>", b"q .9 0 0 .9 0 0 cm /Im Do Q")


def _emoji_pattern(doc: pymupdf.Document) -> int:
    return _add(doc, "<</PatternType 1/PaintType 1/TilingType 1/BBox[0 0 .4 .4]"
                     "/XStep .4/YStep .4/Resources<</XObject<</Im"
                     f" {_emoji(doc)} 0 R>>>>>>",
                b"q .3 0 0 .3 0 0 cm /Im Do Q")


def _numbered(doc: pymupdf.Document, first: bytes, second: bytes,
              resources: str = "") -> str:
    """A font that is an object, with two glyphs that are too."""
    font = _font(_glyph(doc, first), _glyph(doc, second), resources)
    return f"{_add(doc, font)} 0 R"


def _photo(doc: pymupdf.Document) -> int:
    return _image(doc, _icc(doc, WIDE, 3), _samples(3))


def _page(doc: pymupdf.Document, font: str, *, photo: int | None = None,
          xobjects: str = "", resources: str = "", contents: bytes = TEXT) -> None:
    """A page with the two glyphs of *font*, given as the value of /F1."""
    if photo is not None:
        contents += PHOTO
        xobjects += f"/Photo {photo} 0 R"
    page = doc.new_page(width=PAGE, height=PAGE)
    # Not compressed, so that the result is smaller even where no image is.
    stream = _add(doc, "<<>>", contents + b" " * 4000, raw=True)
    doc.xref_set_key(page.xref, "Contents", f"{stream} 0 R")
    doc.xref_set_key(page.xref, "Resources", f"<</Font<</F1 {font}>>"
                                             f"/XObject<<{xobjects}>>{resources}>>")


# Fonts that are put back, each with something else that a glyph calls.
KEPT: dict[str, Callable[[pymupdf.Document], str]] = {
    "image": lambda doc: _numbered(
        doc, IMAGE, LINES, f"/Resources<</XObject<</Im {_emoji(doc)} 0 R>>>>"),
    "image, second glyph": lambda doc: _numbered(
        doc, LINES, IMAGE, f"/Resources<</XObject<</Im {_emoji(doc)} 0 R>>>>"),
    "image mask": lambda doc: _numbered(
        doc, b"1 0 0 0 1 1 d1" + IMAGE[6:], LINES,
        f"/Resources<</XObject<</Im {_emoji_mask(doc)} 0 R>>>>"),
    "form": lambda doc: _numbered(
        doc, FORM, FORM, f"/Resources<</XObject<</Fm {_emoji_form(doc)} 0 R>>>>"),
    "tiling pattern": lambda doc: _numbered(
        doc, PATTERN, LINES,
        f"/Resources<</Pattern<</P {_emoji_pattern(doc)} 0 R>>>>"),
    "colour space": lambda doc: _numbered(
        doc, NAMED_SPACE, LINES, f"/Resources<<{CAL_RGB}>>"),
    "inline image": lambda doc: _numbered(
        doc, _inline_image(b"/CS /G"), LINES, "/Resources<<>>"),
    "inline image, no resources": lambda doc: _numbered(
        doc, _inline_image(b"/CS /G"), LINES),
    "inline image in a colour space": lambda doc: _numbered(
        doc, _inline_image(b"/CS /C"), LINES, f"/Resources<<{CAL_GRAY}>>"),
}


def _refused_inline_font(doc: pymupdf.Document) -> None:
    _page(doc, _font(_glyph(doc, LINES), _glyph(doc, IMAGE),
                     f"/Resources<</XObject<</Im {_emoji(doc)} 0 R>>>>"),
          photo=_photo(doc))


def _refused_no_resources(doc: pymupdf.Document) -> None:
    _page(doc, _numbered(doc, IMAGE, LINES), photo=_photo(doc),
          xobjects=f"/Im {_emoji(doc)} 0 R")


def _refused_pattern_of_the_page(doc: pymupdf.Document) -> None:
    _page(doc, _numbered(doc, PATTERN, LINES), photo=_photo(doc),
          resources=f"/Pattern<</P {_emoji_pattern(doc)} 0 R>>")


def _refused_colour_space_of_the_page(doc: pymupdf.Document) -> None:
    _page(doc, _numbered(doc, _inline_image(b"/CS /C"), LINES),
          photo=_photo(doc), resources=CAL_GRAY)


def _refused_form_without_resources(doc: pymupdf.Document) -> None:
    """The form takes the image from the /Resources of the font."""
    _page(doc, _numbered(doc, FORM, LINES, "/Resources<</XObject<</Fm"
                         f" {_emoji_form(doc, '')} 0 R/Im {_emoji(doc)} 0 R>>>>"),
          photo=_photo(doc))


def _refused_glyph_without_a_number(doc: pymupdf.Document) -> None:
    font = _font("null", _glyph(doc, IMAGE),
                 f"/Resources<</XObject<</Im {_emoji(doc)} 0 R>>>>")
    _page(doc, f"{_add(doc, font)} 0 R", photo=_photo(doc))


def _refused_glyph_not_a_stream(doc: pymupdf.Document) -> None:
    font = _font(f"{_add(doc, '<</X 1>>')} 0 R", _glyph(doc, IMAGE),
                 f"/Resources<</XObject<</Im {_emoji(doc)} 0 R>>>>")
    _page(doc, f"{_add(doc, font)} 0 R", photo=_photo(doc))


REFUSED = {name.removeprefix("_refused_"): build
           for name, build in list(globals().items())
           if name.startswith("_refused_")}


# ── what is compared ─────────────────────────────────────────────────────


def _pixels(page: pymupdf.Page, clip: pymupdf.Rect | None = None) -> bytes:
    """MuPDF keeps the fonts it has drawn, and finds one written within a
    page by what is in it: without a clean store, the glyphs of one document
    can be drawn in another."""
    pymupdf.TOOLS.store_shrink(100)
    return page.get_pixmap(dpi=144, alpha=False, clip=clip).samples


def _is_drawn(page: pymupdf.Page, clip: pymupdf.Rect) -> bool:
    return any(sample < 200 for sample in _pixels(page, clip))


def _assert_same_glyphs(before: pymupdf.Document, after: pymupdf.Document) -> None:
    assert len(before) == len(after)
    for old, new in zip(before, after):
        assert _is_drawn(old, FIRST_GLYPH) or _is_drawn(old, SECOND_GLYPH)
        assert _pixels(old, GLYPHS) == _pixels(new, GLYPHS)
        assert old.get_text() == new.get_text() == "ab\n"


def _image_xrefs(doc: pymupdf.Document) -> list[int]:
    return [xref for xref in range(1, doc.xref_length())
            if _key(doc, xref, "Subtype") == "/Image"]


def _image_data(doc: pymupdf.Document) -> list[bytes]:
    return sorted(doc.xref_stream_raw(xref) for xref in _image_xrefs(doc))


def _photo_xref(doc: pymupdf.Document, page: int = 0) -> int:
    """The image drawn in the lower half; MuPDF gives it another name."""
    (xref,) = {info["xref"] for info in doc[page].get_image_info(xrefs=True)
               if info["bbox"][1] > GLYPHS.y1}
    return xref


def _assert_smaller_photo(before: pymupdf.Document, after: pymupdf.Document) -> None:
    old, new = _photo_xref(before), _photo_xref(after)
    assert _key(after, new, "Filter") == "/DCTDecode"
    assert _key(after, new, "ColorSpace") == "/DeviceRGB"
    assert (len(after.xref_stream_raw(new))
            < len(before.xref_stream_raw(old)) // 4)
    assert max(_worst_blocks(_draw(before), _draw(after))) <= MAX_BLOCK_DIFF


# ── through _compress_pdf ────────────────────────────────────────────────


@pytest.mark.parametrize("level", LEVELS)
def test_an_emoji_in_colour_is_drawn_as_before(tmp_path: Path, compress,  # noqa: F811
                                               level):
    source = _save(tmp_path / "emoji é.pdf",
                   lambda doc: _page(doc, KEPT["image"](doc)))

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _is_drawn(before[0], FIRST_GLYPH)
        _assert_same_glyphs(before, after)
        assert _image_data(before) == _image_data(after)


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("kind", sorted(KEPT))
def test_the_photo_shrinks_and_the_glyphs_stay(tmp_path, compress, kind,  # noqa: F811
                                               level):
    source = _save(tmp_path / "source.pdf", lambda doc: _page(
        doc, KEPT[kind](doc), photo=_photo(doc)))

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        _assert_same_glyphs(before, after)
        _assert_smaller_photo(before, after)
        assert len(_image_xrefs(before)) == len(_image_xrefs(after))


def test_a_font_that_two_pages_and_a_form_use(tmp_path, compress):  # noqa: F811
    def build(doc: pymupdf.Document) -> None:
        font = KEPT["image"](doc)
        photo = _photo(doc)
        _page(doc, font, photo=photo)
        _page(doc, font, photo=photo)
        form = _add(doc, f"<</Type/XObject/Subtype/Form/BBox[0 0 {PAGE} {PAGE}]"
                         f"/Resources<</Font<</F1 {font}>>>>>>", TEXT)
        _page(doc, "null", photo=photo, xobjects=f"/Text {form} 0 R",
              contents=b"/Text Do ")

    source = _save(tmp_path / "shared.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        _assert_same_glyphs(before, after)
        _assert_smaller_photo(before, after)


@pytest.mark.parametrize("kind", sorted(REFUSED))
def test_no_image_is_rewritten_when_a_glyph_could_not_be_put_back(
        tmp_path, compress, kind):  # noqa: F811
    source = _save(tmp_path / "source.pdf", REFUSED[kind])

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        _assert_same_glyphs(before, after)
        assert _pixels(before[0]) == _pixels(after[0])
        assert _image_data(before) == _image_data(after)


LINES_ONLY: dict[str, Callable[[pymupdf.Document], str]] = {
    "own resources": lambda doc: _numbered(doc, LINES, LINES, "/Resources<<>>"),
    "no resources": lambda doc: _numbered(doc, LINES, LINES),
    "graphics state of the page": lambda doc: _numbered(doc, GRAPHICS_STATE,
                                                        LINES),
    "within the page": lambda doc: _font(_glyph(doc, LINES), _glyph(doc, LINES),
                                         "/Resources<<>>"),
}


@pytest.mark.parametrize("kind", sorted(LINES_ONLY))
def test_a_font_with_only_lines_does_not_keep_the_photo_as_it_was(
        tmp_path, compress, kind):  # noqa: F811
    source = _save(tmp_path / "lines.pdf", lambda doc: _page(
        doc, LINES_ONLY[kind](doc), photo=_photo(doc), resources=TRANSPARENT))

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        _assert_same_glyphs(before, after)
        _assert_smaller_photo(before, after)


# ── shrink_images ────────────────────────────────────────────────────────


def _shrink(doc: pymupdf.Document) -> pymupdf.Document:
    """*doc* after shrink_images, saved as Compress does and opened again."""
    shrink_images(doc, dpi=150, quality=65)
    return pymupdf.open("pdf", doc.tobytes(garbage=4, deflate=True,
                                           use_objstms=True))


@pytest.fixture
def rewrites(monkeypatch: pytest.MonkeyPatch) -> list[pymupdf.Document]:
    """The documents given to PyMuPDF, which here does not rewrite them."""
    calls: list[pymupdf.Document] = []
    monkeypatch.setattr(pymupdf.Document, "rewrite_images",
                        lambda doc, **_options: calls.append(doc))
    return calls


def test_what_a_page_shares_with_a_glyph(document):  # noqa: F811
    """The glyph keeps the image and the form as they were. The page gets a
    new image, and calls the same form."""
    def build(doc: pymupdf.Document) -> None:
        image, form = _photo(doc), _emoji_form(doc)
        font = _numbered(doc, IMAGE, FORM, "/Resources<</XObject<</Im"
                                           f" {image} 0 R/Fm {form} 0 R>>>>")
        _page(doc, font, photo=image)
        _page(doc, font, xobjects=f"/Fm {form} 0 R",
              contents=TEXT + b"q 80 0 0 40 10 5 cm /Fm Do Q ")

    doc = document(build)
    before = document(build)

    with _shrink(doc) as after:
        _assert_same_glyphs(before, after)
        _assert_smaller_photo(before, after)
        assert _pixels(before[1]) == _pixels(after[1])


def test_the_photo_is_not_kept_twice_in_resources_that_a_font_shares(
        document):  # noqa: F811
    """The /Resources of the page are those of the font, which only calls one
    of the two images in them."""
    def build(doc: pymupdf.Document) -> None:
        photo, emoji, shared = _photo(doc), _emoji(doc), doc.get_new_xref()
        font = _numbered(doc, IMAGE, LINES, f"/Resources {shared} 0 R")
        doc.update_object(shared, f"<</Font<</F1 {font}>>/XObject<</Im {emoji}"
                                  f" 0 R/Photo {photo} 0 R>>/ProcSet[/PDF]>>")
        _page(doc, font, photo=photo)
        doc.xref_set_key(doc[0].xref, "Resources", f"{shared} 0 R")

    doc = document(build)
    before = document(build)

    with _shrink(doc) as after:
        _assert_same_glyphs(before, after)
        _assert_smaller_photo(before, after)
        assert len(_image_xrefs(after)) == 2


def test_a_glyph_is_put_back_byte_by_byte(document):  # noqa: F811
    """The filters and the other keys of its dictionary included."""
    def build(doc: pymupdf.Document) -> None:
        font = KEPT["form"](doc)
        _page(doc, font, photo=_photo(doc))
        glyph = int(_key(doc, int(font.split()[0]), "CharProcs/a").split()[0])
        stored = FORM.hex().encode() + b">"
        doc.update_stream(glyph, stored, compress=0)
        doc.update_object(glyph, "<</Filter/ASCIIHexDecode/Note(a\\)\\377)"
                                 f"/Length {len(stored)}>>")

    doc = document(build)
    before = {xref: (doc.xref_object(xref), doc.xref_stream_raw(xref))
              for xref in range(1, doc.xref_length())
              if _key(doc, xref, "Type") != "/Page"}

    shrink_images(doc, dpi=150, quality=65)

    assert {xref: (doc.xref_object(xref), doc.xref_stream_raw(xref))
            for xref in before} == before


def test_a_name_that_only_the_page_has_is_not_put_back(document, rewrites):  # noqa: F811
    """PyMuPDF does not draw such a glyph, and other readers look the name up
    in the page, whose /Resources would be rewritten."""
    def build(doc: pymupdf.Document) -> None:
        _page(doc, _numbered(doc, IMAGE, LINES, "/Resources<</XObject<<>>>>"),
              xobjects=f"/Im {_emoji(doc)} 0 R")

    doc = document(build)

    assert save_glyphs(doc) is None
    shrink_images(doc, dpi=150, quality=65)
    assert rewrites == []


@pytest.mark.parametrize("resources", ["", "/Resources<<>>"])
def test_a_font_within_a_page_needs_its_own_resources(document, rewrites,  # noqa: F811
                                                      resources):
    """Also one with only lines: without them, it takes those of the page,
    which it is a part of."""
    doc = document(lambda doc: _page(doc, _font(
        _glyph(doc, LINES), _glyph(doc, LINES), resources)))

    shrink_images(doc, dpi=150, quality=65)

    assert rewrites == ([doc] if resources else [])


def test_an_object_that_cannot_be_read_does_not_stop_the_rest(document):  # noqa: F811
    def build(doc: pymupdf.Document) -> None:
        _page(doc, KEPT["image"](doc), photo=_photo(doc))
        _add(doc, "<</Type/Broken>>")

    before = document(build)
    broken = before.tobytes().replace(b"<</Type/Broken>>", b"<</Type/Broken) ")

    with pymupdf.open("pdf", broken) as doc:
        with pytest.raises(RuntimeError):
            for xref in range(1, doc.xref_length()):
                doc.xref_object(xref)
        with _shrink(doc) as after:
            _assert_same_glyphs(before, after)
            _assert_smaller_photo(before, after)


# ── names in a content stream ────────────────────────────────────────────


@pytest.mark.parametrize(("content", "expected"), [
    (b"q /Im Do Q", {("XObject", "Im")}),
    (b"/Im % a comment\r\n\tDo", {("XObject", "Im")}),
    (b"/F 1.5 Tf /G gs /S sh", {("Font", "F"), ("ExtGState", "G"),
                                ("Shading", "S")}),
    (b"/C cs 1 0 0 scn 0 0 /P SCN", {("ColorSpace", "C"), ("Pattern", "P")}),
    (b"/OC /Layer BDC EMC", {("Properties", "Layer")}),
    (b"BI /W 1 /CS /C ID x EI", {("ColorSpace", "C")}),
    (b"BI/CS[/I /C 1 <00>]ID x EI", {("ColorSpace", "C")}),
    (b"/DeviceRGB cs /Pattern CS BI /CS /RGB ID x EI", set()),
    (b"/RGB cs", {("ColorSpace", "RGB")}),
    (b"/ImDo /Im Done", set()),
])
def test_the_names_that_a_content_stream_calls(content, expected):
    assert _called(content) == expected


# ── further in, and fonts that are easy to miss ──────────────────────────


def _calling(xobject: int) -> str:
    return f"/Resources<</XObject<</Im {xobject} 0 R>>>>"


class Shared(NamedTuple):
    """A font, and what a page has to have to draw a part of its glyph."""

    font: str
    contents: bytes
    xobjects: str = ""
    resources: str = ""


def _inner_form(doc: pymupdf.Document) -> Shared:
    """The glyph draws it from within another form, and eight times as large
    as the page does."""
    inner = _add(doc, "<</Type/XObject/Subtype/Form/BBox[0 0 4 4]"
                      f"{_calling(_emoji(doc))}>>", b"q 4 0 0 4 0 0 cm /Im Do Q")
    outer = _add(doc, "<</Type/XObject/Subtype/Form/BBox[0 0 1 1]"
                      f"{_calling(inner)}>>", b"q .2 0 0 .2 .1 .1 cm /Im Do Q")
    return Shared(
        _numbered(doc, FORM, LINES, f"/Resources<</XObject<</Fm {outer} 0 R>>>>"),
        b"q 1 0 0 1 10 5 cm /Inner Do Q ", xobjects=f"/Inner {inner} 0 R")


def _pattern(doc: pymupdf.Document) -> Shared:
    """Its tiles have less than half a point on the page, and 16 in the glyph."""
    pattern = f"/Pattern<</P {_emoji_pattern(doc)} 0 R>>"
    return Shared(_numbered(doc, PATTERN, LINES, f"/Resources<<{pattern}>>"),
                  b"/Pattern cs /P scn 10 5 4 4 re f ", resources=pattern)


SHARED: dict[str, Callable[[pymupdf.Document], Shared]] = {
    "form in a form": _inner_form, "tiling pattern": _pattern}


@pytest.mark.parametrize("kind", SHARED)
def test_what_a_page_shares_with_a_glyph_further_in(tmp_path: Path, compress,  # noqa: F811
                                                    kind: str):
    """The image is not in the stream of the glyph, but in what that calls.
    The page draws it small, where few pixels would do."""
    def build(doc: pymupdf.Document) -> None:
        shared = SHARED[kind](doc)
        _page(doc, shared.font, photo=_photo(doc))
        _page(doc, shared.font, xobjects=shared.xobjects,
              resources=shared.resources, contents=TEXT + shared.contents)

    source = _save(tmp_path / "shared.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        _assert_same_glyphs(before, after)
        _assert_smaller_photo(before, after)
        assert _pixels(before[1]) == _pixels(after[1])


def test_a_font_that_is_the_last_object(document):  # noqa: F811
    def build(doc: pymupdf.Document) -> None:
        _page(doc, "null", photo=_photo(doc))
        font = KEPT["image"](doc)
        doc.xref_set_key(doc[0].xref, "Resources/Font/F1", font)

    doc, before = document(build), document(build)
    assert _key(doc, doc.xref_length() - 1, "Subtype") == "/Type3"

    with _shrink(doc) as after:
        _assert_same_glyphs(before, after)
        _assert_smaller_photo(before, after)


def _one_of_two_images(doc: pymupdf.Document) -> None:
    emoji = _emoji(doc)
    _page(doc, _numbered(doc, IMAGE, IMAGE.replace(b"/Im", b"/Other"),
                         _calling(emoji)), xobjects=f"/Other {emoji} 0 R")


def _one_of_two_colour_spaces(doc: pymupdf.Document) -> None:
    _page(doc, _numbered(doc, NAMED_SPACE, NAMED_SPACE.replace(b"/C ", b"/D "),
                         f"/Resources<<{CAL_RGB}>>"),
          photo=_photo(doc), resources=CAL_RGB.replace("/C[", "/D["))


@pytest.mark.parametrize("build", [_one_of_two_images, _one_of_two_colour_spaces])
def test_a_font_with_only_one_of_the_two_names_it_needs(document, rewrites,  # noqa: F811
                                                        build):
    """The other one is in the page, whose /Resources would be rewritten."""
    doc = document(build)

    assert save_glyphs(doc) is None
    shrink_images(doc, dpi=150, quality=65)
    assert rewrites == []


def test_a_form_that_calls_itself_is_read_once(document, monkeypatch):  # noqa: F811
    """Read again at each call, the glyphs would never come to an end."""
    def build(doc: pymupdf.Document) -> None:
        form = _emoji_form(doc, "/Resources<<>>")
        doc.xref_set_key(form, "Resources", f"<</XObject<</Im {form} 0 R>>>>")
        _page(doc, _numbered(doc, FORM, LINES,
                             f"/Resources<</XObject<</Fm {form} 0 R>>>>"))

    doc = document(build)
    real, read = type3_glyphs.StoredStream.load, []

    def load(of: pymupdf.Document, xref: int) -> type3_glyphs.StoredStream:
        read.append(xref)
        assert len(read) < 10, "the same streams, again and again"
        return real(of, xref)

    monkeypatch.setattr(type3_glyphs.StoredStream, "load", load)

    saved = save_glyphs(doc)

    assert saved is not None
    assert sorted(read) == sorted(saved.streams)
    assert len(read) == 3  # the two glyphs and the form
