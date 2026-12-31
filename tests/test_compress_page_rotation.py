"""Compress keeps the rotation that a page inherits from its /Pages node.

``app.pdf_ops.image_checks`` lists the images of a page before and after they
are rewritten. PyMuPDF turns the page to 0 degrees and back to list them,
which writes on the page the /Rotate that it only inherited. What undoes that
has to leave no key at all: a ``null`` is none for MuPDF, but pypdf and PDFium
take it for 0 degrees and show the page unturned.

The test goes through ``_compress_pdf``, with Ghostscript and pikepdf
disabled, so the output is that of PyMuPDF.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pymupdf
from _redaction_fixtures import first_page_as_read, inherit_rotate
from test_compress_original_images import (
    PHOTO,
    _filters_of_images,
    _page,
    _photo_name,
)
from test_pdf_ops_image_rewrite import PAGE, compress, document  # noqa: F401


def _photo_on_a_tall_page(doc: pymupdf.Document) -> None:
    """Twice as high as wide, so that its size tells if it is turned."""
    page = _page(doc, PHOTO, _photo_name(doc))
    doc.xref_set_key(page.xref, "MediaBox", f"[0 0 {PAGE} {2 * PAGE}]")


def test_an_inherited_rotation_is_the_same_in_the_file(
        tmp_path: Path, compress: Callable, document: Callable):  # noqa: F811
    """One level and one angle are enough: the key has the same fate in all."""
    doc, _pages = inherit_rotate(document(_photo_on_a_tall_page), "90")
    source = tmp_path / "source.pdf"
    doc.save(source)
    before = first_page_as_read(source.read_bytes())
    assert before == (False, 90, (2 * PAGE, PAGE))

    result = compress(source)

    # The photo is new. With the old one, this could be the source opened
    # again, whose page was never turned, and would prove nothing.
    assert _filters_of_images(result) == {"/DCTDecode"}
    assert first_page_as_read(result.read_bytes()) == before
