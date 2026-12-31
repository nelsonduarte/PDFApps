"""Compress delivers the original images when new ones would not do.

That is when a rewrite of the images ends in an error, when one of them
comes out damaged, or when the document has something else that a rewrite
drops or spoils. The file is then the one that pass B started from, with its
fonts reduced and every image as it was, and never a document that is half
rewritten.

The first tests go through ``_compress_pdf``, with Ghostscript and pikepdf
disabled, so the output is that of PyMuPDF. The others call
``shrink_images`` and ``app.pdf_ops.image_checks`` themselves.
"""

from __future__ import annotations

import io
import logging
import random
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pymupdf
import pytest
from _redaction_fixtures import inherit_rotate, own_rotate
from PIL import Image, features
from test_pdf_ops_image_rewrite import (  # noqa: F401
    CMYK,
    GRAY,
    LEVELS,
    MAX_BLOCK_DIFF,
    PAGE,
    SIDE,
    WIDE,
    _add,
    _icc,
    _image,
    _key,
    _samples,
    _worst_blocks,
    compress,
    document,
)

from app import _font_subset, utils
from app.pdf_ops import image_rewrite
from app.pdf_ops.image_checks import (
    PlacedImage,
    can_rewrite_images,
    is_damaged,
    placed_images,
)
from app.pdf_ops.image_rewrite import shrink_images

FONTS_SKIPPED = "passB_fonts_skipped"
PASSWORD = "sénha 1"
SECRET = "text of the document"

# What the pages draw, and where: a photo, and below it a flat colour.
PHOTO = b"q 80 0 0 80 10 10 cm /Photo Do Q "
PHOTO_AREA = pymupdf.Rect(10, 10, 90, 90)
FILL = b"0 0 100 9 re f "
FILL_AREA = pymupdf.Rect(0, 92, 100, 100)


# ── documents ────────────────────────────────────────────────────────────


def _photo(doc: pymupdf.Document, extra: str = "") -> int:
    """An image that every level shrinks: 360 dpi in the 80 points of PHOTO."""
    return _image(doc, _icc(doc, WIDE, 3), _samples(3), extra)


def _photo_name(doc: pymupdf.Document, extra: str = "") -> str:
    return f"/XObject<</Photo {_photo(doc, extra)} 0 R>>"


def _page(doc: pymupdf.Document, contents: bytes, resources: str) -> pymupdf.Page:
    page = doc.new_page(width=PAGE, height=PAGE)
    # Not compressed, so that the result is smaller even where no image is,
    # or where it has a new image next to the old one.
    stream = _add(doc, "<<>>", contents + b" " * 40_000, raw=True)
    doc.xref_set_key(page.xref, "Contents", f"{stream} 0 R")
    doc.xref_set_key(page.xref, "Resources", f"<<{resources}>>")
    return page


def _form(doc: pymupdf.Document, contents: bytes, resources: str,
          extra: str = "") -> int:
    return _add(doc, f"<</Type/XObject/Subtype/Form/BBox[0 0 {PAGE} {PAGE}]"
                     f"{extra}/Resources<<{resources}>>>>", contents)


def _annotation(doc: pymupdf.Document, page: pymupdf.Page, form: int,
                extra: str = "") -> None:
    stamp = _add(doc, f"<</Type/Annot/Subtype/Stamp/F 4/Rect[0 0 {PAGE} {PAGE}]"
                      f"/AP<</N {form} 0 R>>{extra}>>")
    doc.xref_set_key(page.xref, "Annots", f"[{stamp} 0 R]")


def _emoji_page(doc: pymupdf.Document) -> None:
    """A page with a glyph that draws an image, and a photo."""
    glyph = _add(doc, "<<>>", b"1 0 d0 q .9 0 0 .9 0 0 cm /Im Do Q")
    emoji = _image(doc, "/DeviceRGB", _samples(3))
    font = _add(doc, "<</Type/Font/Subtype/Type3/FontBBox[0 0 1 1]"
                     "/FontMatrix[1 0 0 1 0 0]/FirstChar 97/LastChar 97/Widths[1]"
                     "/Encoding<</Type/Encoding/Differences[97/a]>>"
                     f"/CharProcs<</a {glyph} 0 R>>"
                     f"/Resources<</XObject<</Im {emoji} 0 R>>>>>>")
    _page(doc, PHOTO + b"BT /F1 10 Tf 0 90 Td (a) Tj ET ",
          f"{_photo_name(doc)}/Font<</F1 {font} 0 R>>")


