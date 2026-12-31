"""Compress and an image that is drawn more than once, in documents where a
mistake in counting or measuring its places would leave no sign.

``app.pdf_ops.repeated_images`` counts how many times each image is drawn and
measures the largest of its places. ``test_pdf_ops_repeated_images`` has the
ways to draw one. Here are the documents that come out nearly right when a
place is missed: the photo with too few pixels in one of them, or as it was,
or another image shrunk with it.

The tests go through ``_compress_pdf``, with Ghostscript and pikepdf disabled,
so the output is that of PyMuPDF.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest
from test_compress_original_images import _image_data, _page, _photo, _save
from test_pdf_ops_image_rewrite import (  # noqa: F401
    LEVELS,
    _add,
    _image,
    _key,
    _samples,
    compress,
)
from test_pdf_ops_repeated_images import (
    DPI,
    _another_photo,
    _assert_drawn_as_before,
    _at,
    _dots,
    _emoji_font,
    _images,
    _least_dpi,
    _masked_state,
    _on_pages,
    _photo_as,
    _picture,
)

# ── documents ────────────────────────────────────────────────────────────


def _wide_and_tall(doc: pymupdf.Document) -> None:
    """The place with the longest side across is not the one with the
    longest side down, and the photo has not as many pixels in each."""
    resources = _photo_as(_picture(doc, 600, 300, seed=2))
    for across, down in ((60, 10), (20, 60)):
        _page(doc, b"q %d 0 0 %d 10 10 cm /Photo Do Q " % (across, down),
              resources)


def _in_xobjects_with_a_number(doc: pymupdf.Document) -> None:
    """The /XObject of the /Resources is an object of its own."""
    xobjects = _add(doc, f"<</Photo {_photo(doc)} 0 R>>")
    for _ in range(3):
        _page(doc, _at(40), f"/XObject {xobjects} 0 R")


def _in_a_small_graphics_state_and_out(doc: pymupdf.Document) -> None:
    """The page draws the photo small, and so does the group that masks."""
    photo = _photo(doc)
    state = _masked_state(doc, photo)
    group = int(_key(doc, state, "SMask/G").split()[0])
    doc.update_stream(group, _at(40, 45, 45))
    _page(doc, _at(30) + b"/G gs 0 0 1 rg 45 45 50 50 re f ",
          f"{_photo_as(photo)}/ExtGState<</G {state} 0 R>>")


REPEATED: dict[str, Callable[[pymupdf.Document], None]] = {
    "wide and tall": _wide_and_tall,
    "XObjects with a number": _in_xobjects_with_a_number,
    # With 720 dpi or more in every place, "low" has pixels to take away too.
    # In the cases of these names in test_pdf_ops_repeated_images it has none,
    # and those come out the same if the photo is not seen to be repeated.
    "pages, one size each": _on_pages(15, 40, 30),
    "graphics state and page": _in_a_small_graphics_state_and_out,
}


# ── what is compared ─────────────────────────────────────────────────────


def _glyph_image(doc: pymupdf.Document) -> bytes:
    """The data of the image that the only Type 3 font of *doc* draws."""
    (font,) = [xref for xref in range(1, doc.xref_length())
               if _key(doc, xref, "Subtype") == "/Type3"]
    image = _key(doc, font, "Resources/XObject/Im")
    return doc.xref_stream_raw(int(image.split()[0]))


def _stencil_of(doc: pymupdf.Document) -> bytes:
    """The data of the only image of *doc* that is the /Mask of another."""
    (stencil,) = [_key(doc, xref, "Mask") for xref in _images(doc)
                  if _key(doc, xref, "Mask") != "null"]
    return doc.xref_stream(int(stencil.split()[0]))


# ── through _compress_pdf ────────────────────────────────────────────────


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("kind", REPEATED)
def test_a_photo_in_many_places_is_new_and_sharp_in_all(
        tmp_path: Path, compress, kind: str, level: str):  # noqa: F811
    source = _save(tmp_path / "source.pdf", REPEATED[kind], _another_photo)

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _least_dpi(after) >= DPI[level]
        assert len(_images(after)) == len(_images(before)) == 2
        assert not _image_data(before) & _image_data(after)
        _assert_drawn_as_before(before, after)


@pytest.mark.parametrize("level", LEVELS)
def test_a_photo_on_every_page_next_to_an_emoji(
        tmp_path: Path, compress, level: str):  # noqa: F811
    """The glyph draws another image, with as many pixels. That one stays as
    it was, and the photo is still shrunk once, for its largest place."""
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc)
        font = _emoji_font(doc, _image(doc, "/DeviceRGB", _samples(3)[::-1]))
        for size in (15, 40, 30):
            _page(doc, _at(size) + b"BT /F1 30 Tf 55 55 Td (a) Tj ET ",
                  f"{_photo_as(photo)}/Font<</F1 {font} 0 R>>")

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _glyph_image(after) == _glyph_image(before)
        assert _image_data(before) & _image_data(after) == {_glyph_image(before)}
        assert len(_images(after)) == 2
        assert _least_dpi(after) >= DPI[level]
        _assert_drawn_as_before(before, after)


@pytest.mark.parametrize("level", LEVELS)
def test_a_stencil_that_also_cuts_out_another_image(
        tmp_path: Path, compress, level: str):  # noqa: F811
    """As with a soft mask: where it is the /Mask of an image it stays as it
    was, and what it cuts out is drawn as before."""
    def build(doc: pymupdf.Document) -> None:
        stencil = _dots(doc, "/ImageMask true")
        photo = _image(doc, "/DeviceRGB", _samples(3), f"/Mask {stencil} 0 R")
        for _ in range(2):
            _page(doc, _at(40) + _at(40, 55, 55, b"Stencil"),
                  _photo_as(photo, f"/Stencil {stencil} 0 R"))

    source = _save(tmp_path / "stencil.pdf", build)

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _stencil_of(after) == _stencil_of(before)
        assert len(_images(after)) == 3
        assert _least_dpi(after) >= DPI[level]
        _assert_drawn_as_before(before, after)
