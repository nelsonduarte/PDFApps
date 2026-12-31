"""Compress keeps the text of a scan in black and white readable.

A photo is brought down to 72 dpi at the extreme level and to 150 at the
recommended one, and an image in black and white, which has no grays, to 200 at
both. The first tests go through ``_compress_pdf``, with Ghostscript and pikepdf
disabled, so the output is that of PyMuPDF. The others look at the options that
MuPDF gets, and at the command line of Ghostscript, with no Ghostscript needed.

MuPDF halves the pixels of an image while that leaves it with more than the
dpi asked for, so a scan ends with between 200 and 400 dpi, and one that has
no more than 400 keeps its pixels.
"""

from __future__ import annotations

import io
import itertools
import random
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageChops, ImageStat
from PIL.TiffImagePlugin import ROWSPERSTRIP, STRIPBYTECOUNTS, STRIPOFFSETS
from test_compress_gs_colour import _ghostscript_command
from test_compress_original_images import (
    _annotation,
    _assert_original_images,
    _form,
    _image_data,
    _page,
    _photo,
    _pixels,
    _save,
)
from test_pdf_ops_image_rewrite import (  # noqa: F401
    IMAGES,
    LEVELS,
    PAGE,
    SIDE,
    _add,
    _images_in_use,
    _key,
    compress,
    document,
)
from test_pdf_ops_repeated_images import (
    _at,
    _dots,
    _images,
    _least_dpi,
    _photo_as,
    _picture,
)

from app import utils
from app.pdf_ops import image_rewrite
from app.pdf_ops.image_checks import placed_images
from app.pdf_ops.image_rewrite import dpi_for_bitonal, shrink_images

BITONAL_DPI = 200
# The levels at which a scan is brought down to them.
TO_BITONAL_DPI = ("extreme", "recommended")
# MuPDF halves none of these, for half of them is not over 200.
UP_TO_400_DPI = (100, 148, 160, 200, 297, 299.5, 300, 300.2, 301.9, 400)
WHOLE_PAGE = _at(PAGE, 0, 0)

# The mean difference between two pages in gray (0-255), drawn at 72 dpi.
# Measured on these scans, with PyMuPDF 1.28.2 and 2.3: 2.8 at most with 225
# dpi, and 8.7 at least with the 72 of a photo. A negative is over 100.
MAX_DIFFERENCE = 5

LINES = ("Sphinx of black quartz", "judge my vow, 0123456", "Pack my box with five",
         "dozen liquor jugs @ 5%")
# One for each row. With the four above, each one twice, Flate packs a scan of
# 450 dpi in less room than a fax of 225 dpi takes, and MuPDF keeps it.
ALL_DIFFERENT = (*LINES, "Quick wafting zephyrs", "vex bold Jim. Ação 1789",
                 "É já às 14h: maçã, pêra", "How vexingly few jumps")

# The keys of an image of 1 bit, and whether a 1 is then black.
KEYS = {
    "gray": ("/ColorSpace/DeviceGray", False),
    "gray, inverted": ("/ColorSpace/DeviceGray/Decode[1 0]", True),
    "image mask": ("/ImageMask true", False),
    "image mask, inverted": ("/ImageMask true/Decode[1 0]", True),
}


# ── documents ────────────────────────────────────────────────────────────


def _scan(dpi: int, width: int = PAGE,
          lines: tuple[str, ...] = LINES) -> Image.Image:
    """A page of small text as a scanner gives it, in black and white."""
    with pymupdf.open() as doc:
        page = doc.new_page(width=width, height=PAGE)
        for row in range(8):
            page.insert_text((4, 12 + 12 * row), lines[row % len(lines)],
                             fontsize=9, fontname="tiro")
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
        gray = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    return gray.point(lambda level: 255 if level > 127 else 0)


# The size in points of a scan of 450 dpi with 600 pixels, or of 600 with 800.
SCAN_SIZE = 96