def _two_photos_and_an_emoji(doc: pymupdf.Document) -> None:
    gray = _image(doc, _icc(doc, GRAY, 1), _samples(1))
    _page(doc, PHOTO, f"/XObject<</Photo {gray} 0 R>>")
    _emoji_page(doc)


def _photo_in_an_enlarged_form(doc: pymupdf.Document) -> None:
    """The form draws the photo at 8 points, and the page draws it at 80."""
    form = _form(doc, b"q 8 0 0 8 1 1 cm /Photo Do Q", _photo_name(doc))
    _page(doc, b"q 10 0 0 10 0 0 cm /Fm Do Q ", f"/XObject<</Fm {form} 0 R>>")


def _photo_in_an_enlarged_pattern(doc: pymupdf.Document) -> None:
    tile = _add(doc, "<</PatternType 1/PaintType 1/TilingType 1/BBox[0 0 1 1]"
                     "/XStep 1/YStep 1/Matrix[80 0 0 80 10 10]"
                     f"/Resources<<{_photo_name(doc)}>>>>", b"/Photo Do")
    _page(doc, b"/Pattern cs /P scn 10 10 80 80 re f ",
          f"/Pattern<</P {tile} 0 R>>")


DAMAGED: dict[str, Callable[[pymupdf.Document], None]] = {
    "enlarged form": _photo_in_an_enlarged_form,
    "enlarged pattern": _photo_in_an_enlarged_pattern,
}


def _in_page(doc: pymupdf.Document, fill: bytes, space: str) -> None:
    _page(doc, fill + PHOTO, f"{_photo_name(doc)}/ColorSpace<<{space}>>")


def _in_colour_spaces_with_a_number(doc: pymupdf.Document, fill: bytes,
                                    space: str) -> None:
    spaces = _add(doc, f"<<{space}>>")
    _page(doc, fill + PHOTO, f"{_photo_name(doc)}/ColorSpace {spaces} 0 R")


def _inherited(doc: pymupdf.Document, fill: bytes, space: str) -> None:
    page = _page(doc, fill + PHOTO, "")
    resources = f"<<{_photo_name(doc)}/ColorSpace<<{space}>>>>"
    parent = int(_key(doc, page.xref, "Parent").split()[0])
    doc.xref_set_key(page.xref, "Resources", "null")
    doc.xref_set_key(parent, "Resources", resources)


def _in_form(doc: pymupdf.Document, fill: bytes, space: str) -> None:
    form = _form(doc, fill, f"/ColorSpace<<{space}>>")
    _page(doc, b"/Fm Do " + PHOTO,
          f"/XObject<</Fm {form} 0 R/Photo {_photo(doc)} 0 R>>")


def _in_annotation(doc: pymupdf.Document, fill: bytes, space: str) -> None:
    page = _page(doc, PHOTO, _photo_name(doc))
    _annotation(doc, page, _form(doc, fill, f"/ColorSpace<<{space}>>"))


DEFAULT_SPACE_AT = {
    "page": _in_page,
    "colour spaces with a number": _in_colour_spaces_with_a_number,
    "inherited": _inherited,
    "form": _in_form,
    "annotation": _in_annotation,
}


class Default(NamedTuple):
    """A device space that a document gives another meaning to: a fill in
    it, and the colour space that it stands for."""

    fill: bytes
    space: Callable[[pymupdf.Document], str]


DEFAULTS = {
    "DefaultGray": Default(
        b".6 g " + FILL,
        lambda _doc: "[/CalGray<</WhitePoint[.95 1 1.09]/Gamma 5>>]"),
    "DefaultRGB": Default(
        b".6 .6 .6 rg " + FILL,
        lambda _doc: "[/CalRGB<</WhitePoint[.95 1 1.09]/Gamma[5 5 5]>>]"),
    "DefaultCMYK": Default(
        b".4 .4 .4 0 k " + FILL, lambda doc: _icc(doc, CMYK, 4)),
}


