"""Compress keeps a repeated image sharp in an appearance that is not in sight:
that of a button that is pressed, or of a box that is ticked.

``app.pdf_ops.repeated_images`` cannot measure that place, so it keeps such an
image as it was, and one in an appearance that MuPDF does not draw too. The
number of places does not tell it which one that is: a form that three pages
have is one call and three places, and another image with as many pixels is
one more place, and then the call that nobody has measured goes unseen. Here
nearly every document has the image in such a form.

The tests go through ``_compress_pdf``, with Ghostscript and pikepdf disabled,
so the output is that of PyMuPDF.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

import pymupdf
import pytest
from test_compress_original_images import _form, _image_data, _page, _photo, _save
from test_pdf_ops_image_rewrite import (  # noqa: F401
    LEVELS,
    SIDE,
    _add,
    _key,
    compress,
)
from test_pdf_ops_repeated_images import (
    DPI,
    _a_larger_photo,
    _at,
    _least_dpi,
    _masked_state,
    _photo_as,
    _picture,
    _tile,
)

from app.pdf_ops.image_checks import placed_images

SMALL, LARGE = 20, 90


# ── documents ────────────────────────────────────────────────────────────


def _button(appearances: str, more: str = "/F 4") -> str:
    """A field with *appearances* as its /AP."""
    return ("<</Type/Annot/Subtype/Widget/FT/Btn/T(b)/Rect[0 0 100 100]"
            f"/AP<<{appearances}>>{more}>>")


def _add_to_page(doc: pymupdf.Document, annotation: str, *,
                 within: bool = False) -> None:
    """To the first page, as an object of its own or written *within* it."""
    item = annotation if within else f"{_add(doc, annotation)} 0 R"
    doc.xref_set_key(doc[0].xref, "Annots", f"[{item}]")


def _pressed(at_rest: int, large: int) -> str:
    return _button(f"/N {at_rest} 0 R/D {large} 0 R")


def _ticked(at_rest: int, large: int) -> str:
    return _button(f"/N<</Off {at_rest} 0 R/Yes {large} 0 R>>", "/F 4/AS/Off")


APPEARANCES: dict[str, Callable[[int, int], str]] = {
    "pressed": _pressed, "ticked": _ticked}


def _show(doc: pymupdf.Document, kind: str) -> None:
    """What a reader does as the button is pressed or the box is ticked."""
    ((button, *_),) = doc[0].annot_xrefs()
    if kind == "pressed":
        doc.xref_set_key(button, "AP/N", _key(doc, button, "AP/D"))
    else:
        doc.xref_set_key(button, "AS", "/Yes")


def _blank(doc: pymupdf.Document) -> int:
    """An appearance that draws no image."""
    return _form(doc, b"0 0 50 50 re f", "")


def _with_photo(doc: pymupdf.Document, photo: int) -> int:
    """An appearance that draws *photo*, larger than the pages do."""
    return _form(doc, _at(LARGE), _photo_as(photo))


def _in_a_header(doc: pymupdf.Document, photo: int) -> None:
    """In a form that three pages have."""
    header = _form(doc, _at(SMALL), _photo_as(photo))
    for _ in range(3):
        _page(doc, b"/Fm Do ", f"/XObject<</Fm {header} 0 R>>")


def _next_to_one_with_as_many_pixels(doc: pymupdf.Document, photo: int) -> None:
    _page(doc, _at(SMALL), _photo_as(photo))
    _page(doc, _at(SMALL), _photo_as(_photo(doc, "/Interpolate true")))


IN_SIGHT: dict[str, Callable[[pymupdf.Document, int], None]] = {
    "in a header": _in_a_header,
    "next to one with as many pixels": _next_to_one_with_as_many_pixels}


# ── sharp when it comes into sight ───────────────────────────────────────


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("appearance", APPEARANCES)
@pytest.mark.parametrize("in_sight", IN_SIGHT)
def test_a_logo_is_sharp_in_an_appearance_that_is_not_in_sight(
        tmp_path: Path, compress, in_sight: str, appearance: str,  # noqa: F811
        level: str):
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc)
        IN_SIGHT[in_sight](doc, photo)
        _add_to_page(doc, APPEARANCES[appearance](_blank(doc),
                                                  _with_photo(doc, photo)))

    source = _save(tmp_path / "source.pdf", build, _a_larger_photo)

    result = compress(source, level)

    with pymupdf.open(result) as after:
        assert _least_dpi(after) >= DPI[level]
        _show(after, appearance)
        assert _least_dpi(after) >= DPI[level]


# ── every way to it ──────────────────────────────────────────────────────


def _pressed_with(doc: pymupdf.Document, contents: bytes, resources: str) -> str:
    return _pressed(_blank(doc), _form(doc, contents, resources))


def _through_two_forms(doc: pymupdf.Document, photo: int) -> str:
    inner = _form(doc, b"/Fm Do ", f"/XObject<</Fm {_with_photo(doc, photo)} 0 R>>")
    return _pressed_with(doc, b"/Fm Do ", f"/XObject<</Fm {inner} 0 R>>")


def _through_a_form_that_draws_itself(doc: pymupdf.Document, photo: int) -> str:
    """Which draws nothing the second time, and is not followed for ever."""
    form = _form(doc, b"/Fm Do " + _at(LARGE), _photo_as(photo))
    doc.xref_set_key(form, "Resources/XObject/Fm", f"{form} 0 R")
    return _pressed(_blank(doc), form)


def _without_resources(doc: pymupdf.Document) -> int:
    return _add(doc, "<</Type/XObject/Subtype/Form/BBox[0 0 100 100]>>", _at(LARGE))


def _through_a_form_without_resources(doc: pymupdf.Document, photo: int) -> str:
    """The form takes the photo from the appearance."""
    form = _without_resources(doc)
    return _pressed_with(doc, b"/Fm Do ", _photo_as(photo, f"/Fm {form} 0 R"))


def _from_the_resources_of_the_page(doc: pymupdf.Document, photo: int) -> str:
    doc.xref_set_key(doc[0].xref, "Resources/XObject/Photo", f"{photo} 0 R")
    return _pressed(_blank(doc), _without_resources(doc))


def _through_a_pattern(doc: pymupdf.Document, photo: int) -> str:
    return _pressed_with(doc, b"/Pattern cs /P scn 0 0 90 90 re f ",
                         f"/Pattern<</P {_tile(doc, photo)} 0 R>>")


def _through_a_soft_mask(doc: pymupdf.Document, photo: int) -> str:
    return _pressed_with(doc, b"/G gs 0 0 90 90 re f ",
                         f"/ExtGState<</G {_masked_state(doc, photo)} 0 R>>")


def _by_a_name_with_an_escape(doc: pymupdf.Document, photo: int) -> str:
    """The appearance writes it in one way and its /Resources in another."""
    return _pressed_with(doc, _at(LARGE, name=b"A#20#62"),
                         f"/XObject<</A#20b {photo} 0 R>>")


def _under_the_pointer(doc: pymupdf.Document, photo: int) -> str:
    return _button(f"/N {_blank(doc)} 0 R/R {_with_photo(doc, photo)} 0 R")


def _with_no_state_named(doc: pymupdf.Document, photo: int) -> str:
    """No /AS tells which of the two is in sight, and MuPDF draws neither."""
    return _button(f"/N<</Off {_blank(doc)} 0 R/Yes {_with_photo(doc, photo)} 0 R>>")


def _pressed_at_once(doc: pymupdf.Document, photo: int) -> str:
    return _pressed(_blank(doc), _with_photo(doc, photo))


def _at_rest(doc: pymupdf.Document, photo: int, keys: str) -> str:
    """An annotation with *keys*, and no other appearance."""
    return (f"<</Type/Annot/Rect[0 0 100 100]/AP<</N {_with_photo(doc, photo)} 0 R>>"
            f"{keys}>>")


def _where_new_appearances_are_asked_for(doc: pymupdf.Document, photo: int) -> str:
    """MuPDF then draws one of its own for each field."""
    doc.xref_set_key(doc.pdf_catalog(), "AcroForm",
                     "<</Fields[]/NeedAppearances true>>")
    return _at_rest(doc, photo, "/Subtype/Widget/F 4/FT/Btn/T(b)")


# The last ones are at rest, and other readers may draw them. MuPDF does not.
WAYS: dict[str, Callable[[pymupdf.Document, int], str]] = {
    "two forms": _through_two_forms,
    "form that draws itself": _through_a_form_that_draws_itself,
    "form without resources": _through_a_form_without_resources,
    "resources of the page": _from_the_resources_of_the_page,
    "pattern": _through_a_pattern,
    "soft mask": _through_a_soft_mask,
    "name with an escape": _by_a_name_with_an_escape,
    "under the pointer": _under_the_pointer,
    "no state named": _with_no_state_named,
    "pressed, within the page": _pressed_at_once,
    "hidden, within the page": partial(_at_rest, keys="/Subtype/Stamp/F 2"),
    "link": partial(_at_rest, keys="/Subtype/Link/F 4"),
    "popup": partial(_at_rest, keys="/Subtype/Popup/F 4"),
    "field with no type": partial(_at_rest, keys="/Subtype/Widget/F 4/T(b)"),
    "field with no name": partial(_at_rest, keys="/Subtype/Widget/F 4/FT/Btn"),
    "signature with no value": partial(
        _at_rest, keys="/Subtype/Widget/F 4/FT/Sig/T(b)"),
    "new appearances asked for": _where_new_appearances_are_asked_for,
}


@pytest.mark.parametrize("way", WAYS)
def test_only_the_image_out_of_sight_stays_as_it_was(tmp_path: Path,
                                                     compress,  # noqa: F811
                                                     way: str):
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc)
        _in_a_header(doc, photo)
        _add_to_page(doc, WAYS[way](doc, photo),
                     within=way.endswith("within the page"))
        other = _picture(doc, 480, 480, seed=1)
        for _ in range(2):
            _page(doc, _at(80, name=b"Other"), f"/XObject<</Other {other} 0 R>>")

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert len(_image_data(before) & _image_data(after)) == 1
        widths = [{image.width for image in images}
                  for images in placed_images(after, range(5)).values()]
        assert widths[:3] == [{SIDE}] * 3
        assert widths[3] == widths[4] != {480}
        assert _least_dpi(after) >= DPI["recommended"]


# ── no more than those ───────────────────────────────────────────────────


def _in_the_resources_alone(doc: pymupdf.Document, photo: int) -> str:
    """As where all the appearances of a form share their /Resources."""
    return _pressed_with(doc, b"0 0 50 50 re f ", _photo_as(photo))


def _pressed_and_at_rest(doc: pymupdf.Document, photo: int) -> str:
    form = _with_photo(doc, photo)
    return _pressed(form, form)


def _in_the_state_in_sight(doc: pymupdf.Document, photo: int) -> str:
    """Its name has a letter that is written with escapes."""
    return _button(f"/N<</Off {_blank(doc)} 0 R/N#C3#A3o {_with_photo(doc, photo)}"
                   " 0 R>>", "/F 4/AS/N#C3#A3o")


def _in_a_field_of_a_field(doc: pymupdf.Document, photo: int) -> str:
    """As a button on many pages is: its type and its name are in the parent."""
    parent = _add(doc, "<</FT/Btn/T(b)>>")
    return _at_rest(doc, photo, f"/Subtype/Widget/F 4/Parent {parent} 0 R")


def _next_to_a_field_with_no_parent(doc: pymupdf.Document, _photo: int) -> str:
    return (f"<</Subtype/Widget/Parent {NO_OBJECT}/Rect[0 0 100 100]"
            f"/AP<</N {_blank(doc)} 0 R>>>>")


def _next_to_no_annotation(_doc: pymupdf.Document, _photo: int) -> str:
    return NO_OBJECT


NO_OBJECT = "9999 0 R"
MEASURED: dict[str, Callable[[pymupdf.Document, int], str]] = {
    "in the resources alone": _in_the_resources_alone,
    "pressed and at rest": _pressed_and_at_rest,
    "in the state in sight": _in_the_state_in_sight,
    "in a field of a field": _in_a_field_of_a_field,
    "next to a field with no parent": _next_to_a_field_with_no_parent,
    "next to no annotation": _next_to_no_annotation,
}


@pytest.mark.parametrize("kind", MEASURED)
def test_a_logo_that_a_page_shows_wherever_it_is_drawn_shrinks(
        tmp_path: Path, compress, kind: str):  # noqa: F811
    """A form with buttons and boxes is made as small as before."""
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc)
        _in_a_header(doc, photo)
        annotation = MEASURED[kind](doc, photo)
        _add_to_page(doc, annotation, within=annotation == NO_OBJECT)

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert not _image_data(before) & _image_data(after)
        assert _least_dpi(after) >= DPI["recommended"]


def test_a_logo_in_a_hidden_annotation_of_an_unknown_type_is_sharp(
        tmp_path: Path, compress):  # noqa: F811
    """MuPDF draws it once it is shown, and PyMuPDF does not list it."""
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc)
        _in_a_header(doc, photo)
        _add_to_page(doc, _at_rest(doc, photo, "/Subtype/Odd/F 2"))

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert not _image_data(before) & _image_data(after)
        annotation = int(_key(after, after.page_xref(0), "Annots")[1:].split()[0])
        assert _key(after, annotation, "F") == "2"
        after.xref_set_key(annotation, "F", "4")
        assert [round(image.across) for image in placed_images(after, [0])[0]
                ] == [SMALL, LARGE]
        assert _least_dpi(after) >= DPI["recommended"]


def test_a_logo_in_a_form_that_no_page_draws_stays_as_it_was(
        tmp_path: Path, compress):  # noqa: F811
    """No annotation has the form, and the number of places does tell it:
    one, for two calls."""
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc)
        _page(doc, _at(SMALL),
              _photo_as(photo, f"/Fm {_with_photo(doc, photo)} 0 R"))

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _image_data(before) == _image_data(after) != set()
