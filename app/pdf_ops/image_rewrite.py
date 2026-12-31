"""PDFApps – pdf_ops.image_rewrite: shrink the images of an open PDF.

Pure: no Qt, no ``app.utils`` and no translation. ``pymupdf`` is imported
only where its options are made: the document comes open from the caller,
who has loaded it by then, and importing this module does not. Pillow reads
the header of the new JPEGs and writes the sRGB profile, and it is imported
here, at the top, so that a bundle without it fails as this module is
imported and not halfway through a document. That does not cover
``PIL._imagingcms``, the compiled module behind ``ImageCms``: without it the
import works, the first sRGB profile fails, and the images stay as they were.

There is no ``report`` / ``should_cancel``: nearly all the time goes into
one call into MuPDF, which can neither report progress nor stop half-way.
"""

from __future__ import annotations

import io
import logging
from typing import TYPE_CHECKING

from PIL import ImageCms
from PIL.JpegImagePlugin import JpegImageFile

from app.pdf_ops.image_checks import can_rewrite_images, is_damaged, placed_images
from app.pdf_ops.repeated_images import (
    unwrap_repeated_images,
    wrap_repeated_images,
)
from app.pdf_ops.type3_glyphs import restore_glyphs, save_glyphs

if TYPE_CHECKING:
    import pymupdf

__all__ = ["dpi_for_bitonal", "shrink_images"]

_log = logging.getLogger(__name__)

# An image keeps its size in pixels up to this many dpi over the target.
_DPI_MARGIN = 10

# Without grays to smooth the edges of the letters, a scan in black and white
# needs more dpi than a photo for its text to be read: with 150, a small 8 can
# be taken for a 9. A fax in fine resolution has about 200 (204 x 196, in
# ITU-T T.4).
_LEAST_BITONAL_DPI = 200


def dpi_for_bitonal(dpi: int) -> int:
    """The resolution to bring an image in black and white down to, where
    the others are brought down to *dpi*. The Ghostscript pass of Compress
    asks for it too. MuPDF only halves the pixels, while that leaves more dpi
    than this, so a scan with up to twice as many keeps them all."""
    return max(dpi, _LEAST_BITONAL_DPI)


def shrink_images(doc: pymupdf.Document, *, dpi: int, quality: int) -> bool:
    """Bring the images of *doc* down to *dpi* and re-encode them as JPEG
    of *quality*, where that makes them smaller. True when *doc* is good to
    save.

    False when it is not, and then the caller closes it and opens the file
    again, to save it with the images that it had:

    - it cannot have its images rewritten without a loss, in them or elsewhere
      (:func:`app.pdf_ops.image_checks.can_rewrite_images`), or it has a
      Type 3 font whose glyphs could not be kept
      (:func:`app.pdf_ops.type3_glyphs.save_glyphs`);
    - an error came up, and some images may be new and some not, new ones
      without their colour space, or glyphs not put back. The log gets the
      type of the error alone, for its text may quote the document;
    - an image is missing or was left with too few pixels
      (:func:`app.pdf_ops.image_checks.is_damaged`).

    *doc* is an open, authenticated PDF. It is changed in memory; saving it,
    with ``garbage`` to drop the replaced images, is up to the caller. Call
    it once for each document: a second rewrite can turn an image of 1 bit
    into its negative.

    One in black and white is not brought below :func:`dpi_for_bitonal`, and
    is encoded as a fax is and not as JPEG. MuPDF tells it by its pixels: an
    image of 8 bits that are all black or white is one, and an image of 1 bit
    with a palette of other colours is not.

    The glyphs of the Type 3 fonts, an emoji in colour among them, are drawn
    as before, and the images that they draw stay as they are. An image that
    is drawn more than once, such as a logo on every page, is shrunk for the
    largest of its places (:mod:`app.pdf_ops.repeated_images`).
    """
    try:
        return can_rewrite_images(doc) and _rewrite(doc, dpi, quality)
    except Exception as exc:  # noqa: BLE001 - whatever it was, *doc* is given up
        _log.warning("image rewrite: %s", type(exc).__name__)
        return False