def _layer(doc: pymupdf.Document, *, on: bool) -> str:
    """A layer of *doc*, on or off as it opens."""
    group = f"{_add(doc, '<</Type/OCG/Name(layer)>>')} 0 R"
    state = "ON" if on else "OFF"
    doc.xref_set_key(doc.pdf_catalog(), "OCProperties",
                     f"<</OCGs[{group}]/D<</Order[{group}]/{state}[{group}]>>>>")
    return group


def _photo_in_layer(doc: pymupdf.Document, layer: str) -> None:
    _page(doc, PHOTO, _photo_name(doc, f"/OC {layer}"))


def _photo_in_group_of_layers(doc: pymupdf.Document, layer: str) -> None:
    _page(doc, PHOTO, _photo_name(doc, f"/OC<</Type/OCMD/OCGs[{layer}]>>"))


def _photo_in_layer_within_a_form(doc: pymupdf.Document, layer: str) -> None:
    form = _form(doc, PHOTO, _photo_name(doc, f"/OC {layer}"))
    _page(doc, b"/Fm Do ", f"/XObject<</Fm {form} 0 R>>")


LAYER_OF_IMAGE = {
    "image": _photo_in_layer,
    "group of layers": _photo_in_group_of_layers,
    "image within a form": _photo_in_layer_within_a_form,
}


def _content_in_layer(doc: pymupdf.Document, layer: str) -> None:
    _page(doc, b"/OC /MC0 BDC " + PHOTO + b"EMC ",
          f"{_photo_name(doc)}/Properties<</MC0 {layer}>>")


def _form_in_layer(doc: pymupdf.Document, layer: str) -> None:
    form = _form(doc, PHOTO, _photo_name(doc), f"/OC {layer}")
    _page(doc, b"/Fm Do ", f"/XObject<</Fm {form} 0 R>>")


def _annotation_in_layer(doc: pymupdf.Document, layer: str) -> None:
    page = _page(doc, b"", "")
    _annotation(doc, page, _form(doc, PHOTO, _photo_name(doc)), f"/OC {layer}")


LAYER_ELSEWHERE = {
    "content": _content_in_layer,
    "form": _form_in_layer,
    "annotation": _annotation_in_layer,
}


# A palette that is red at both ends and blue in the middle. The pixels take
# numbers from the two ends in turn, so all of them are red, and the number
# half-way between two neighbours is blue.
PALETTE = f"<{'c81e1e' * 64}{'1e1ec8' * 128}{'c81e1e' * 64}>"
# An image with more dpi than PHOTO, for "low" to take pixels from it too.
SMALL_PHOTO = b"q 40 0 0 40 10 10 cm /Photo Do Q "
SMALL_PHOTO_DPI = 720


