"""When Compress goes back to the images that the document had, and to which
file.

``test_compress_original_images`` has the steps that can fail and the documents
that a rewrite would spoil. Here is what else decides it: the kind of error
that comes up, an image whose /Subtype is written in another way, and a file
of reduced fonts that was left half written.

The tests go through ``_compress_pdf``, with Ghostscript and pikepdf disabled,
so the output is that of PyMuPDF.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pymupdf
import pytest
from PIL import UnidentifiedImageError
from test_compress_original_images import (
    PHOTO,
    SECRET,
    _assert_original_images,
    _is_blank,
    _layer,
    _page,
    _photo,
    _photo_in_an_enlarged_form,
    _pixels,
    _save,
    _show,
    _two_photos_and_an_emoji,
)
from test_pdf_ops_image_rewrite import PAGE, _add, compress  # noqa: F401

from app import _font_subset

# What can come up in a rewrite, by where it comes from. The errors of MuPDF,
# such as for an image of 3 bits, are not a RuntimeError as those of PyMuPDF.
ERRORS = {
    "MuPDF": pymupdf.mupdf.FzErrorFormat(SECRET),
    "PyMuPDF": RuntimeError(SECRET),
    "a wrong xref": ValueError(SECRET),
    "Pillow": UnidentifiedImageError(SECRET),
}


@pytest.mark.parametrize("origin", ERRORS)
def test_an_error_of_any_kind_leaves_every_image_as_it_was(
        tmp_path: Path, compress, monkeypatch, caplog, origin: str):  # noqa: F811
    source = _save(tmp_path / "source.pdf", _two_photos_and_an_emoji)
    error = ERRORS[origin]

    def fail(_doc: pymupdf.Document, **_options) -> None:
        raise error

    monkeypatch.setattr(pymupdf.Document, "rewrite_images", fail)

    with caplog.at_level(logging.DEBUG):
        result = compress(source)

    _assert_original_images(source, result)
    assert f"image rewrite: {type(error).__name__}" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_an_image_whose_kind_is_a_reference_stays_in_its_layer(
        tmp_path: Path, compress, on: bool):  # noqa: F811
    """Its /Subtype is an object of its own, and MuPDF rewrites it as any
    other image."""
    def build(doc: pymupdf.Document) -> None:
        photo = _photo(doc, f"/OC {_layer(doc, on=on)}")
        doc.xref_set_key(photo, "Subtype", f"{_add(doc, '/Image')} 0 R")
        _page(doc, PHOTO, f"/XObject<</Photo {photo} 0 R>>")

    source = _save(tmp_path / "layer.pdf", build)

    result = compress(source)

    with pymupdf.open(source) as before, pymupdf.open(result) as after:
        assert _is_blank(after[0]) is not on
        assert _is_blank(_show(after, layer_on=False))
        assert (_pixels(_show(after, layer_on=True))
                == _pixels(_show(before, layer_on=True)))


def test_what_a_failed_child_wrote_is_not_delivered(
        tmp_path: Path, compress, monkeypatch):  # noqa: F811
    """The child that reduces the fonts can fail with its file already there,
    here with a page that has lost its photo. The images are then those of the
    source, and not of that file."""
    def fail_halfway(_src: str, dst: str, *_args, **_kwargs) -> str:
        with pymupdf.open() as doc:
            doc.new_page(width=PAGE, height=PAGE)
            doc.save(dst)
        assert Path(dst).exists()
        return _font_subset.SUBSET_FAILED

    monkeypatch.setattr(_font_subset, "run_subset", fail_halfway)
    source = _save(tmp_path / "source.pdf", _photo_in_an_enlarged_form)

    result = compress(source)

    _assert_original_images(source, result)
