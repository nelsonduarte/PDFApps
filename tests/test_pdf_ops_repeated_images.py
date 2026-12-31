"""Compress keeps an image that is drawn more than once sharp in every place,
and still shrinks it and the other images.

``app.pdf_ops.repeated_images`` makes a form of such an image while the
images of a document are rewritten, and draws a copy of it once. The first
tests go through ``_compress_pdf``, with Ghostscript and pikepdf disabled, so
the output is that of PyMuPDF, saved with ``garbage=4`` and opened again. The
others call ``shrink_images`` and the two functions of the module.

"Sharp" is, for each place, at least the dpi asked for at that level. The
images have more than that in the source, all of them.
"""

from __future__ import annotations

import io
import logging
import random
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageChops
from test_compress_original_images import (
    PASSWORD,
    _annotation,
    _form,
    _image_data,
    _layer,
    _page,
    _photo,
    _pixels,
    _save,
)
from test_pdf_ops_image_rewrite import (  # noqa: F401
    IMAGES,
    LEVELS,
    MAX_BLOCK_DIFF,
    SIDE,
    _add,
    _draw,
    _image,
    _key,
    _samples,
    _worst_blocks,
    compress,
    document,
)

from app import _font_subset, utils
from app.pdf_ops import image_rewrite
from app.pdf_ops.image_checks import placed_images
from app.pdf_ops.image_rewrite import shrink_images
from app.pdf_ops.pdf_source import entries
from app.pdf_ops.repeated_images import (
    unwrap_repeated_images,
    wrap_repeated_images,
)

DPI = {level: utils._COMPRESS_LEVELS[level]["dpi"] for level in LEVELS}
RECOMMENDED = {"dpi": 150, "quality": 65}


# ── documents ────────────────────────────────────────────────────────────


def _at(size: float, x: int = 10, y: int = 10, name: bytes = b"Photo") -> bytes:
    """The operators that draw an image *size* points wide and high."""
    return b"q %f 0 0 %f %d %d cm /%s Do Q " % (size, size, x, y, name)


def _photo_as(image: int, more: str = "") -> str:
    return f"/XObject<</Photo {image} 0 R{more}>>"


def _on_pages(*sizes: float, image: Callable[[pymupdf.Document], int] = _photo,
              ) -> Callable[[pymupdf.Document], None]:
    """A page for each of *sizes*, all with the same image."""
    def build(doc: pymupdf.Document) -> None:
        resources = _photo_as(image(doc))
        for size in sizes:
            _page(doc, _at(size), resources)
    return build


def _twice_on_a_page(doc: pymupdf.Document) -> None:
    _page(doc, _at(30) + _at(30, 50), _photo_as(_photo(doc)))


def _under_two_names(doc: pymupdf.Document) -> None:
    photo = _photo(doc)
    _page(doc, _at(30) + _at(30, 50, name=b"Same"),
          _photo_as(photo, f"/Same {photo} 0 R"))


def _in_a_form_and_out(doc: pymupdf.Document) -> None:
    photo = _photo(doc)
    form = _form(doc, _at(30), _photo_as(photo))
    for _ in range(2):
        _page(doc, b"/Fm Do " + _at(30, 50), _photo_as(photo, f"/Fm {form} 0 R"))


def _in_a_form_without_resources(doc: pymupdf.Document) -> None:
    """The form takes the photo from the page that draws it."""
    photo = _photo(doc)
    form = _add(doc, "<</Type/XObject/Subtype/Form/BBox[0 0 100 100]>>", _at(30))
    _page(doc, b"/Fm Do " + _at(30, 50), _photo_as(photo, f"/Fm {form} 0 R"))


def _in_annotations(doc: pymupdf.Document) -> None:
    photo = _photo(doc)
    for _ in range(2):
        page = _page(doc, b"", "")
        _annotation(doc, page, _form(doc, _at(40), _photo_as(photo)))


def _in_annotations_within_the_page(doc: pymupdf.Document) -> None:
    """These have no number of their own."""
    photo = _photo(doc)
    for _ in range(2):
        form = _form(doc, _at(40), _photo_as(photo))
        page = _page(doc, b"", "")
        doc.xref_set_key(page.xref, "Annots",
                         "[<</Type/Annot/Subtype/Stamp/F 4/Rect[0 0 100 100]"
                         f"/AP<</N {form} 0 R>>>>]")