def _numbers() -> bytes:
    """With noise, so that a JPEG is smaller than the image without loss."""
    noise = random.Random(1).choices(range(64), k=SIDE * SIDE)
    return bytes(255 - number if (at + at // SIDE) % 2 else number
                 for at, number in enumerate(noise))


def _jpeg_2000(doc: pymupdf.Document, space: str, samples: bytes) -> int:
    assert features.check("jpg_2000"), "this Pillow cannot write JPEG 2000"
    mode = {1: "L", 3: "RGB"}[len(samples) // SIDE ** 2]
    stored = io.BytesIO()
    Image.frombytes(mode, (SIDE, SIDE), samples).save(stored, "JPEG2000",
                                                      irreversible=False)
    xref = _add(doc, f"<</Type/XObject/Subtype/Image/Width {SIDE}/Height {SIDE}"
                     f"/BitsPerComponent 8/ColorSpace {space}>>",
                stored.getvalue(), raw=True)
    doc.xref_set_key(xref, "Filter", "/JPXDecode")
    return xref


def _jpeg_2000_with_a_palette(doc: pymupdf.Document) -> None:
    image = _jpeg_2000(doc, f"[/Indexed/DeviceRGB 255 {PALETTE}]", _numbers())
    _page(doc, SMALL_PHOTO, f"/XObject<</Photo {image} 0 R>>")


def _jpeg_2000_without_a_palette(doc: pymupdf.Document) -> None:
    image = _jpeg_2000(doc, _icc(doc, WIDE, 3), _samples(3))
    _page(doc, SMALL_PHOTO, f"/XObject<</Photo {image} 0 R>>")


def _flate_with_a_palette(doc: pymupdf.Document) -> None:
    image = _image(doc, f"[/Indexed/DeviceRGB 255 {PALETTE}]", _numbers())
    _page(doc, SMALL_PHOTO, f"/XObject<</Photo {image} 0 R>>")


# The ways to write the same filter and the same kind of colour space.
JPEG_2000_FILTERS: dict[str, Callable[[pymupdf.Document], str]] = {
    "name": lambda _doc: "/JPXDecode",
    "array": lambda _doc: "[/FlateDecode/JPXDecode]",
    "reference": lambda doc: f"{_add(doc, '/JPXDecode')} 0 R",
    "array of references": lambda doc: f"[{_add(doc, '/JPXDecode')} 0 R]",
    "reference to that array": lambda doc: (
        f"{_add(doc, JPEG_2000_FILTERS['array of references'](doc))} 0 R"),
}
PALETTES: dict[str, Callable[[pymupdf.Document], str]] = {
    "gray": lambda _doc: "[/Indexed/DeviceGray 1<1ec8>]",
    "RGB": lambda _doc: "[/Indexed/DeviceRGB 1<c81e1e1e1ec8>]",
    "CMYK": lambda _doc: "[/Indexed/DeviceCMYK 1<00c8c8001e1ec800>]",
    "profile": lambda doc: f"[/Indexed {_icc(doc, WIDE, 3)} 1<c81e1e1e1ec8>]",
    "reference": lambda doc: f"{_add(doc, PALETTES['RGB'](doc))} 0 R",
    "name by reference": lambda doc: (
        f"[{_add(doc, '/Indexed')} 0 R/DeviceRGB 1<c81e1e1e1ec8>]"),
    "short name": lambda _doc: "[/I/DeviceRGB 1<c81e1e1e1ec8>]",
}


def _save(path: Path, *builds: Callable[[pymupdf.Document], None],
          **options) -> Path:
    with pymupdf.open() as doc:
        for build in builds:
            build(doc)
        doc.save(path, **options)
    return path


# ── what is compared ─────────────────────────────────────────────────────


def _pixels(page: pymupdf.Page, clip: pymupdf.Rect | None = None) -> bytes:
    return page.get_pixmap(dpi=144, alpha=False, clip=clip).samples


def _image_data(doc: pymupdf.Document) -> set[bytes]:
    """A set, for two images that are the same are one after the save."""
    return {doc.xref_stream_raw(xref) for xref in range(1, doc.xref_length())
            if _key(doc, xref, "Subtype") == "/Image"}


def _assert_original_images(source: Path, result: Path,
                            password: str = "") -> None:
    """*result* has every image of *source* and is drawn as it is."""
    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert not before.needs_pass or before.authenticate(password)
        assert _image_data(after) == _image_data(before) != set()
        assert ([_pixels(page) for page in after]
                == [_pixels(page) for page in before])


def _colour_difference(source: Path, result: Path) -> int:
    """The largest one between two blocks of the first page.

    Each pixel of SMALL_PHOTO is drawn. At fewer dpi MuPDF takes the mean of
    the numbers of a palette as it draws a JPEG 2000 too, and a result with
    the wrong colours looks like its source.
    """
    pages = []
    for path in (source, result):
        with pymupdf.open(path) as doc:
            drawn = doc[0].get_pixmap(dpi=SMALL_PHOTO_DPI, alpha=False)
            pages.append([Image.frombytes("RGB", (drawn.width, drawn.height),
                                          drawn.samples)])
    return _worst_blocks(*pages)[0]


def _filters_of_images(path: Path) -> set[str]:
    with pymupdf.open(path) as doc:
        return {_key(doc, xref, "Filter") for xref in range(1, doc.xref_length())
                if _key(doc, xref, "Subtype") == "/Image"}


def _font_bytes(path: Path, password: str = "") -> int:
    with pymupdf.open(path) as doc:
        assert not doc.needs_pass or doc.authenticate(password)
        return sum(len(doc.extract_font(xref)[3])
                   for xref in {font[0] for page in doc for font in page.get_fonts()})


def _is_blank(page: pymupdf.Page) -> bool:
    return set(_pixels(page, PHOTO_AREA)) == {255}


def _show(doc: pymupdf.Document, *, layer_on: bool) -> pymupdf.Page:
    """The first page, with the only layer of *doc* on or off."""
    doc.set_layer_ui_config(0, 0 if layer_on else 2)
    return doc[0]


# ── an error on the way ──────────────────────────────────────────────────


def _raise(*_args, **_kwargs) -> None:
    raise RuntimeError(SECRET)


def _fail_in_the_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the images already new, and nothing done yet to what is left."""
    real = pymupdf.Document.rewrite_images
    monkeypatch.setattr(pymupdf.Document, "rewrite_images",
                        lambda doc, **options: real(doc, **options) or _raise())


def _fail_at_a_colour_space(monkeypatch: pytest.MonkeyPatch) -> None:
    """At the second image: the first has its colour space already."""
    real, seen = image_rewrite._jpeg_components, []

    def components(jpeg: bytes) -> int:
        seen.append(jpeg)
        return real(jpeg) if len(seen) == 1 else _raise()

    monkeypatch.setattr(image_rewrite, "_jpeg_components", components)


def _fail_at_the_glyphs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_rewrite, "restore_glyphs", _raise)


def _fail_at_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image_rewrite, "is_damaged", _raise)


FAILURES = {
    "rewrite": _fail_in_the_rewrite,
    "colour space": _fail_at_a_colour_space,
    "glyphs": _fail_at_the_glyphs,
    "check": _fail_at_the_check,
}


@pytest.mark.parametrize("step", FAILURES)
def test_an_error_on_the_way_leaves_every_image_as_it_was(
        tmp_path, compress, monkeypatch, caplog, step):  # noqa: F811
    source = _save(tmp_path / "source.pdf", _two_photos_and_an_emoji)
    FAILURES[step](monkeypatch)

    with caplog.at_level(logging.DEBUG):
        result = compress(source)

    _assert_original_images(source, result)
    assert "image rewrite: RuntimeError" in caplog.text
    assert SECRET not in caplog.text


def test_the_log_names_the_error_of_the_shading_check(
        tmp_path, compress, monkeypatch, caplog):  # noqa: F811
    source = _save(tmp_path / "source.pdf", _two_photos_and_an_emoji)
    monkeypatch.setattr(utils, "has_shading_pattern", _raise)

    with caplog.at_level(logging.DEBUG):
        result = compress(source)

    _assert_original_images(source, result)
    assert "shading patterns: RuntimeError" in caplog.text
    assert SECRET not in caplog.text


# ── a damaged image ──────────────────────────────────────────────────────


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("kind", DAMAGED)
def test_a_photo_left_with_few_pixels_goes_back(tmp_path, compress, kind,  # noqa: F811
                                                level):
    source = _save(tmp_path / "source.pdf", DAMAGED[kind],
                   _two_photos_and_an_emoji)

    result = compress(source, level)

    _assert_original_images(source, result)


def test_a_photo_that_is_missing_brings_all_back(tmp_path, compress,  # noqa: F811
                                                 monkeypatch):
    source = _save(tmp_path / "source.pdf", _two_photos_and_an_emoji)
    real = pymupdf.Document.rewrite_images

    def lose_one(doc: pymupdf.Document, **options) -> None:
        real(doc, **options)
        doc.xref_set_key(doc[0].xref, "Resources/XObject", "<<>>")

    monkeypatch.setattr(pymupdf.Document, "rewrite_images", lose_one)

    result = compress(source)

    _assert_original_images(source, result)


# ── what a rewrite would drop ────────────────────────────────────────────


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("kind", LAYER_OF_IMAGE)
def test_an_image_stays_in_its_layer(tmp_path, compress, kind, on):  # noqa: F811
    source = _save(tmp_path / "layer.pdf", lambda doc: LAYER_OF_IMAGE[kind](
        doc, _layer(doc, on=on)))

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _is_blank(after[0]) is not on
        assert _is_blank(_show(after, layer_on=False))
        assert not _is_blank(_show(after, layer_on=True))
        assert (_pixels(_show(after, layer_on=True))
                == _pixels(_show(before, layer_on=True)))
    _assert_original_images(source, result)


@pytest.mark.parametrize("place", DEFAULT_SPACE_AT)
@pytest.mark.parametrize("name", DEFAULTS)
def test_the_colours_of_the_page_do_not_change(tmp_path, compress, name,  # noqa: F811
                                               place):
    default = DEFAULTS[name]
    source = _save(tmp_path / "default.pdf", lambda doc: DEFAULT_SPACE_AT[place](
        doc, default.fill, f"/{name} {default.space(doc)}"))

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _pixels(after[0], FILL_AREA) == _pixels(before[0], FILL_AREA)
    _assert_original_images(source, result)


@pytest.mark.parametrize("level", LEVELS)
def test_a_jpeg_2000_with_a_palette_keeps_its_colours(tmp_path, compress, level):  # noqa: F811
    source = _save(tmp_path / "palette.pdf", _jpeg_2000_with_a_palette)

    result = compress(source, level)

    assert _colour_difference(source, result) == 0
    _assert_original_images(source, result)


# ── the file that is opened again ────────────────────────────────────────


@pytest.fixture
def temporaries(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The folder that every temporary of Compress goes to."""
    folder = tmp_path / "temporaries"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def _text_and_an_enlarged_photo(doc: pymupdf.Document) -> None:
    """A whole font of which the page uses two letters."""
    _photo_in_an_enlarged_form(doc)
    page = doc.new_page(width=PAGE, height=PAGE)
    page.insert_font(fontname="F0", fontbuffer=pymupdf.Font("cjk").buffer)
    page.insert_text((20, 50), "ab", fontname="F0")


@pytest.mark.parametrize("password", ["", PASSWORD], ids=["open", "password"])
@pytest.mark.parametrize("subset", [True, False], ids=["subset", "whole font"])
def test_the_file_of_pass_b_is_opened_again(
        tmp_path, compress, monkeypatch, temporaries, caplog,  # noqa: F811
        subset, password):
    """The one with the fonts reduced, or the source if there is none."""
    options = ({"encryption": pymupdf.PDF_ENCRYPT_AES_256, "user_pw": password,
                "owner_pw": password} if password else {})
    source = _save(tmp_path / "origem é.pdf", _text_and_an_enlarged_photo,
                   **options)
    result = tmp_path / "saída.pdf"
    if not subset:
        monkeypatch.setattr(_font_subset, "run_subset",
                            lambda *_args, **_kwargs: _font_subset.SUBSET_FAILED)
    stages = []

    with caplog.at_level(logging.DEBUG):
        utils._compress_pdf(
            str(source), str(result), password=password or None,
            progress_fn=lambda *stage: stages.append(stage))

    _assert_original_images(source, result, password)
    with pymupdf.open(result) as doc:
        assert doc[1].get_text() == "ab\n"
    whole, delivered = _font_bytes(source, password), _font_bytes(result)
    assert delivered < whole // 5 if subset else delivered == whole
    assert ((FONTS_SKIPPED, 0, 0) in stages) is not subset
    assert [stage for stage in stages if stage[0] == "passB_images"] == [
        ("passB_images", 0, 1), ("passB_images", 1, 1)]
    # On Windows a document left open would keep its file there.
    assert list(temporaries.iterdir()) == []
    assert "not removed" not in caplog.text


def test_a_cancel_after_the_file_is_opened_again(tmp_path, compress,  # noqa: F811
                                                 temporaries):
    source = _save(tmp_path / "source.pdf", _text_and_an_enlarged_photo)
    result = tmp_path / "result.pdf"

    with pytest.raises(utils.CancelledError):
        utils._compress_pdf(
            str(source), str(result),
            progress_fn=lambda *stage: stage != ("passB_images", 1, 1))

    assert not result.exists()
    assert list(temporaries.iterdir()) == []


# ── the images that still shrink ─────────────────────────────────────────


@pytest.mark.parametrize("level", LEVELS)
def test_photos_that_come_out_well_are_new(tmp_path, compress, level):  # noqa: F811
    source = _save(tmp_path / "photos.pdf", *[
        lambda doc: _page(doc, PHOTO, _photo_name(doc))] * 2)

    result = compress(source, level)

    assert _filters_of_images(result) == {"/DCTDecode"}
    assert result.stat().st_size < source.stat().st_size // 4


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("build", [_jpeg_2000_without_a_palette,
                                   _flate_with_a_palette])
def test_jpeg_2000_or_a_palette_alone_still_shrinks(tmp_path, compress, build,  # noqa: F811
                                                    level):
    source = _save(tmp_path / "source.pdf", build)

    result = compress(source, level)

    with pymupdf.open(result) as doc:
        ((new,),) = placed_images(doc, [0]).values()
    assert new.width < SIDE
    assert _filters_of_images(result) == {"/DCTDecode"}
    assert _colour_difference(source, result) <= MAX_BLOCK_DIFF


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("kind", LAYER_ELSEWHERE)
def test_a_layer_that_is_not_of_an_image_is_kept(tmp_path, compress, kind, on):  # noqa: F811
    source = _save(tmp_path / "layer.pdf", lambda doc: LAYER_ELSEWHERE[kind](
        doc, _layer(doc, on=on)))

    result = compress(source)

    assert _filters_of_images(result) == {"/DCTDecode"}
    with pymupdf.open(result) as after:
        assert _is_blank(after[0]) is not on
        assert _is_blank(_show(after, layer_on=False))
        assert not _is_blank(_show(after, layer_on=True))


# ── shrink_images ────────────────────────────────────────────────────────


def _one_photo(doc: pymupdf.Document) -> None:
    _page(doc, PHOTO, _photo_name(doc))


@pytest.mark.parametrize(("build", "good"), [
    (_one_photo, True),
    (_emoji_page, True),
    (_photo_in_an_enlarged_form, False),
    (lambda doc: _photo_in_layer(doc, _layer(doc, on=True)), False),
], ids=["photo", "emoji", "damaged", "layer"])
def test_shrink_images_says_if_the_document_is_good_to_save(document, build,  # noqa: F811
                                                            good):
    assert shrink_images(document(build), dpi=150, quality=65) is good


def test_nothing_is_rewritten_when_a_layer_would_be_lost(document, monkeypatch):  # noqa: F811
    rewritten = []
    monkeypatch.setattr(pymupdf.Document, "rewrite_images",
                        lambda doc, **_options: rewritten.append(doc))
    doc = document(lambda doc: _photo_in_layer(doc, _layer(doc, on=False)))

    assert shrink_images(doc, dpi=150, quality=65) is False
    assert rewritten == []


# ── image_checks ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(("source", "expected"), [
    ("<</DefaultRGB/DeviceRGB>>", False),
    ("<</XObject<<>>/ColorSpace<</DefaultGray 1 0 R>>>>", False),
    ("<</DefaultCMYK[/ICCBased 1 0 R]>>", False),
    ("<</DefaultRGBA 1/DefaultGray2 1/Default 1>>", True),
    ("<</OC 1 0 R>>", True),  # such as an annotation, which is no stream
])
def test_the_names_that_stop_a_rewrite(document, source, expected):  # noqa: F811
    doc = document(lambda doc: _one_photo(doc) or _add(doc, source))
    assert can_rewrite_images(doc) is expected