def _square_scan(pixels: int, lines: tuple[str, ...] = ALL_DIFFERENT) -> Image.Image:
    """Nearly all of a page, *pixels* wide and high."""
    return _scan(pixels * 72 // SCAN_SIZE, lines=lines).crop((0, 0, pixels, pixels))


def _with_specks(scan: Image.Image) -> Image.Image:
    """With some dust, as a scanner leaves it. A clean scan of 450 dpi in fax
    takes less room than one of 225, and MuPDF keeps it."""
    noise = random.Random(5)
    specks = bytes(255 * (noise.random() < 0.002)
                   for _ in range(scan.width * scan.height))
    return ImageChops.difference(scan, Image.frombytes("L", scan.size, specks))


def _bitonal(doc: pymupdf.Document, scan: Image.Image, kind: str) -> int:
    keys, inverted = KEYS[kind]
    samples = (ImageChops.invert(scan) if inverted else scan).convert("1").tobytes()
    return _add(doc, f"<</Type/XObject/Subtype/Image/Width {scan.width}"
                     f"/Height {scan.height}/BitsPerComponent 1{keys}>>", samples)


def _black_and_white_of_8_bits(doc: pymupdf.Document, scan: Image.Image) -> int:
    return _add(doc, f"<</Type/XObject/Subtype/Image/Width {scan.width}"
                     f"/Height {scan.height}/BitsPerComponent 8"
                     "/ColorSpace/DeviceGray>>", scan.tobytes())


def _fax(doc: pymupdf.Document, scan: Image.Image) -> int:
    """An image mask in fax G4."""
    image = scan.convert("1")
    tiff = io.BytesIO()
    image.save(tiff, "TIFF", compression="group4",
               tiffinfo={ROWSPERSTRIP: image.height})
    with Image.open(tiff) as page:
        (start,), (size,) = page.tag_v2[STRIPOFFSETS], page.tag_v2[STRIPBYTECOUNTS]
    xref = _add(doc, f"<</Type/XObject/Subtype/Image/Width {image.width}"
                     f"/Height {image.height}/BitsPerComponent 1/ImageMask true>>",
                tiff.getvalue()[start:start + size], raw=True)
    doc.xref_set_key(xref, "Filter", "/CCITTFaxDecode")
    doc.xref_set_key(xref, "DecodeParms", f"<</K -1/Columns {image.width}"
                                          f"/Rows {image.height}/BlackIs1 true>>")
    assert doc.xref_stream(xref) == image.tobytes()
    return xref


# Each way in which a scan is in a document here.
SCANS: dict[str, Callable[[pymupdf.Document, Image.Image], int]] = {
    **{kind: partial(_bitonal, kind=kind) for kind in KEYS}, "fax": _fax}


def _in_pages(pages: int, size: float = SCAN_SIZE,
              ) -> Callable[[pymupdf.Document, int], None]:
    """The same scan on each of *pages* pages, *size* points wide and high."""
    def build(doc: pymupdf.Document, scan: int) -> None:
        for _ in range(pages):
            _page(doc, _at(size, 0, 0), _photo_as(scan))
    return build


def _pages_with(pages: int, image: Callable[[pymupdf.Document], int],
                size: float = PAGE) -> Callable[[pymupdf.Document], None]:
    return lambda doc: _in_pages(pages, size)(doc, image(doc))


# With this width, in points, a scan of 600 dpi in fax G4 takes less room than
# what MuPDF makes of it at 300 dpi, so it is kept. If MuPDF comes to it again,
# it goes on from those pixels, and what it leaves is a negative of 75 dpi.
SHEET_WIDTH = 150
SHEET = b"q %d 0 0 %d 0 0 cm /Photo Do Q " % (SHEET_WIDTH, PAGE)


def _sheet(doc: pymupdf.Document, contents: bytes, resources: str) -> pymupdf.Page:
    page = _page(doc, contents, resources)
    page.set_mediabox(pymupdf.Rect(0, 0, SHEET_WIDTH, PAGE))
    return page


def _sheets(pages: int) -> Callable[[pymupdf.Document, int], None]:
    def build(doc: pymupdf.Document, scan: int) -> None:
        for _ in range(pages):
            _sheet(doc, SHEET, _photo_as(scan))
    return build


def _sheet_in_forms(doc: pymupdf.Document, scan: int) -> None:
    """One page, with the same scan in two forms."""
    first, second = (_form(doc, SHEET, _photo_as(scan)) for _ in range(2))
    _sheet(doc, b"/F1 Do /F2 Do ", f"/XObject<</F1 {first} 0 R/F2 {second} 0 R>>")


def _sheets_in_patterns(doc: pymupdf.Document, scan: int) -> None:
    for _ in range(2):
        tile = _add(doc, "<</PatternType 1/PaintType 1/TilingType 1"
                         f"/BBox[0 0 {SHEET_WIDTH} {PAGE}]/XStep {SHEET_WIDTH}"
                         f"/YStep {PAGE}/Resources<<{_photo_as(scan)}>>>>", SHEET)
        _sheet(doc, b"/Pattern cs /P scn 0 0 %d %d re f " % (SHEET_WIDTH, PAGE),
               f"/Pattern<</P {tile} 0 R>>")


def _in_a_form_of(pages: int) -> Callable[[pymupdf.Document, int], None]:
    """One call of the scan, in a form that all the pages have. MuPDF comes to
    it for each page, and goes on from the pixels of the one before."""
    def build(doc: pymupdf.Document, scan: int) -> None:
        form = _form(doc, _at(SCAN_SIZE, 0, 0), _photo_as(scan))
        for _ in range(pages):
            _page(doc, b"/Fm Do ", f"/XObject<</Fm {form} 0 R>>")
    return build


def _enlarged(times: int) -> Callable[[pymupdf.Document, int], None]:
    """In a form that the page draws *times* larger. MuPDF measures the scan
    in the form, where it has as many times the dpi."""
    def build(doc: pymupdf.Document, scan: int) -> None:
        form = _form(doc, _at(SCAN_SIZE / times, 0, 0), _photo_as(scan))
        _page(doc, b"q %d 0 0 %d 0 0 cm /Fm Do Q " % (times, times),
              f"/XObject<</Fm {form} 0 R>>")
    return build


def _sheets_in_annotations(doc: pymupdf.Document, scan: int) -> None:
    for _ in range(2):
        _annotation(doc, _sheet(doc, b"", ""), _form(doc, SHEET, _photo_as(scan)))


SHEETS: dict[str, Callable[[pymupdf.Document, int], None]] = {
    "2 pages": _sheets(2),
    "5 pages": _sheets(5),
    "forms of a page": _sheet_in_forms,
    "patterns": _sheets_in_patterns,
    "annotations": _sheets_in_annotations,
}

# Every way in which a scan is drawn here.
PLACES: dict[str, Callable[[pymupdf.Document, int], None]] = {
    "page": _in_pages(1), "3 pages": _in_pages(3), **SHEETS,
    "form of 2 pages": _in_a_form_of(2), "form of 3 pages": _in_a_form_of(3),
    "enlarged 2 times": _enlarged(2), "enlarged 5 times": _enlarged(5),
}


# ── what is compared ─────────────────────────────────────────────────────


def _difference(before: pymupdf.Page, after: pymupdf.Page) -> float:
    drawn = []
    for page in (before, after):
        pix = page.get_pixmap(colorspace=pymupdf.csGRAY, alpha=False)
        drawn.append(Image.frombytes("L", (pix.width, pix.height), pix.samples))
    return ImageStat.Stat(ImageChops.difference(*drawn)).mean[0]


def _assert_the_text_can_be_read(source: Path, result: Path) -> None:
    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert len(after) == len(before)
        assert _least_dpi(after) >= BITONAL_DPI
        assert max(map(_difference, before, after)) <= MAX_DIFFERENCE


def _scan_of(page: pymupdf.Page) -> bytes:
    (image,) = page.get_images()
    return page.parent.xref_stream(image[0])


def _dpi_by_page(path: Path) -> list[float]:
    with pymupdf.open(path) as doc:
        return [image.dpi for images in placed_images(doc, range(len(doc))).values()
                for image in images]


# ── through _compress_pdf ────────────────────────────────────────────────


@pytest.mark.parametrize("level", TO_BITONAL_DPI)
@pytest.mark.parametrize("pages", [1, 3])
@pytest.mark.parametrize("dpi", [450, 600])
@pytest.mark.parametrize("kind", SCANS)
def test_a_scan_shrinks_to_half_of_its_dpi(tmp_path, compress, kind, dpi, pages,  # noqa: F811
                                           level):
    """And can be read, and is not in negative, which is far over the difference
    allowed."""
    pixels = dpi * SCAN_SIZE // 72
    scan = _with_specks(_square_scan(pixels))
    source = _save(tmp_path / "digitalização.pdf", _pages_with(
        pages, lambda doc: SCANS[kind](doc, scan), size=SCAN_SIZE))

    result = compress(source, level)

    _assert_the_text_can_be_read(source, result)
    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        (was,), (now,) = _images(before), _images(after)
        assert _key(after, now, "Filter") == "/CCITTFaxDecode"
        assert {int(_key(after, now, side)) for side in ("Width", "Height")} == {
            pixels // 2}
        assert len(after.xref_stream_raw(now)) < len(before.xref_stream_raw(was))


@pytest.mark.parametrize("pixels", [400, 800])
def test_a_scan_keeps_its_pixels_at_the_low_level(tmp_path, compress, pixels):  # noqa: F811
    """MuPDF is asked for 300 dpi, and a scan with twice as many is not halved."""
    source = _save(tmp_path / "source.pdf", _pages_with(
        1, lambda doc: _fax(doc, _square_scan(pixels)), size=SCAN_SIZE))

    result = compress(source, "low")

    _assert_original_images(source, result)


@pytest.mark.parametrize("level", TO_BITONAL_DPI)
@pytest.mark.parametrize(("kind", "dpi"), [
    ("image mask", 450), ("fax", 450), ("fax", 600)])
def test_a_scan_that_mupdf_would_shrink_again_on_each_page_is_as_it_was(
        tmp_path, compress, kind, dpi, level):  # noqa: F811
    """Its fax is not smaller than what it was, so MuPDF keeps it on the first
    page, and on the second leaves a negative: of 38 or 56 dpi at the extreme
    level, and of 112 or 150 at the recommended one."""
    scan = _square_scan(dpi * SCAN_SIZE // 72, LINES)
    source = _save(tmp_path / "source.pdf", lambda doc: _in_a_form_of(2)(
        doc, SCANS[kind](doc, scan)))

    result = compress(source, level)

    _assert_original_images(source, result)


@pytest.mark.parametrize("level", TO_BITONAL_DPI)
def test_a_letterhead_does_not_stop_the_photos_from_shrinking(tmp_path, compress,  # noqa: F811
                                                              level):
    """A logo of 300 dpi, in the form that all the pages have, keeps its pixels.
    If MuPDF shrank it, it would come out damaged, and with it every photo would
    go back to what it was."""
    def build(doc: pymupdf.Document) -> None:
        logo = _bitonal(doc, _square_scan(400, LINES), "image mask")
        form = _form(doc, _at(SCAN_SIZE, 0, 0), _photo_as(logo))
        for seed in range(3):
            photo = _picture(doc, 600, 450, seed)
            _page(doc, b"/Fm Do q 80 0 0 60 10 10 cm /Photo Do Q ",
                  _photo_as(photo, f"/Fm {form} 0 R"))

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        (was, *photos), (now, *new_photos) = (
            sorted(_images(doc), key=lambda xref: _key(doc, xref, "ImageMask") != "true")
            for doc in (before, after))
        assert after.xref_stream(now) == before.xref_stream(was)
        assert len(new_photos) == len(photos) == 3
        assert (sum(len(after.xref_stream_raw(xref)) for xref in new_photos)
                < sum(len(before.xref_stream_raw(xref)) for xref in photos) // 2)


@pytest.mark.parametrize("kind", SHEETS)
def test_a_scan_in_fax_that_is_drawn_again_is_not_in_negative(tmp_path, compress,  # noqa: F811
                                                              kind):
    source = _save(tmp_path / "source.pdf", lambda doc: SHEETS[kind](
        doc, _fax(doc, _scan(600, SHEET_WIDTH))))

    result = compress(source, "recommended")

    _assert_the_text_can_be_read(source, result)


def test_a_scan_of_8_bits_in_black_and_white_can_be_read_too(tmp_path, compress):  # noqa: F811
    scan = _scan(600)
    source = _save(tmp_path / "source.pdf", _pages_with(
        1, lambda doc: _black_and_white_of_8_bits(doc, scan)))

    result = compress(source, "extreme")

    _assert_the_text_can_be_read(source, result)
    with pymupdf.open(result) as after:
        (image,) = _images(after)
        assert _key(after, image, "BitsPerComponent") == "1"


@pytest.mark.parametrize("level", TO_BITONAL_DPI)
@pytest.mark.parametrize("kind", KEYS)
def test_a_scan_with_up_to_400_dpi_keeps_its_pixels(tmp_path, compress, kind,  # noqa: F811
                                                    level):
    """A page seldom measures the dpi of its scan to the last decimal. They are
    dots, in whole bytes for each row, and half of them take less room."""
    side = 2 * SIDE

    def build(doc: pymupdf.Document) -> None:
        for dpi in UP_TO_400_DPI:
            noise = random.Random(dpi)
            dots = Image.frombytes("L", (side, side), bytes(
                255 * (noise.random() < (0.9 if y < side // 2 else 0.2))
                for y in range(side) for _ in range(side)))
            _page(doc, _at(side * 72 / dpi, 0, 0),
                  _photo_as(_bitonal(doc, dots, kind)))

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source, level)

    with pymupdf.open(source) as doc:
        # Not because one came out damaged, which brings all of them back.
        assert shrink_images(doc, **utils._COMPRESS_LEVELS[level])
    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert [dpi for dpi, old, new in zip(UP_TO_400_DPI, before, after)
                if _scan_of(new) != _scan_of(old) or _pixels(new) != _pixels(old)
                ] == []


@pytest.mark.parametrize("kind", ["/ColorSpace/DeviceGray", "/ImageMask true"])
def test_a_photo_goes_down_to_72_dpi_and_a_scan_to_200(tmp_path, compress, kind):  # noqa: F811
    """Both have just over four and eight times what they are left with."""
    photo_size = SIDE * 72 / (4.1 * 72)
    scan_size = 4 * SIDE * 72 / (8.2 * BITONAL_DPI)

    def build(doc: pymupdf.Document) -> None:
        _page(doc, _at(photo_size, 0, 0), _photo_as(_photo(doc)))
        _page(doc, _at(scan_size, 0, 0), _photo_as(_dots(doc, kind)))

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source, "extreme")

    photo, scan = _dpi_by_page(result)
    assert 72 <= photo < 1.1 * 72
    assert BITONAL_DPI <= scan < 1.1 * BITONAL_DPI


@pytest.mark.parametrize("level", TO_BITONAL_DPI)
@pytest.mark.parametrize("times", [2, 5])
def test_a_scan_that_a_page_enlarges_too_much_is_as_it_was(tmp_path, compress,  # noqa: F811
                                                           times, level):
    """It is left with 150 or 75 dpi: enough for a photo at the extreme level."""
    source = _save(tmp_path / "source.pdf", lambda doc: _enlarged(times)(
        doc, _bitonal(doc, _square_scan(800), "gray")))

    result = compress(source, level)

    _assert_original_images(source, result)


# ── wherever it is drawn ─────────────────────────────────────────────────


@pytest.mark.parametrize("level", TO_BITONAL_DPI)
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("kind", SCANS)
def test_no_scan_is_brought_below_200_dpi(document, kind, place, level):  # noqa: F811
    """It has all of its pixels, or at least those dpi. Where it would not, the
    document is given up, and Compress saves it with the images that it had."""
    for dpi, lines in itertools.product((450, 600), (LINES, ALL_DIFFERENT)):
        scan = (_scan(dpi, SHEET_WIDTH, lines) if place in SHEETS
                else _square_scan(dpi * SCAN_SIZE // 72, lines))
        before, after = (document(lambda doc, scan=scan: PLACES[place](
            doc, SCANS[kind](doc, scan))) for _ in range(2))

        if shrink_images(after, **utils._COMPRESS_LEVELS[level]):
            images = [image for images in placed_images(
                after, range(len(after))).values() for image in images]
            assert len(images) >= len(after)
            assert [image for image in images if image.width < scan.width
                    and image.dpi < BITONAL_DPI] == []
            assert max(map(_difference, before, after)) <= MAX_DIFFERENCE


# ── against the one resolution that rewrite_images has ───────────────────


def _rewritten_with_one_resolution(doc: pymupdf.Document, dpi: int,
                                   quality: int) -> None:
    doc.rewrite_images(dpi_threshold=dpi + 10, dpi_target=dpi, quality=quality)


def _option_values(doc: pymupdf.Document, monkeypatch: pytest.MonkeyPatch,
                   rewrite: Callable[[pymupdf.Document], None]) -> dict[str, object]:
    """Each option that MuPDF gets from *rewrite*, which changes nothing."""
    got = []
    with monkeypatch.context() as patch:
        patch.setattr(pymupdf.mupdf, "pdf_rewrite_images",
                      lambda _pdf, options: got.append(options))
        rewrite(doc)
    (options,) = got
    return {name: getattr(options, name) for name in dir(options)
            if "_image_" in name or name == "recompress_when"}


@pytest.mark.parametrize("level", LEVELS)
def test_only_the_resolution_of_a_scan_is_not_that_of_pymupdf(document,  # noqa: F811
                                                              monkeypatch, level):
    """And not at the low level. A version of PyMuPDF that makes its options in
    another way shows up here."""
    preset = utils._COMPRESS_LEVELS[level]
    doc = document(lambda doc: _page(doc, WHOLE_PAGE, _photo_as(_photo(doc))))

    ours = _option_values(doc, monkeypatch,
                          lambda doc: shrink_images(doc, **preset))
    theirs = _option_values(doc, monkeypatch,
                            lambda doc: _rewritten_with_one_resolution(doc, **preset))

    assert len(theirs) == 26
    assert {name: value for name, value in ours.items()
            if value != theirs[name]} == ({
                "bitonal_image_subsample_to": BITONAL_DPI,
                "bitonal_image_subsample_threshold": BITONAL_DPI + 10,
            } if level in TO_BITONAL_DPI else {})


@pytest.mark.parametrize("level", LEVELS)
def test_the_images_that_come_out_as_with_one_resolution(document, level):  # noqa: F811
    """The photos at every level, and the scans at the low one."""
    preset = utils._COMPRESS_LEVELS[level]
    builds = [*IMAGES.values()]
    if level not in TO_BITONAL_DPI:
        builds += [lambda doc: _dots(doc, "/ColorSpace/DeviceGray"),
                   lambda doc: _dots(doc, "/ImageMask true/Decode[1 0]")]

    def build(doc: pymupdf.Document) -> None:
        for image in builds:
            _page(doc, _at(40), _photo_as(image(doc)))

    ours, theirs = document(build), document(build)
    before = _images_in_use(ours)

    assert shrink_images(ours, **preset)
    _rewritten_with_one_resolution(theirs, **preset)

    assert _image_data(ours) == _image_data(theirs)
    assert not _images_in_use(ours) & before


# ── the resolution, for both engines ─────────────────────────────────────


@pytest.mark.parametrize(("dpi", "expected"), [
    (72, 200), (150, 200), (199, 200), (200, 200), (201, 201), (300, 300)])
def test_the_resolution_for_black_and_white(dpi, expected):
    assert dpi_for_bitonal(dpi) == expected


def _resolutions(command: list[str]) -> list[str]:
    return [argument for argument in command if "ImageResolution" in argument]


@pytest.mark.parametrize(("level", "dpi", "bitonal"), [
    ("extreme", 72, 200), ("recommended", 150, 200), ("low", 300, 300)])
def test_ghostscript_is_asked_for_these_resolutions(monkeypatch, tmp_path, level,
                                                    dpi, bitonal):
    assert _resolutions(_ghostscript_command(monkeypatch, tmp_path, level)) == [
        f"-dColorImageResolution={dpi}", f"-dGrayImageResolution={dpi}",
        f"-dMonoImageResolution={bitonal}"]


def test_ghostscript_and_pymupdf_take_it_from_one_place(monkeypatch, tmp_path,
                                                        document):  # noqa: F811
    """And the check of what comes out of PyMuPDF."""
    monkeypatch.setattr(image_rewrite, "dpi_for_bitonal", lambda dpi: dpi + 500)
    checked = []
    monkeypatch.setattr(image_rewrite, "is_damaged",
                        lambda *_images, **limits: checked.append(limits))
    doc = document(lambda doc: _page(doc, WHOLE_PAGE, _photo_as(_photo(doc))))

    options = _option_values(doc, monkeypatch,
                             lambda doc: shrink_images(doc, dpi=72, quality=40))
    command = _ghostscript_command(monkeypatch, tmp_path, "extreme")

    assert options["bitonal_image_subsample_to"] == 572
    assert checked[0] == {"dpi": 72, "bitonal_dpi": 572}
    assert "-dMonoImageResolution=572" in command
