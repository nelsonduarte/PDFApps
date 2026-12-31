"""PDFApps – pdf_ops.image_checks: whether the images of a PDF can be
rewritten, and whether they came out whole.

Pure: no Qt, no ``app.utils``, no translation and no ``pymupdf`` import.

``Document.rewrite_images`` does not carry over all that a page needs, and
it does not measure every image as the page draws it. So one question comes
before it and another after it::

    if not can_rewrite_images(doc):
        return                      # nothing in doc has been touched
    before = placed_images(doc, range(doc.page_count))
    doc.rewrite_images(...)
    if is_damaged(before, placed_images(doc, before), dpi=dpi,
                  bitonal_dpi=bitonal_dpi):
        ...                         # doc is not to be saved

Seen with PyMuPDF 1.28.2 and 2.3.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from math import hypot
from typing import TYPE_CHECKING, NamedTuple

from app.page_write import preserve_rotate_keys
from app.pdf_ops.pdf_source import read_object, resolve_parts

if TYPE_CHECKING:
    import pymupdf

__all__ = ["PlacedImage", "can_rewrite_images", "is_damaged", "placed_images"]

# As a key of the colour spaces in some /Resources. The name ends there.
_DEFAULT_SPACE = re.compile(
    r"/Default(?:Gray|RGB|CMYK)(?=[\x00\t\n\x0c\r ()<>\[\]{}/%])")

# The colour space of an image with a palette. MuPDF takes /I for it too, which
# is its name in an inline image.
_PALETTE = re.compile(r"\[/I(?:ndexed)?\b")

# MuPDF divides the pixels of an image by a whole number and rounds up, so
# one that it measures as the page draws it keeps at least the dpi asked for.
_LEAST_SHARE_OF_DPI = 0.5

_POINTS_PER_INCH = 72


# ── before the rewrite ───────────────────────────────────────────────────


def can_rewrite_images(doc: pymupdf.Document) -> bool:
    """False when *doc* has something that a rewrite of its images drops or
    spoils and that changes what a page shows:

    - the layer of an image (its own /OC), for the new image has none and is
      drawn with the layer off too. The layer of a form, of an annotation or
      of a part of the content is carried over;
    - a /DefaultGray, /DefaultRGB or /DefaultCMYK, in the /Resources of a
      page, of a form or of any other object, or in those that a page
      inherits: the other colours of the page are drawn through it;
    - a JPEG 2000 image whose colour space is a palette: as it shrinks one,
      MuPDF takes the mean of the numbers of its pixels and not of their
      colours, and the number half-way between two colours can stand for any
      other. In another format, or with a palette that is only in the JPEG
      2000 file, the colours are looked up first.
    """
    for xref in range(1, doc.xref_length()):
        source = read_object(doc, xref)
        if (_DEFAULT_SPACE.search(source)
                or _is_image_in_a_layer(doc, xref, source)
                or _is_jpeg_2000_with_a_palette(doc, xref, source)):
            return False
    return True


def _is_image_in_a_layer(doc: pymupdf.Document, xref: int, source: str) -> bool:
    """A stream with /OC is a form or an image. What is not plainly a form
    (its /Subtype may be a reference) counts as an image."""
    return ("/OC" in source and doc.xref_is_stream(xref)
            and doc.xref_get_key(xref, "OC")[0] != "null"
            and doc.xref_get_key(xref, "Subtype") != ("name", "/Form"))


def _is_jpeg_2000_with_a_palette(doc: pymupdf.Document, xref: int,
                                 source: str) -> bool:
    """/JPXDecode can come after other filters, in an array."""
    def value(key: str) -> str:
        return resolve_parts(doc, doc.xref_get_key(xref, key)[1])

    return ("/ColorSpace" in source and "/JPXDecode" in value("Filter")
            and _PALETTE.match(value("ColorSpace")) is not None)


# ── after it ─────────────────────────────────────────────────────────────


class PlacedImage(NamedTuple):
    """An image where a page draws it: its size in pixels, the length of its
    two sides on the page, in points, and its bits for each component."""

    width: int
    height: int
    across: float
    down: float
    bits: int

    @property
    def dpi(self) -> float:
        """The lower of the two resolutions, which is the one that MuPDF
        shrinks by. An image with a side of no length shows no pixels."""
        if not self.across or not self.down:
            return float("inf")
        return _POINTS_PER_INCH * min(self.width / self.across,
                                      self.height / self.down)


def placed_images(doc: pymupdf.Document,
                  pages: Iterable[int]) -> dict[int, list[PlacedImage]]:
    """The images that each of *pages* (indices) draws, in the order in which
    it draws them. A page without images is left out.

    It takes in those of forms, annotations, tiling patterns and soft masks.
    An image that MuPDF cannot read, or that is in a layer that is off, is
    not there. *doc* is not changed.
    """
    pages = list(pages)
    placed = {}
    # A page is turned to 0 degrees and back as its images are listed.
    with preserve_rotate_keys(doc, pages):
        for index in pages:
            images = [_placed_image(info) for info in doc[index].get_image_info()]
            if images:
                placed[index] = images
    return placed


def is_damaged(before: dict[int, list[PlacedImage]],
               after: dict[int, list[PlacedImage]], *, dpi: int,
               bitonal_dpi: int) -> bool:
    """Whether a page has lost an image, or has one that was shrunk to less
    than *bitonal_dpi*, for one in black and white, or than half of *dpi*,
    for any other; one that had 1 bit and comes out with more needs a pixel
    for each point too (:func:`_least_dpi`).

    MuPDF measures an image in the units of the form or pattern that it is
    in, so one that the page then enlarges is left with few pixels. And it
    shrinks an image again each time it comes to it, which
    :mod:`app.pdf_ops.repeated_images` sees to, but not for an image with one
    call, in a form that several pages have. If that one is kept because the
    new one is not smaller, MuPDF has shrunk the pixels in its cache all the
    same, and goes on from those on the next page. One in black and white is
    gray by then, and gets *dpi*.
    """
    return any(_is_page_damaged(images, after.get(index, []), dpi, bitonal_dpi)
               for index, images in before.items())


def _is_page_damaged(before: list[PlacedImage], after: list[PlacedImage],
                     dpi: int, bitonal_dpi: int) -> bool:
    return len(before) != len(after) or any(
        (new.width < old.width or new.height < old.height)
        and new.dpi < _least_dpi(old, new, dpi, bitonal_dpi)
        for old, new in zip(before, after))


def _least_dpi(old: PlacedImage, new: PlacedImage, dpi: int,
               bitonal_dpi: int) -> float:
    """An image that comes out with 1 bit is in black and white. One that had
    1 bit and comes out with more has a palette of colours, or was shrunk
    twice: it needs a pixel for each point too, unless *dpi* is less."""
    if new.bits == 1:
        return bitonal_dpi
    least = _LEAST_SHARE_OF_DPI * dpi
    return max(least, min(dpi, _POINTS_PER_INCH)) if old.bits == 1 else least


def _placed_image(info: dict) -> PlacedImage:
    """*info* is an item of ``Page.get_image_info``."""
    a, b, c, d, _x, _y = info["transform"]
    return PlacedImage(info["width"], info["height"], hypot(a, b), hypot(c, d),
                       info["bpc"])
