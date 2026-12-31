"""``app.pdf_ops.pdf_source``: the names and the arrays of a PDF, as they are
in the file.

First what the module gives, and then what a mistake in it would do to a file
of Compress, with Ghostscript and pikepdf disabled.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from test_compress_original_images import _page, _photo, _save
from test_pdf_ops_image_rewrite import LEVELS, SIDE, _key, compress  # noqa: F401
from test_pdf_ops_repeated_images import (
    DPI,
    _assert_drawn_as_before,
    _at,
    _images,
    _least_dpi,
)

from app.pdf_ops.pdf_source import called_names, items

# The same name as a page writes it and as its /Resources do.
WRITTEN, NAMED = "Fotografia_é".encode(), "Fotografia_#c3#a9"


@pytest.mark.parametrize("name", ["é".encode(), "é".encode("latin-1"), b"\xff\xfe"],
                         ids=["UTF-8", "Latin-1", "neither"])
def test_each_byte_of_a_name_is_a_character(name: bytes):
    """A name can have any byte, and MuPDF gives each one as #xx."""
    assert list(called_names(b"/" + name + b" Do")) == [
        ("XObject", "".join(map(chr, name)))]


@pytest.mark.parametrize(("source", "expected"), [
    ("[1 0 R 23 0 R]", ["1 0 R", "23 0 R"]),
    ("[<</A 1 0 R/B<</C[2]>>>>3 0 R<<>>]",
     ["<</A 1 0 R/B<</C[2]>>>>", "3 0 R", "<<>>"]),
    ("[[1 0 R 2]4 0 R[[]/A]]", ["[1 0 R 2]", "4 0 R", "[[]/A]"]),
    ("[/A(b ] 1 0 R)<c0>-.5 7 8 0 R null true]",
     ["/A", "(b ] 1 0 R)", "<c0>", "-.5", "7", "8 0 R", "null", "true"]),
    ("[]", []),
    ("<</A[1 0 R]>>", []),
    ("1 0 R", []),
    ("null", []),
    ("", []),
], ids=["references", "dictionaries", "arrays", "one of each kind", "empty",
        "a dictionary", "a reference", "null", "nothing"])
def test_the_items_of_an_array(source: str, expected: list[str]):
    """What is not an array has none, not even a reference to one."""
    assert items(source) == expected


@pytest.mark.parametrize("level", LEVELS)
def test_a_photo_with_an_accent_in_its_name_is_sharp_on_two_pages(
        tmp_path: Path, compress, level: str):  # noqa: F811
    """If the two spellings were not taken for one, it would be shrunk again
    on the second page, to just over half of the dpi asked for."""
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc)
        size = SIDE * 72 / (2.2 * DPI[level])
        for _ in range(2):
            _page(doc, _at(size, name=WRITTEN), f"/XObject<</{NAMED} {photo} 0 R>>")

    source = _save(tmp_path / "accent.pdf", build)

    result = compress(source, level)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _least_dpi(after) >= DPI[level]
        (image,) = _images(after)
        assert _key(after, image, "Width") == str(SIDE // 2)
        _assert_drawn_as_before(before, after)