@pytest.mark.parametrize(("keys", "expected"), [
    ("/Subtype/Image/OC null", True),
    ("/Subtype/Image/OC<</Type/OCMD>>", False),
    ("/Subtype/Form/OC<</Type/OCMD>>", True),
])
def test_a_layer_counts_only_for_an_image(document, keys, expected):  # noqa: F811
    doc = document(lambda doc: _one_photo(doc) or _add(
        doc, f"<</Type/XObject{keys}>>", b" "))
    assert can_rewrite_images(doc) is expected


def _answer_for_an_image(opened: Callable, filters: Callable,
                         space: Callable) -> bool:
    """*opened* is the fixture ``document``; the others give PDF source."""
    def build(doc: pymupdf.Document) -> None:
        _one_photo(doc)
        image = _add(doc, f"<</Subtype/Image/ColorSpace {space(doc)}>>", b" ")
        doc.xref_set_key(image, "Filter", filters(doc))

    return can_rewrite_images(opened(build))


@pytest.mark.parametrize("filters", JPEG_2000_FILTERS)
def test_a_jpeg_2000_is_told_by_its_filter(document, filters):  # noqa: F811
    stored = JPEG_2000_FILTERS[filters]
    assert not _answer_for_an_image(document, stored, PALETTES["RGB"])
    assert _answer_for_an_image(document, stored, lambda _doc: "/DeviceRGB")
    # As in a file with a palette of its own, which MuPDF gets right.
    assert _answer_for_an_image(document, stored, lambda _doc: "null")