def _tile(doc: pymupdf.Document, photo: int) -> int:
    """A pattern that draws *photo*."""
    return _add(doc, "<</PatternType 1/PaintType 1/TilingType 1/BBox[0 0 25 25]"
                     f"/XStep 25/YStep 25/Resources<<{_photo_as(photo)}>>>>",
                _at(20, 0, 0))


def _in_a_pattern_and_out(doc: pymupdf.Document) -> None:
    photo = _photo(doc)
    _page(doc, b"/Pattern cs /P scn 0 0 50 50 re f " + _at(40, 55, 55),
          f"{_photo_as(photo)}/Pattern<</P {_tile(doc, photo)} 0 R>>")


def _masked_state(doc: pymupdf.Document, photo: int) -> int:
    """A graphics state that masks with a group that draws *photo*."""
    group = _form(doc, _at(80), _photo_as(photo),
                  "/Group<</S/Transparency/CS/DeviceGray>>")
    return _add(doc, f"<</SMask<</S/Luminosity/G {group} 0 R>>>>")


def _in_a_graphics_state_and_out(doc: pymupdf.Document) -> None:
    photo = _photo(doc)
    _page(doc, _at(30) + b"/G gs 0 0 1 rg 45 45 50 50 re f ",
          f"{_photo_as(photo)}/ExtGState<</G {_masked_state(doc, photo)} 0 R>>")


def _with_an_escape_in_its_name(doc: pymupdf.Document) -> None:
    """The page writes the name in one way and its /Resources in another."""
    photo = _photo(doc)
    for _ in range(2):
        _page(doc, _at(40, name=b"A#20#62"), f"/XObject<</A#20b {photo} 0 R>>")


def _in_inherited_resources(doc: pymupdf.Document) -> None:
    pages = [_page(doc, _at(40), "").xref for _ in range(2)]
    for page in pages:
        doc.xref_set_key(page, "Resources", "null")
    parent = int(_key(doc, pages[0], "Parent").split()[0])
    doc.xref_set_key(parent, "Resources", f"<<{_photo_as(_photo(doc))}>>")


# The same photo in several places, with room for the other one below.
REPEATED: dict[str, Callable[[pymupdf.Document], None]] = {
    "pages": _on_pages(40, 40, 40),
    "pages, one size each": _on_pages(15, 80, 30),
    "one page": _twice_on_a_page,
    "two names": _under_two_names,
    "form and page": _in_a_form_and_out,
    "form without resources": _in_a_form_without_resources,
    "annotations": _in_annotations,
    "annotations within the page": _in_annotations_within_the_page,
    "pattern and page": _in_a_pattern_and_out,
    "graphics state and page": _in_a_graphics_state_and_out,
    "name with an escape": _with_an_escape_in_its_name,
    "inherited resources": _in_inherited_resources,
}


def _in_forms_of_a_page(doc: pymupdf.Document) -> None:
    photo = _photo(doc)
    forms = [_form(doc, _at(20, 30 * k), _photo_as(photo)) for k in range(3)]
    _page(doc, b"/F0 Do /F1 Do /F2 Do ", "/XObject<<" + "".join(
        f"/F{k} {form} 0 R" for k, form in enumerate(forms)) + ">>")


def _on_a_page_listed_3_times(doc: pymupdf.Document) -> None:
    page = _page(doc, _at(40), _photo_as(_photo(doc))).xref
    root = int(_key(doc, page, "Parent").split()[0])
    kids = _key(doc, root, "Kids").removesuffix("]")
    doc.xref_set_key(root, "Kids", f"{kids} {page} 0 R {page} 0 R]")
    doc.xref_set_key(root, "Count", str(len(doc) + 2))


def _everywhere(doc: pymupdf.Document) -> None:
    """Two pages that each draw it in a form, a pattern, a graphics state, an
    annotation and their own content."""
    photo = _photo(doc)
    tile, state = _tile(doc, photo), _masked_state(doc, photo)
    for _ in range(2):
        form = _form(doc, _at(30), _photo_as(photo))
        page = _page(doc, b"/Fm Do /Pattern cs /P scn 50 0 50 50 re f /G gs "
                     + _at(30, 50, 55),
                     f"{_photo_as(photo, f'/Fm {form} 0 R')}"
                     f"/Pattern<</P {tile} 0 R>>/ExtGState<</G {state} 0 R>>")
        _annotation(doc, page, _form(doc, _at(30, 10, 55), _photo_as(photo)))


