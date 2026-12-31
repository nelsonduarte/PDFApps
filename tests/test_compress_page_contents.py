"""Compress shrinks the images of a document that has a page with nothing to
draw, because its /Contents is not a stream.

``app.pdf_ops.repeated_images`` reads the content of the pages, to count how
many times each image is drawn. The first tests go through ``_compress_pdf``,
with Ghostscript and pikepdf disabled, so the output is that of PyMuPDF. The
last one calls ``shrink_images`` itself.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest
from test_compress_original_images import (
    PHOTO,
    _filters_of_images,
    _image_data,
    _is_blank,
    _page,
    _photo,
    _photo_name,
    _save,
)
from test_pdf_ops_image_rewrite import _add, compress, document  # noqa: F401
from test_pdf_ops_repeated_images import (
    DPI,
    RECOMMENDED,
    _assert_drawn_as_before,
    _at,
    _least_dpi,
    _photo_as,
)

from app.pdf_ops.image_checks import placed_images
from app.pdf_ops.image_rewrite import shrink_images

# Each is a blank page for MuPDF, as one with no /Contents is.
NOT_A_STREAM: dict[str, Callable[[pymupdf.Document], str]] = {
    "no such object": lambda _doc: "9999 0 R",
    "a dictionary": lambda doc: f"{_add(doc, '<</Length 0>>')} 0 R",
    "a dictionary with no number": lambda _doc: "<</Length 0>>",
}


@pytest.mark.parametrize("kind", NOT_A_STREAM)
def test_the_photo_of_another_page_shrinks(tmp_path: Path, compress,  # noqa: F811
                                           kind: str):
    def build(doc: pymupdf.Document) -> None:
        blank = _page(doc, PHOTO, _photo_name(doc))
        doc.xref_set_key(blank.xref, "Contents", NOT_A_STREAM[kind](doc))
        _page(doc, PHOTO, _photo_name(doc))

    result = compress(_save(tmp_path / "source.pdf", build))

    with pymupdf.open(result) as doc:
        assert _is_blank(doc[0])
        assert not _is_blank(doc[1])
    assert _filters_of_images(result) == {"/DCTDecode"}


def _on_two_pages(doc: pymupdf.Document, resources: str) -> None:
    for size in (30, 80):
        _page(doc, _at(size), resources)


def _in_parts_used_twice(doc: pymupdf.Document, resources: str) -> None:
    """The /Contents is an array. Its first part ends with the name of the
    photo, and makes all that comes after it twice as large."""
    parts = "".join(f"{_add(doc, '<<>>', part)} 0 R " for part in (
        b"2 0 0 2 0 0 cm q 20 0 0 20 5 5 cm /Photo", b"Do Q"))
    page = _page(doc, b"", resources)
    doc.xref_set_key(page.xref, "Contents", f"[{parts * 2}]")


# A photo in two places, one larger than the other.
TWO_PLACES = {
    "two pages": _on_two_pages,
    "parts used twice": _in_parts_used_twice,
}


@pytest.mark.parametrize("kind", TWO_PLACES)
def test_a_photo_in_two_places_shrinks_and_is_sharp(tmp_path: Path,
                                                    compress,  # noqa: F811
                                                    kind: str):
    def build(doc: pymupdf.Document) -> None:
        resources = _photo_as(_photo(doc))
        blank = _page(doc, _at(80), resources)
        doc.xref_set_key(blank.xref, "Contents", "9999 0 R")
        TWO_PLACES[kind](doc, resources)

    source = _save(tmp_path / "source.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        for doc in (before, after):
            placed = placed_images(doc, range(len(doc)))
            assert 0 not in placed  # the page with nothing to draw
            assert sum(map(len, placed.values())) == 2
        assert _filters_of_images(result) == {"/DCTDecode"}
        assert not _image_data(before) & _image_data(after)
        assert _least_dpi(after) >= DPI["recommended"]
        _assert_drawn_as_before(before, after)


def test_a_page_that_cannot_be_read_is_not_a_blank_one(document,  # noqa: F811
                                                       caplog):
    """It draws a photo, but has more content than PyMuPDF gives out. That
    is the same type of error as for a page whose /Contents is not a stream,
    and here the images have to stay as they were."""
    def build(doc: pymupdf.Document) -> None:
        page = _page(doc, b"", _photo_name(doc))
        large = _add(doc, "<<>>", PHOTO + b" " * (128 << 20))
        doc.xref_set_key(page.xref, "Contents", f"{large} 0 R")

    assert not shrink_images(document(build), **RECOMMENDED)
    assert "image rewrite: FzErrorFormat" in caplog.text