@pytest.mark.parametrize("space", PALETTES)
def test_a_palette_is_told_by_its_colour_space(document, space):  # noqa: F811
    palette = PALETTES[space]
    assert not _answer_for_an_image(document, JPEG_2000_FILTERS["name"], palette)
    assert _answer_for_an_image(document, lambda _doc: "/FlateDecode", palette)
    assert _answer_for_an_image(document, lambda _doc: "/DCTDecode", palette)


def test_a_profile_is_no_palette(document):  # noqa: F811
    """/ICCBased starts with the short name of a palette."""
    assert _answer_for_an_image(document, JPEG_2000_FILTERS["name"],
                                lambda doc: _icc(doc, WIDE, 3))


def test_an_object_that_cannot_be_read_does_not_stop_the_check(document):  # noqa: F811
    whole = document(lambda doc: _one_photo(doc) or _add(doc, "<</Type/Broken>>"))
    broken = whole.tobytes().replace(b"<</Type/Broken>>", b"<</Type/Broken) ")

    with pymupdf.open("pdf", broken) as doc:
        with pytest.raises(RuntimeError):
            for xref in range(1, doc.xref_length()):
                doc.xref_object(xref)
        assert can_rewrite_images(doc)


def _lists(before: PlacedImage, *after: PlacedImage) -> tuple[dict, dict]:
    return {3: [before]}, ({3: list(after)} if after else {})