VISITED = {**REPEATED, "forms of a page": _in_forms_of_a_page,
           "page listed 3 times": _on_a_page_listed_3_times,
           "everywhere": _everywhere}


def _another_photo(doc: pymupdf.Document) -> None:
    """A page with an image of its own, with as many pixels as the photo."""
    _page(doc, _at(80), _photo_as(IMAGES["gray profile"](doc)))


def _a_larger_photo(doc: pymupdf.Document) -> None:
    _page(doc, _at(80), _photo_as(_picture(doc, 480, 480, seed=1)))


def _soft_masked(doc: pymupdf.Document, mask: int) -> int:
    return _image(doc, "/DeviceRGB", _samples(3), f"/SMask {mask} 0 R")


def _dots(doc: pymupdf.Document, keys: str) -> int:
    """An image of 1 bit, darker in its upper half, with enough noise for it
    to be worth writing again."""
    noise = random.Random(7)
    rows = []
    for y in range(2 * SIDE):
        dark = 0.9 if y < SIDE else 0.2
        rows += [bytes(sum(3 << shift for shift in (0, 2, 4, 6)
                           if noise.random() < dark)
                       for _ in range(SIDE // 2))] * 2
    return _add(doc, f"<</Type/XObject/Subtype/Image/Width {4 * SIDE}"
                     f"/Height {4 * SIDE}/BitsPerComponent 1{keys}>>",
                b"".join(rows))


def _emoji_font(doc: pymupdf.Document, image: int) -> int:
    """A Type 3 font with a glyph, a, that draws *image*."""
    glyph = _add(doc, "<<>>", b"1 0 d0 q .9 0 0 .9 0 0 cm /Im Do Q")
    return _add(doc, "<</Type/Font/Subtype/Type3/FontBBox[0 0 1 1]"
                     "/FontMatrix[1 0 0 1 0 0]/FirstChar 97/LastChar 97"
                     "/Widths[1]/Encoding<</Type/Encoding/Differences[97/a]>>"
                     f"/CharProcs<</a {glyph} 0 R>>"
                     f"/Resources<</XObject<</Im {image} 0 R>>>>>>")


KEYS = "/Decode[1 0 1 0 1 0]/Interpolate true/Intent/Perceptual"


def _kept_with_a_glyph(doc: pymupdf.Document) -> None:
    """The glyph that draws it stays as it was, and there is one image."""
    image = _image(doc, "/DeviceRGB", _samples(3), KEYS)
    font = _emoji_font(doc, image)
    for _ in range(2):
        _page(doc, _at(40) + b"BT /F1 30 Tf 55 55 Td (a) Tj ET ",
              f"{_photo_as(image)}/Font<</F1 {font} 0 R>>")


def _kept_in_a_layer(doc: pymupdf.Document) -> None:
    """The layer that is off draws it larger than the page does, which has
    as many places in sight as there are calls."""
    layer = _layer(doc, on=False)
    image = _image(doc, "/DeviceRGB", _samples(3), KEYS)
    form = _form(doc, _at(20), _photo_as(image))
    _page(doc, b"/Fm Do 1 0 0 1 30 30 cm /Fm Do /OC /L BDC " + _at(90) + b"EMC ",
          f"{_photo_as(image, f'/Fm {form} 0 R')}/Properties<</L {layer}>>")


def _kept_in_a_button_that_is_pressed(doc: pymupdf.Document) -> None:
    """Pressed, which no page shows, the button draws it larger."""
    image = _image(doc, "/DeviceRGB", _samples(3), KEYS)
    small, large = (_form(doc, _at(size), _photo_as(image)) for size in (20, 90))
    page = _page(doc, b"", "")
    button = _add(doc, "<</Type/Annot/Subtype/Widget/FT/Btn/T(b)/F 4"
                       "/Rect[0 0 100 100]"
                       f"/AP<</N {small} 0 R/D {large} 0 R>>>>")
    doc.xref_set_key(page.xref, "Annots", f"[{button} 0 R]")


def _kept_with_a_colour_key(doc: pymupdf.Document) -> None:
    """MuPDF does not write it again, in one place or in many."""
    image = _image(doc, "/DeviceRGB", _samples(3), "/Mask[0 90 0 255 0 255]")
    for _ in range(2):
        _page(doc, _at(40), _photo_as(image))


def _kept_with_no_width(doc: pymupdf.Document) -> None:
    """It is there, as a dot, and has no size to be shrunk for."""
    image = _image(doc, "/DeviceRGB", _samples(3), KEYS)
    _page(doc, _at(0.0001) * 2, _photo_as(image))


KEPT = {name.removeprefix("_kept_"): build
        for name, build in list(globals().items())
        if name.startswith("_kept_")}


# ── what is compared ─────────────────────────────────────────────────────


def _images(doc: pymupdf.Document) -> list[int]:
    return [xref for xref in range(1, doc.xref_length())
            if _key(doc, xref, "Subtype") == "/Image"]


def _described(doc: pymupdf.Document) -> list[tuple[str, bytes]]:
    """The dictionary of each image, but for the numbers of the objects that
    it refers to, and its data."""
    return sorted((re.sub(r"\d+ 0 R", "R", doc.xref_object(xref)),
                   doc.xref_stream_raw(xref)) for xref in _images(doc))


def _least_dpi(doc: pymupdf.Document) -> float:
    return min(image.dpi for images in placed_images(doc, range(len(doc))).values()
               for image in images)


def _assert_drawn_as_before(before: pymupdf.Document,
                            after: pymupdf.Document) -> None:
    assert max(_worst_blocks(_draw(before), _draw(after))) <= MAX_BLOCK_DIFF


def _saved(doc: pymupdf.Document) -> pymupdf.Document:
    """*doc* saved as Compress does and opened again."""
    return pymupdf.open("pdf", doc.tobytes(garbage=4, deflate=True,
                                           use_objstms=True))


# ── a logo on every page ─────────────────────────────────────────────────

LOGO_PAGES = 10
# The size of the result, as a part of that of the source.
LOGO_SHARE = {"extreme": 0.25, "recommended": 0.5, "low": 0.75}


def _picture(doc: pymupdf.Document, width: int, height: int, seed: int) -> int:
    """A JPEG of soft spots of colour with some noise, as a photo has."""
    noise = random.Random(seed)
    size = (width, height)
    spots = Image.frombytes("RGB", (8, 6), noise.randbytes(8 * 6 * 3)).resize(
        size, Image.Resampling.BICUBIC)
    grain = Image.frombytes("RGB", size, noise.randbytes(width * height * 3))
    jpeg = io.BytesIO()
    ImageChops.add(spots, grain.point(lambda value: value // 24)).save(
        jpeg, "JPEG", quality=93)
    xref = _add(doc, f"<</Type/XObject/Subtype/Image/Width {width}"
                     f"/Height {height}/BitsPerComponent 8/ColorSpace/DeviceRGB>>",
                jpeg.getvalue(), raw=True)
    doc.xref_set_key(xref, "Filter", "/DCTDecode")
    return xref


@pytest.fixture(scope="module")
def logo_and_photos(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Ten pages with the same logo, each with a photo of its own."""
    def build(doc: pymupdf.Document) -> None:
        logo = _picture(doc, 600, 600, seed=100)
        for index in range(LOGO_PAGES):
            photo = _picture(doc, 1200, 900, seed=index)
            page = doc.new_page(width=300, height=300)
            contents = _add(doc, "<<>>", _at(40, 10, 250, b"Logo")
                            + b"q 240 0 0 180 30 30 cm /Photo Do Q")
            doc.xref_set_key(page.xref, "Contents", f"{contents} 0 R")
            doc.xref_set_key(page.xref, "Resources",
                             f"<<{_photo_as(photo, f'/Logo {logo} 0 R')}>>")

    return _save(tmp_path_factory.mktemp("logo") / "logótipo.pdf", build)


@pytest.mark.parametrize("level", LEVELS)
def test_a_logo_on_every_page_is_sharp_and_the_photos_shrink(
        logo_and_photos, compress, level):  # noqa: F811
    result = compress(logo_and_photos, level)

    with pymupdf.open(logo_and_photos) as before, pymupdf.open(result) as after:
        placed = placed_images(after, range(LOGO_PAGES))
        assert [len(images) for images in placed.values()] == [2] * LOGO_PAGES
        assert _least_dpi(after) >= DPI[level]
        # As small as the largest of its places allows, too.
        assert {images[0].width for images in placed.values()} == {
            {"extreme": 75, "recommended": 150, "low": 300}[level]}
        assert len(_images(after)) == LOGO_PAGES + 1
        assert not _image_data(before) & _image_data(after)
        _assert_drawn_as_before(before, after)
    assert (result.stat().st_size
            < logo_and_photos.stat().st_size * LOGO_SHARE[level])


# ── through _compress_pdf ────────────────────────────────────────────────


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("kind", REPEATED)
def test_a_photo_in_many_places_is_sharp_in_all(tmp_path, compress, kind,  # noqa: F811
                                                level):
    source = _save(tmp_path / "source.pdf", REPEATED[kind], _another_photo)

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _least_dpi(after) >= DPI[level]
        assert len(_images(after)) == len(_images(before)) == 2
        assert {_key(after, xref, "Filter") for xref in _images(after)} == {
            "/DCTDecode"}
        _assert_drawn_as_before(before, after)


@pytest.mark.parametrize("level", LEVELS)
def test_a_photo_in_two_places_with_twice_the_dpi(tmp_path, compress, level):  # noqa: F811
    """Its pixels are halved once. Twice, they would be just over half of
    what was asked for."""
    size = SIDE * 72 / (2.2 * DPI[level])
    source = _save(tmp_path / "two.pdf", _on_pages(size, size))

    result = compress(source, level)

    with pymupdf.open(result) as after:
        assert [[image.width for image in images]
                for images in placed_images(after, range(2)).values()
                ] == [[SIDE // 2]] * 2
        assert _least_dpi(after) >= DPI[level]


@pytest.mark.parametrize("level", LEVELS)
def test_a_photo_300_times_on_a_page_is_whole(tmp_path, compress, level):  # noqa: F811
    source = _save(tmp_path / "300.pdf", lambda doc: _page(
        doc, _at(80) * 300, _photo_as(_photo(doc))))

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        (images,) = placed_images(after, [0]).values()
        assert len(images) == 300
        assert _least_dpi(after) >= DPI[level]
        (image,) = _images(after)
        assert _key(after, image, "Filter") == "/DCTDecode"
        _assert_drawn_as_before(before, after)


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("kind", sorted(KEPT))
def test_an_image_that_is_kept_is_as_it_was_and_the_photo_shrinks(
        tmp_path, compress, kind, level):  # noqa: F811
    """There is one copy of it, with every key that it had."""
    source = _save(tmp_path / "kept.pdf", KEPT[kind], _a_larger_photo)

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        (kept,) = _image_data(before) & _image_data(after)
        (was,), (now,) = ([entry for entry in _described(doc) if entry[1] == kept]
                          for doc in (before, after))
        assert now == was
        assert len(_images(after)) == 2
        assert ([_pixels(page) for page in after][:-1]
                == [_pixels(page) for page in before][:-1])
        _assert_drawn_as_before(before, after)


@pytest.mark.parametrize("level", LEVELS)
def test_an_image_that_is_also_the_mask_of_another(tmp_path, compress, level):  # noqa: F811
    """Where it is a mask it stays as it was, for a mask is not shrunk."""
    def build(doc: pymupdf.Document) -> None:
        mask = _image(doc, "/DeviceGray", _samples(1))
        masked = _soft_masked(doc, mask)
        for _ in range(2):
            _page(doc, _at(40) + _at(40, 55, 55, b"Mask"),
                  _photo_as(masked, f"/Mask {mask} 0 R"))

    source = _save(tmp_path / "mask.pdf", build)

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        (masked,) = [xref for xref in _images(after)
                     if _key(after, xref, "SMask") != "null"]
        mask = int(_key(after, masked, "SMask").split()[0])
        assert _key(after, mask, "Width") == str(SIDE)
        assert after.xref_stream(mask) == _samples(1)
        assert len(_images(after)) == 3
        assert _least_dpi(after) >= DPI[level]
        assert {image.width for images in placed_images(after, range(2)).values()
                for image in images} != {SIDE}
        _assert_drawn_as_before(before, after)


@pytest.mark.parametrize("flags", [1, 2, 32, 4 | 2],
                         ids=["invisible", "hidden", "no view", "hidden, print"])
def test_a_photo_that_a_hidden_annotation_draws_larger(tmp_path, compress,  # noqa: F811
                                                       flags):
    """It is sharp when the annotation is shown, and that is still hidden."""
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc)
        page = _page(doc, _at(15) + _at(15, 30), _photo_as(photo))
        _annotation(doc, page, _form(doc, _at(60, 30, 30), _photo_as(photo)))
        doc.xref_set_key(page.annot_xrefs()[0][0], "F", str(flags))

    source = _save(tmp_path / "hidden.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        for doc in (before, after):
            annotation = doc[0].annot_xrefs()[0][0]
            assert _key(doc, annotation, "F") == str(flags)
            assert len(placed_images(doc, [0])[0]) == 2
            doc.xref_set_key(annotation, "F", "4")
            assert len(placed_images(doc, [0])[0]) == 3
        assert _least_dpi(after) >= DPI["recommended"]
        assert not _image_data(before) & _image_data(after)
        _assert_drawn_as_before(before, after)


def test_a_logo_in_a_file_with_a_password(tmp_path, compress, monkeypatch):  # noqa: F811
    """With no file of reduced fonts, the images are those of the source."""
    source = _save(tmp_path / "source.pdf", _on_pages(40, 40, 40),
                   encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=PASSWORD,
                   owner_pw=PASSWORD)
    result = tmp_path / "result.pdf"
    monkeypatch.setattr(_font_subset, "run_subset",
                        lambda *_args, **_kwargs: _font_subset.SUBSET_FAILED)

    utils._compress_pdf(str(source), str(result), password=PASSWORD)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert before.authenticate(PASSWORD)
        assert _least_dpi(after) >= DPI["recommended"]
        assert not _image_data(before) & _image_data(after)
        _assert_drawn_as_before(before, after)


@pytest.mark.parametrize("step", ["wrap_repeated_images",
                                  "unwrap_repeated_images"])
def test_an_error_on_the_way_leaves_every_image_as_it_was(
        tmp_path, compress, monkeypatch, caplog, step):  # noqa: F811
    real = getattr(image_rewrite, step)

    def fail_at_the_end(*args, **kwargs) -> None:
        real(*args, **kwargs)
        raise RuntimeError("text of the document")

    monkeypatch.setattr(image_rewrite, step, fail_at_the_end)
    source = _save(tmp_path / "source.pdf", _on_pages(40, 40), _another_photo)

    with caplog.at_level(logging.DEBUG):
        result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _described(after) == _described(before)
        assert [_pixels(page) for page in after] == [_pixels(page) for page in before]
    assert "image rewrite: RuntimeError" in caplog.text
    assert "text of the document" not in caplog.text


# ── the image that comes out ─────────────────────────────────────────────

ANY_IMAGE = {
    **IMAGES,
    "soft mask": lambda doc: _soft_masked(
        doc, _image(doc, "/DeviceGray", _samples(1))),
    "1 bit": lambda doc: _dots(doc, "/ColorSpace/DeviceGray"),
    "1 bit, inverted": lambda doc: _dots(doc, "/ColorSpace/DeviceGray/Decode[1 0]"),
    "image mask": lambda doc: _dots(doc, "/ImageMask true"),
}


@pytest.mark.parametrize("kind", ANY_IMAGE)
def test_it_is_the_image_of_a_page_with_the_largest_size(document, kind):  # noqa: F811
    """Its colour space, mask and data are those it gets in one place."""
    image = ANY_IMAGE[kind]
    once = document(_on_pages(60, image=image))
    many = document(_on_pages(30, 60, 45, image=image))
    before = _described(many)

    assert shrink_images(once, **RECOMMENDED)
    assert shrink_images(many, **RECOMMENDED)

    with _saved(once) as expected, _saved(many) as result:
        assert _described(result) == _described(expected)
        assert _described(result) != before
        assert _pixels(result[1]) == _pixels(expected[0])


# ── how often MuPDF comes to it ──────────────────────────────────────────


def _mark(doc: pymupdf.Document, stream: int, keyword: str) -> None:
    """An operator that MuPDF does not know: it warns each time it reads it."""
    doc.update_stream(stream, doc.xref_stream(stream) + f" {keyword} ".encode())


def _calls_of(doc: pymupdf.Document, image: int) -> list[int]:
    """The stream of each call of *image*, by a page or by anything else."""
    calls = []
    for xref in range(1, doc.xref_length()):
        for name in re.findall(rf"/(\w+) {image} 0 R",
                               _key(doc, xref, "Resources/XObject")):
            stream = (xref if doc.xref_is_stream(xref)
                      else int(_key(doc, xref, "Contents").split()[0]))
            calls += [stream] * doc.xref_stream(stream).count(b"/%s Do" % name.encode())
    return calls


@pytest.mark.parametrize("kind", VISITED)
def test_mupdf_comes_to_the_copy_as_often_as_to_a_page(document, monkeypatch,  # noqa: F811
                                                       kind):
    """It goes through the pages twice: to measure the images, and to write
    them. The first time tells every visit, and the second only the first of
    each stream, for the operator is not written with the rest of it."""
    def build(doc: pymupdf.Document) -> None:
        _page(doc, b"", "")
        VISITED[kind](doc)

    def wrap(doc: pymupdf.Document, *args, **kwargs) -> list:
        (image,) = repeated = wrap_repeated_images(doc, *args, **kwargs)
        (drawing,) = _calls_of(doc, image.copy)
        _mark(doc, drawing, "the_copy")
        _mark(doc, doc[0].get_contents()[0], "the_page")
        pymupdf.TOOLS.mupdf_warnings()  # and forget them
        return repeated

    monkeypatch.setattr(image_rewrite, "wrap_repeated_images", wrap)
    assert shrink_images(document(build), **RECOMMENDED)

    warned = Counter(re.findall("'(the_copy|the_page)'",
                                pymupdf.TOOLS.mupdf_warnings()))
    assert warned == {"the_page": 2, "the_copy": 2}


# ── the pages, and what points to them ───────────────────────────────────


def _with_a_structure(doc: pymupdf.Document) -> None:
    """Five pages with the same photo, bookmarks, links, an annotation and
    labels. The /Count of the last two is an object, and the labels are in a
    tree: PyMuPDF writes both again as it adds a page or deletes it."""
    _on_pages(*[40] * 5)(doc)
    doc.set_toc([[1, "First", 1], [2, "Last", 5]])
    for page, target in ((0, 4), (4, 1)):
        doc[page].insert_link({"kind": pymupdf.LINK_GOTO, "page": target,
                               "from": pymupdf.Rect(60, 60, 90, 90)})
    doc[4].add_text_annot((70, 10), "note")
    doc.xref_set_key(doc.pdf_catalog(), "PageLabels", "<</Kids[%d 0 R]>>" % _add(
        doc, "<</Limits[0 3]/Nums[0<</S/r>>3<</S/D/P(A-)>>]>>"))
    *_, fourth, fifth = pages = [f"{page.xref} 0 R" for page in doc]
    root = _key(doc, doc.page_xref(0), "Parent")
    count = _add(doc, "2")
    node = _add(doc, f"<</Type/Pages/Parent {root}/Count {count} 0 R"
                     f"/Kids[{fourth} {fifth}]>>")
    for page in (fourth, fifth):
        doc.xref_set_key(int(page.split()[0]), "Parent", f"{node} 0 R")
    doc.xref_set_key(int(root.split()[0]), "Kids",
                     f"[{' '.join(pages[:3])} {node} 0 R]")


def _structure(doc: pymupdf.Document) -> dict[str, object]:
    types = Counter(_key(doc, xref, "Type") for xref in range(1, doc.xref_length()))
    return {
        "pages": (len(doc), types["/Page"], types["/Pages"]),
        "bookmarks": doc.get_toc(),
        "labels": [page.get_label() for page in doc],
        "links": [[(link["page"], link["from"]) for link in page.get_links()]
                  for page in doc],
        "notes": [[note.info["content"] for note in page.annots()] for page in doc],
    }


def test_the_pages_and_what_points_to_them_come_out_as_they_were(tmp_path,
                                                                 compress):  # noqa: F811
    source = _save(tmp_path / "source.pdf", _with_a_structure)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert not _image_data(before) & _image_data(after)
        assert _structure(after) == _structure(before)
        assert _structure(after)["labels"] == ["i", "ii", "iii", "A-1", "A-2"]


def test_no_object_changes_but_the_image_and_what_draws(document):  # noqa: F811
    """What draws, a page or an annotation, MuPDF writes again by itself. The
    pages are open, and MuPDF then has no other page with their numbers."""
    doc = document(_with_a_structure)
    is_open = list(doc)
    pages = [page.xref for page in is_open]
    (photo,) = _images(doc)
    (note,) = doc[4].annots()
    note_form = int(_key(doc, note.xref, "AP/N").split()[0])
    before = _objects(doc)

    assert shrink_images(doc, **RECOMMENDED)

    after = _objects(doc)
    assert [page.xref for page in doc] == pages
    assert {xref for xref, was in enumerate(before, 1)
            if after[xref - 1] != was} == {photo, note_form, *pages}
    for page in pages:
        was, now = (entries(objects[page - 1][0]) for objects in (before, after))
        assert now == {**was, "Contents": now["Contents"],
                       "Resources": now["Resources"]}


# ── a document with no such image ────────────────────────────────────────


def _one_place_each(doc: pymupdf.Document) -> None:
    """Pages that share their /Resources, and each draws one of the photos."""
    kinds = ("gray profile", "wide RGB profile", "CMYK profile")
    names = "".join(f"/I{k} {IMAGES[kind](doc)} 0 R" for k, kind in enumerate(kinds))
    shared = _add(doc, f"<</XObject<<{names}>>>>")
    for k in range(len(kinds)):
        page = _page(doc, _at(80, name=b"I%d" % k), "")
        doc.xref_set_key(page.xref, "Resources", f"{shared} 0 R")


def _one_form_on_every_page(doc: pymupdf.Document) -> None:
    form = _form(doc, _at(80), _photo_as(_photo(doc)))
    for _ in range(3):
        _page(doc, b"/Fm Do /Fm Do ", f"/XObject<</Fm {form} 0 R>>")


def _a_page_and_a_glyph(doc: pymupdf.Document) -> None:
    photo = _photo(doc)
    _page(doc, _at(40) + b"BT /F1 30 Tf 55 55 Td (a) Tj ET ",
          f"{_photo_as(photo)}/Font<</F1 {_emoji_font(doc, photo)} 0 R>>")


def _drawn_once_and_named_twice(doc: pymupdf.Document) -> None:
    photo = _photo(doc)
    _page(doc, _at(40), _photo_as(photo))
    _page(doc, b"", _photo_as(photo))


NOT_REPEATED = {
    "one place each": _one_place_each,
    "one form": _one_form_on_every_page,
    "page and glyph": _a_page_and_a_glyph,
    "named and not drawn": _drawn_once_and_named_twice,
    "no image": lambda doc: _page(doc, b"0 0 50 50 re f ", ""),
}


def _objects(doc: pymupdf.Document) -> list[tuple[str, bytes | None]]:
    return [(doc.xref_object(xref), doc.xref_stream_raw(xref)
             if doc.xref_is_stream(xref) else None)
            for xref in range(1, doc.xref_length())]


@pytest.mark.parametrize("kind", NOT_REPEATED)
def test_a_document_with_no_repeated_image_is_rewritten_as_it_is(
        document, monkeypatch, kind):  # noqa: F811
    doc = document(NOT_REPEATED[kind])
    alone = document(NOT_REPEATED[kind])
    before = _objects(doc)

    placed = placed_images(doc, range(len(doc)))
    assert wrap_repeated_images(doc, placed, keep=()) == []
    assert _objects(doc) == before

    assert shrink_images(doc, **RECOMMENDED)
    monkeypatch.setattr(image_rewrite, "wrap_repeated_images",
                        lambda *_args, **_kwargs: [])
    assert shrink_images(alone, **RECOMMENDED)
    assert _objects(doc) == _objects(alone)


# ── wrap and unwrap ──────────────────────────────────────────────────────


@pytest.mark.parametrize("keep", [False, True])
def test_unwrapped_with_no_rewrite_it_is_the_same_object(document, keep):  # noqa: F811
    doc = document(_on_pages(40, 40, image=lambda doc: _image(
        doc, "/DeviceRGB", _samples(3), f"{KEYS}/Note(a\\)\\377)")))
    (image,) = _images(doc)
    before = _objects(doc)

    repeated = wrap_repeated_images(doc, placed_images(doc, range(2)),
                                    keep={image} if keep else ())

    assert [wrapped.xref for wrapped in repeated] == [image]
    assert _key(doc, image, "Subtype") == "/Form"
    unwrap_repeated_images(doc, repeated)
    assert _objects(doc)[:len(before)] == before