def _rewrite(doc: pymupdf.Document, dpi: int, quality: int) -> bool:
    glyphs = save_glyphs(doc)
    if glyphs is None:
        return False
    before = placed_images(doc, range(doc.page_count))
    repeated = wrap_repeated_images(doc, before, keep=glyphs.images)
    first_new = doc.xref_length()
    doc.rewrite_images(options=_rewriter_options(dpi, quality))
    restore_glyphs(doc, glyphs)
    _set_colour_spaces(doc, _new_jpegs(doc, first_new))
    unwrap_repeated_images(doc, repeated)
    return not is_damaged(before, placed_images(doc, before), dpi=dpi,
                          bitonal_dpi=dpi_for_bitonal(dpi))


def _rewriter_options(dpi: int, quality: int,
                      ) -> pymupdf.mupdf.PdfImageRewriterOptions:
    """What ``Document.rewrite_images`` makes of its own arguments, but for
    the dpi of the images in black and white: it has one for all of them, and
    a second call, for these alone, could turn them into their negative."""
    from pymupdf import mupdf

    options = mupdf.PdfImageRewriterOptions()
    for images in ("color_lossless", "color_lossy", "gray_lossless",
                   "gray_lossy", "bitonal"):
        bitonal = images == "bitonal"
        target = dpi_for_bitonal(dpi) if bitonal else dpi
        values = {
            "recompress_method": (mupdf.FZ_RECOMPRESS_FAX if bitonal
                                  else mupdf.FZ_RECOMPRESS_JPEG),
            "recompress_quality": str(quality),
            "subsample_method": mupdf.FZ_SUBSAMPLE_AVERAGE,
            "subsample_threshold": target + _DPI_MARGIN,
            "subsample_to": target,
        }
        for name, value in values.items():
            setattr(options, f"{images}_image_{name}", value)
    return options


def _new_jpegs(doc: pymupdf.Document, first_new: int) -> list[int]:
    """The JPEG images from object *first_new* on whose colour space is
    still that of the image they replace.

    MuPDF adds a re-encoded image at the end of the object table and leaves
    the old one as it was, also for an image that several pages, a form or
    an annotation share. One that has a device space by name is left out:
    it is right already. MuPDF names it for the copy of a soft mask, which
    is not re-encoded, and, in PyMuPDF 2.3 but not in 1.28.2, for an image
    that was in that space before.
    """
    return [
        xref for xref in range(first_new, doc.xref_length())
        if doc.xref_get_key(xref, "Subtype") == ("name", "/Image")
        and doc.xref_get_key(xref, "Filter") == ("name", "/DCTDecode")
        and doc.xref_get_key(xref, "ColorSpace")[0] != "name"
    ]


def _set_colour_spaces(doc: pymupdf.Document, jpegs: list[int]) -> None:
    """Give each of *jpegs* the colour space its pixels are in.

    MuPDF converts them as it re-encodes: an image with a colour profile
    becomes sRGB, a gray or a CMYK one included, and an indexed one takes the
    colours of its palette. So the space is told by the number of components
    in the JPEG and not by the old image.
    """
    if not jpegs:
        return
    spaces = {1: "/DeviceGray", 3: _srgb_space(doc), 4: "/DeviceCMYK"}
    for xref in jpegs:
        components = _jpeg_components(doc.xref_stream_raw(xref))
        doc.xref_set_key(xref, "ColorSpace", spaces[components])


def _srgb_space(doc: pymupdf.Document) -> str:
    """The colour space of sRGB pixels in *doc*, as PDF source.

    It is ``/DeviceRGB``, unless the document has an output intent (PDF/A,
    PDF/X): ``/DeviceRGB`` is then read through the profile of the intent,
    which may be a wider one, so sRGB is spelled out in a profile. With
    PyMuPDF 1.28.2 that takes in an image that was in ``/DeviceRGB`` itself,
    for MuPDF has already written it as sRGB and nothing tells it apart.
    """
    if doc.xref_get_key(doc.pdf_catalog(), "OutputIntents")[0] == "null":
        return "/DeviceRGB"
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
    xref = doc.get_new_xref()
    doc.update_object(xref, "<</N 3/Alternate/DeviceRGB>>")
    doc.update_stream(xref, profile.tobytes())
    return f"[/ICCBased {xref} 0 R]"


def _jpeg_components(jpeg: bytes) -> int:
    """The number of colour components of *jpeg*, from its header alone.

    ``JpegImageFile`` and not ``Image.open``, which refuses an image of many
    pixels to spare the memory of decoding it. Nothing is decoded here, and
    a large poster or map must not lose its colours for its size.
    """
    with JpegImageFile(io.BytesIO(jpeg)) as image:
        return len(image.getbands())