# At 72 points a side, the dpi are the pixels.
WHOLE = PlacedImage(400, 400, 72, 72, bits=8)


@pytest.mark.parametrize(("before", "after", "expected"), [
    (WHOLE, [WHOLE], False),
    (WHOLE, [WHOLE._replace(width=75, height=75)], False),
    (WHOLE, [WHOLE._replace(width=74)], True),
    (WHOLE, [WHOLE._replace(height=74)], True),
    (WHOLE._replace(width=20), [WHOLE._replace(width=20)], False),
    (WHOLE._replace(across=0), [WHOLE._replace(width=1, across=0)], False),
    (WHOLE, [], True),
    (WHOLE, [WHOLE, WHOLE], True),
], ids=["same", "half the dpi", "narrower", "lower", "never had them",
        "no length", "missing", "one more"])
def test_when_an_image_counts_as_damaged(before, after, expected):
    assert is_damaged(*_lists(before, *after), dpi=150,
                      bitonal_dpi=150) is expected


@pytest.mark.parametrize(("dpi", "bits_before", "bits", "least"), [
    (72, 1, 1, 200), (150, 1, 1, 200),
    (72, 8, 1, 200), (150, 8, 1, 200),  # black and white pixels alone
    (72, 1, 8, 72), (150, 1, 8, 75),  # a palette, or shrunk twice
    (72, 8, 8, 36), (150, 8, 8, 75),
])
def test_an_image_of_1_bit_is_held_to_more_dpi(dpi, bits_before, bits, least):
    before = WHOLE._replace(bits=bits_before)
    after = WHOLE._replace(bits=bits, width=least)
    limits = {"dpi": dpi, "bitonal_dpi": 200}

    assert not is_damaged(*_lists(before, after), **limits)
    assert is_damaged(*_lists(before, after._replace(width=least - 1)), **limits)


def test_the_images_are_listed_as_the_page_draws_them(document):  # noqa: F811
    """At their size on the page, turned or not, and the /Rotate that a page
    inherits is still inherited."""
    def build(doc: pymupdf.Document) -> None:
        _page(doc, b"q 0 20 -60 0 80 10 cm /Photo Do Q ", _photo_name(doc))
        _page(doc, b"", "")
        _photo_in_an_enlarged_form(doc)

    doc, _pages = inherit_rotate(document(build), "90")

    placed = placed_images(doc, range(3))

    assert {index: [tuple(map(round, image)) for image in images]
            for index, images in placed.items()} == {
        0: [(SIDE, SIDE, 20, 60, 8)], 2: [(SIDE, SIDE, 80, 80, 8)]}
    assert not own_rotate(doc)
    assert doc[0].rotation == 90
