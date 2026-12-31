"""Compress keeps the colours of the images it re-encodes.

``app.pdf_ops.image_rewrite`` re-encodes the images of a document as JPEG
and gives each new one the colour space its pixels are in. The first tests
go through ``_compress_pdf``, with Ghostscript and pikepdf disabled, so the
output is that of PyMuPDF. The others call ``shrink_images`` itself.

What is compared is the page as drawn. The profiles are written here, so
that no test depends on a file of the system, and each one is far enough
from the device space with as many components for a wrong one to show.
"""

from __future__ import annotations

import io
import os
import random
import struct
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# app.i18n.t() needs a QCoreApplication (QSettings); offscreen keeps CI
# display-free.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

_unused_app = QApplication.instance() or QApplication([])

import pymupdf
from PIL import Image, ImageChops

from app import utils
from app.pdf_ops import image_rewrite
from app.pdf_ops.image_rewrite import shrink_images

LEVELS = ("extreme", "recommended", "low")
DEVICE_SPACES = {1: "/DeviceGray", 3: "/DeviceRGB", 4: "/DeviceCMYK"}

# The side of the images, in pixels, and of the pages, in points: 288 dpi,
# which every level brings down.
SIDE = 400
PAGE = 100
# The pages are compared in blocks of 10 x 10 points, by the mean of each
# channel (0-255). Measured on these images at the three levels, with PyMuPDF
# 1.28.2 and 2.3: JPEG moves no block by more than 8, and the colour space of
# the old image moves one of them by 21 at least.
BLOCKS = (PAGE // 10, PAGE // 10)
MAX_BLOCK_DIFF = 12


# ── colour profiles ──────────────────────────────────────────────────────

# The D50 white of a profile, and the red, green and blue of sRGB and of
# Adobe RGB (1998) adapted to it.
_WHITE = (0.9642, 1.0, 0.8249)
_SRGB = ((0.43607, 0.22249, 0.01392), (0.38515, 0.71687, 0.09708),
         (0.14307, 0.06061, 0.71410))
_ADOBE_RGB = ((0.60974, 0.31111, 0.01947), (0.20528, 0.62567, 0.06087),
              (0.14919, 0.06322, 0.74457))


def _xyz(value: tuple) -> bytes:
    return b"XYZ " + bytes(4) + struct.pack(
        ">3i", *(round(v * 65536) for v in value))


def _gamma(value: float) -> bytes:
    return b"curv" + bytes(4) + struct.pack(">IH", 1, round(value * 256))


def _profile(kind: bytes, space: bytes, **tags: bytes) -> bytes:
    """An ICC version 2 profile with *tags*, a white and a description."""
    name = b"test\0"
    tags = {"desc": b"desc" + bytes(4) + struct.pack(">I", len(name)) + name
            + bytes(78), "wtpt": _xyz(_WHITE), **tags}
    offset = 128 + 4 + 12 * len(tags)
    table, data = struct.pack(">I", len(tags)), b""
    for tag, body in tags.items():
        table += tag.encode() + struct.pack(">II", offset + len(data), len(body))
        data += body + bytes(-len(body) % 4)
    header = (struct.pack(">I", offset + len(data)) + bytes(4) + b"\x02\x40\0\0"
              + kind + space + b"XYZ " + struct.pack(">6H", 2026, 1, 1, 0, 0, 0)
              + b"acsp" + bytes(28)
              + struct.pack(">3i", *(round(v * 65536) for v in _WHITE)))
    return header.ljust(128, b"\0") + table + data


def _gray_profile() -> bytes:
    return _profile(b"mntr", b"GRAY", kTRC=_gamma(2.2))


def _rgb_profile(primaries: tuple) -> bytes:
    red, green, blue = map(_xyz, primaries)
    curve = _gamma(2.2)
    return _profile(b"mntr", b"RGB ", rXYZ=red, gXYZ=green, bXYZ=blue,
                    rTRC=curve, gTRC=curve, bTRC=curve)


def _cmyk_profile() -> bytes:
    """Inks that take light away in proportion: a table with the colour of
    the 16 corners, which the reader interpolates."""
    corners = []
    for corner in range(16):
        *inks, black = ((corner >> bit) & 1 for bit in (3, 2, 1, 0))
        light = [max(0.12, (1 - ink) * (1 - 0.9 * black)) for ink in inks]
        corners += [round(32768 * sum(part * primary[axis] for part, primary
                                      in zip(light, _SRGB)))
                    for axis in range(3)]
    identity = (65536, 0, 0, 0, 65536, 0, 0, 0, 65536)
    line = (0, 65535)
    table = (b"mft2" + bytes(4) + bytes([4, 3, 2, 0])
             + struct.pack(">9i2H", *identity, 2, 2)
             + struct.pack(">8H", *line * 4) + struct.pack(">48H", *corners)
             + struct.pack(">6H", *line * 3))
    return _profile(b"prtr", b"CMYK", A2B0=table)


GRAY = _gray_profile()
SRGB = _rgb_profile(_SRGB)
WIDE = _rgb_profile(_ADOBE_RGB)
CMYK = _cmyk_profile()


# ── documents ────────────────────────────────────────────────────────────


def _samples(components: int, low: int = 40, high: int = 200) -> bytes:
    """A slope in each component, one shifted from the other, with a little
    noise: smooth enough for JPEG, and Flate barely shrinks it."""
    noise = random.Random(components).randbytes(SIDE * SIDE * components)
    slope = [low + (high - low - 8) * i // SIDE for i in range(SIDE)]
    return bytes(
        slope[(x + y + 90 * c) % SIDE] + noise[(y * SIDE + x) * components + c] % 8
        for y in range(SIDE) for x in range(SIDE) for c in range(components))


def _add(doc: pymupdf.Document, source: str, stream: bytes | None = None,
         *, raw: bool = False) -> int:
    xref = doc.get_new_xref()
    doc.update_object(xref, source)
    if stream is not None:
        doc.update_stream(xref, stream, compress=not raw)
    return xref


def _icc(doc: pymupdf.Document, profile: bytes, components: int) -> str:
    return f"[/ICCBased {_add(doc, f'<</N {components}>>', profile)} 0 R]"


def _image(doc: pymupdf.Document, space: str, samples: bytes,
           extra: str = "") -> int:
    return _add(doc, f"<</Type/XObject/Subtype/Image/Width {SIDE}/Height {SIDE}"
                     f"/BitsPerComponent 8/ColorSpace {space}{extra}>>", samples)


def _jpeg_image(doc: pymupdf.Document, space: str, mode: str, samples: bytes,
                quality: int = 92, extra: str = "") -> int:
    jpeg = io.BytesIO()
    Image.frombytes(mode, (SIDE, SIDE), samples).save(jpeg, "JPEG",
                                                      quality=quality)
    xref = _add(doc, f"<</Type/XObject/Subtype/Image/Width {SIDE}/Height {SIDE}"
                     f"/BitsPerComponent 8/ColorSpace {space}{extra}>>",
                jpeg.getvalue(), raw=True)
    doc.xref_set_key(xref, "Filter", "/DCTDecode")
    return xref


def _page(doc: pymupdf.Document, xobject: int, scale: int = PAGE) -> None:
    """A page with *xobject*, enlarged *scale* times, on an orange ground."""
    page = doc.new_page(width=PAGE, height=PAGE)
    contents = _add(doc, "<<>>", b"1 0.6 0.2 rg 0 0 %d %d re f q %d 0 0 %d 0 0"
                                 b" cm /X Do Q" % (PAGE, PAGE, scale, scale))
    doc.xref_set_key(page.xref, "Contents", f"{contents} 0 R")
    doc.xref_set_key(page.xref, "Resources", f"<</XObject<</X {xobject} 0 R>>>>")


def _form(doc: pymupdf.Document, image: int) -> int:
    """A form that enlarges *image* itself. MuPDF measures the dpi of an
    image within its form, so a scale outside would change the pixels too,
    and here only the colours are under test."""
    return _add(doc, f"<</Type/XObject/Subtype/Form/BBox[0 0 {PAGE} {PAGE}]"
                     f"/Resources<</XObject<</Im {image} 0 R>>>>>>",
                b"q %d 0 0 %d 0 0 cm /Im Do Q" % (PAGE, PAGE))


def _palette(components: int) -> str:
    """Up in the first component, down in the second, and so on."""
    return "<" + "".join(f"{255 - level if c % 2 else level:02x}"
                         for level in range(256) for c in range(components)) + ">"


IMAGES: dict[str, Callable[[pymupdf.Document], int]] = {
    "gray profile": lambda doc: _image(doc, _icc(doc, GRAY, 1), _samples(1)),
    "wide RGB profile": lambda doc: _image(doc, _icc(doc, WIDE, 3), _samples(3)),
    "CMYK profile": lambda doc: _image(doc, _icc(doc, CMYK, 4),
                                       _samples(4, 40, 130)),
    "wide RGB JPEG": lambda doc: _jpeg_image(doc, _icc(doc, WIDE, 3), "RGB",
                                             _samples(3)),
    "gray profile, inverted": lambda doc: _image(
        doc, _icc(doc, GRAY, 1), _samples(1), "/Decode[1 0]"),
    "wide RGB profile, inverted": lambda doc: _image(
        doc, _icc(doc, WIDE, 3), _samples(3, 5, 240), "/Decode[1 0 1 0 1 0]"),
    "indexed, wide RGB profile": lambda doc: _image(
        doc, f"[/Indexed {_icc(doc, WIDE, 3)} 255 {_palette(3)}]", _samples(1)),
    "indexed, gray profile": lambda doc: _image(
        doc, f"[/Indexed {_icc(doc, GRAY, 1)} 255 {_palette(1)}]", _samples(1)),
}


def _save(path: Path, build: Callable[[pymupdf.Document], None]) -> Path:
    with pymupdf.open() as doc:
        build(doc)
        doc.save(path)
    return path


# ── what is compared ─────────────────────────────────────────────────────


def _draw(doc: pymupdf.Document) -> list[Image.Image]:
    drawn = []
    for page in doc:
        pix = page.get_pixmap(alpha=False)
        drawn.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
    return drawn


def _worst_blocks(before: list[Image.Image],
                  after: list[Image.Image]) -> list[int]:
    """The largest difference between two blocks, for each page."""
    assert [page.size for page in before] == [page.size for page in after]
    return [
        max(high for _low, high in ImageChops.difference(
            *(page.resize(BLOCKS, Image.Resampling.BOX)
              for page in pages)).getextrema())
        for pages in zip(before, after)]


def _images_in_use(doc: pymupdf.Document) -> set[int]:
    return {entry[0] for page in doc for entry in page.get_images()}


def _key(doc: pymupdf.Document, xref: int, key: str) -> str:
    return doc.xref_get_key(xref, key)[1]


def _jpeg_components(doc: pymupdf.Document, xref: int) -> int:
    assert _key(doc, xref, "Filter") == "/DCTDecode"
    with Image.open(io.BytesIO(doc.xref_stream_raw(xref))) as image:
        return len(image.getbands())


# ── through _compress_pdf ────────────────────────────────────────────────


@pytest.fixture
def compress(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable:
    """Compress with PyMuPDF alone and return the path of the result."""
    monkeypatch.setattr(utils, "_find_gs", lambda: None)
    monkeypatch.setitem(sys.modules, "pikepdf", None)

    def run(source: Path, level: str = "recommended") -> Path:
        result = tmp_path / "saída ç.pdf"
        before, after = utils._compress_pdf(str(source), str(result), level=level)
        assert after < before
        return result

    return run


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("kind", ["gray profile", "wide RGB profile",
                                  "CMYK profile"])
def test_an_image_with_a_profile_is_drawn_as_before(tmp_path, compress, kind,
                                                    level):
    source = _save(tmp_path / "origem é.pdf",
                   lambda doc: _page(doc, IMAGES[kind](doc)))

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        (image,) = _images_in_use(after)
        assert _worst_blocks(_draw(before), _draw(after))[0] <= MAX_BLOCK_DIFF
        assert (_key(after, image, "ColorSpace")
                == DEVICE_SPACES[_jpeg_components(after, image)])


def test_an_image_shared_by_pages_and_a_form_is_drawn_as_before(tmp_path,
                                                                compress):
    def build(doc: pymupdf.Document) -> None:
        image = IMAGES["wide RGB profile"](doc)
        _page(doc, image)
        _page(doc, image)
        _page(doc, _form(doc, image), scale=1)
        _page(doc, _form(doc, IMAGES["gray profile"](doc)), scale=1)

    source = _save(tmp_path / "shared.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert max(_worst_blocks(_draw(before), _draw(after))) <= MAX_BLOCK_DIFF
        assert len(_images_in_use(after)) == 2


@pytest.mark.parametrize("components", sorted(DEVICE_SPACES))
def test_an_image_without_a_profile_keeps_its_colour_space(tmp_path, compress,
                                                           components):
    space = DEVICE_SPACES[components]
    source = _save(tmp_path / "device.pdf", lambda doc: _page(
        doc, _image(doc, space, _samples(components))))

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        (image,) = _images_in_use(after)
        assert _jpeg_components(after, image) == components
        assert _key(after, image, "ColorSpace") == space
        assert _worst_blocks(_draw(before), _draw(after))[0] <= MAX_BLOCK_DIFF


@pytest.mark.parametrize("pages", [1, 2])
def test_an_image_that_is_not_rewritten_keeps_its_profile(tmp_path, compress,
                                                          pages):
    """A JPEG that a new one would not make smaller, next to one that is
    rewritten. On two pages MuPDF gets a copy of it, which is a new object and
    still has the colours of the old one."""
    def build(doc: pymupdf.Document) -> None:
        image = _jpeg_image(doc, _icc(doc, WIDE, 3), "RGB", _samples(3), quality=5)
        for _ in range(pages):
            _page(doc, image, scale=4 * PAGE)
        _page(doc, IMAGES["gray profile"](doc))

    source = _save(tmp_path / "kept.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        (old,), (new,) = ({entry[0] for entry in doc[0].get_images()}
                          for doc in (before, after))
        assert after.xref_stream_raw(new) == before.xref_stream_raw(old)
        space = _key(after, new, "ColorSpace")
        assert space.startswith("[/ICCBased")
        assert after.xref_stream(int(space.split()[1])) == WIDE
        assert _worst_blocks(_draw(before), _draw(after))[:pages] == [0] * pages


def test_a_bundle_without_the_module_is_an_error(tmp_path, compress,
                                                 monkeypatch):
    """The images must not stay as they are without a word."""
    monkeypatch.setitem(sys.modules, "app.pdf_ops.image_rewrite", None)
    source = _save(tmp_path / "source.pdf", lambda doc: _page(
        doc, IMAGES["wide RGB profile"](doc)))
    with pytest.raises(ImportError):
        compress(source)


# ── shrink_images ────────────────────────────────────────────────────────


@pytest.fixture
def document() -> Callable:
    """Open a document as if from a file: its objects are not new ones."""
    opened = []

    def build(fill: Callable[[pymupdf.Document], None]) -> pymupdf.Document:
        with pymupdf.open() as doc:
            fill(doc)
            opened.append(pymupdf.open("pdf", doc.tobytes()))
        return opened[-1]

    yield build
    for doc in opened:
        doc.close()


def test_the_images_are_rewritten_in_one_call(document, monkeypatch):
    calls = []
    monkeypatch.setattr(pymupdf.Document, "rewrite_images",
                        lambda _doc, *args, **kwargs: calls.append((args, kwargs)))
    shrink_images(document(lambda doc: doc.new_page()), dpi=150, quality=65)
    ((args, kwargs),) = calls
    assert args == ()
    assert list(kwargs) == ["options"]


@pytest.mark.parametrize("kind", sorted(IMAGES))
def test_the_colour_space_of_a_new_jpeg_is_that_of_its_pixels(document, kind):
    doc = document(lambda doc: _page(doc, IMAGES[kind](doc)))
    before, old = _draw(doc), _images_in_use(doc)

    shrink_images(doc, dpi=150, quality=65)

    (image,) = _images_in_use(doc)
    assert image not in old
    assert _worst_blocks(before, _draw(doc))[0] <= MAX_BLOCK_DIFF
    assert (_key(doc, image, "ColorSpace")
            == DEVICE_SPACES[_jpeg_components(doc, image)])
    assert _key(doc, image, "Decode") == "null"


@pytest.mark.parametrize("extra", ["/Mask[0 60 0 255 0 255]", "matte"])
def test_a_colour_key_or_a_matte_keeps_the_image_as_it_was(document, extra):
    """Both name colours in the space of the old image, so they would not
    fit a new one."""
    def build(doc: pymupdf.Document) -> None:
        keys = extra
        if extra == "matte":
            mask = _image(doc, "/DeviceGray", _samples(1), "/Matte[0.1 0.8 0.2]")
            keys = f"/SMask {mask} 0 R"
        _page(doc, _image(doc, _icc(doc, WIDE, 3), _samples(3), keys))

    doc = document(build)
    before, old = _draw(doc), _images_in_use(doc)
    dictionaries = {xref: doc.xref_object(xref) for xref in old}

    shrink_images(doc, dpi=150, quality=65)

    assert {xref: doc.xref_object(xref)
            for xref in _images_in_use(doc)} == dictionaries
    assert _worst_blocks(before, _draw(doc))[0] == 0


@pytest.mark.parametrize("mode", ["L", "RGB"])
def test_the_copy_of_a_soft_mask_stays_gray(document, mode):
    """MuPDF copies the mask of a new image without re-encoding it. A soft
    mask is always in /DeviceGray, whatever its JPEG holds."""
    components = len(mode)

    def build(doc: pymupdf.Document) -> None:
        mask = _jpeg_image(doc, DEVICE_SPACES[components], mode,
                           _samples(components))
        _page(doc, _image(doc, _icc(doc, WIDE, 3), _samples(3),
                          f"/SMask {mask} 0 R"))

    doc = document(build)
    before = _draw(doc)

    shrink_images(doc, dpi=150, quality=65)

    (image,) = _images_in_use(doc)
    mask = int(_key(doc, image, "SMask").split()[0])
    assert _key(doc, image, "ColorSpace") == "/DeviceRGB"
    assert _jpeg_components(doc, mask) == components
    assert _key(doc, mask, "ColorSpace") == "/DeviceGray"
    assert _worst_blocks(before, _draw(doc))[0] <= MAX_BLOCK_DIFF


@pytest.mark.parametrize("by_reference", [False, True],
                         ids=["in the catalog", "by reference"])
@pytest.mark.parametrize("profile", [SRGB, WIDE], ids=["sRGB", "wide"])
def test_an_output_intent_does_not_change_the_colours(document, profile,
                                                      by_reference):
    """/DeviceRGB is drawn through the profile of the output intent."""
    def build(doc: pymupdf.Document) -> None:
        _page(doc, _image(doc, _icc(doc, profile, 3), _samples(3)))
        intent = _add(doc, "<</N 3>>", WIDE)
        intents = ("[<</Type/OutputIntent/S/GTS_PDFA1/OutputConditionIdentifier(wide)"
                   f"/DestOutputProfile {intent} 0 R>>]")
        doc.xref_set_key(doc.pdf_catalog(), "OutputIntents",
                         f"{_add(doc, intents)} 0 R" if by_reference else intents)

    doc = document(build)
    before = _draw(doc)

    shrink_images(doc, dpi=150, quality=65)

    (image,) = _images_in_use(doc)
    assert _jpeg_components(doc, image) == 3
    assert _worst_blocks(before, _draw(doc))[0] <= MAX_BLOCK_DIFF


def test_an_image_of_many_pixels_gets_its_colour_space_too(document,
                                                           monkeypatch):
    """Pillow refuses to open an image over twice its limit, which stands in
    here for one of 200 million pixels."""
    doc = document(lambda doc: _page(doc, IMAGES["gray profile"](doc)))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)

    shrink_images(doc, dpi=150, quality=65)

    (image,) = _images_in_use(doc)
    assert _key(doc, image, "ColorSpace") == "/DeviceRGB"


# ── the module ───────────────────────────────────────────────────────────


def test_importing_the_module_loads_no_qt(tmp_path):
    script = tmp_path / "probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        f"import {image_rewrite.__name__}\n"
        "loaded = sorted(m for m in ('PySide6', 'shiboken6', 'qtawesome',\n"
        "                            'pymupdf', 'app.utils', 'app.i18n')\n"
        "                if m in sys.modules)\n"
        "assert loaded == [], loaded\n",
        encoding="utf-8")
    result = subprocess.run([sys.executable, "-I", "-B", str(script)],
                            check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
