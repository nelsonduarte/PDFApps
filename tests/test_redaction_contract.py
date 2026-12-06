"""What app.redaction promises its callers (PR-SEC1, R2).

* Anything that goes wrong while redacting or checking is a refusal
  (``RedactionVerificationError``) with the original as ``__cause__`` and
  none of its text in the message: one type for the caller to handle, and
  no removed text in a message or the log (D10).
* A Form XObject the redacted page stops drawing, held in the file only by
  the structure tree (``/Stm``), is emptied, so the saved file no longer
  holds the removed text (review I-3). A Form another page draws stays.
"""

import pymupdf
import pytest
from _redaction_fixtures import PLAIN, form_doc, stream_doc

from app import redaction
from app.page_geometry import PdfSafetyError
from app.redaction import (
    RedactionRecord,
    RedactionVerificationError,
    redact_areas,
    take_final_snapshots,
    verify_saved,
)


def _target(page, word="SECRET"):
    hits = page.search_for(word)
    assert hits, word
    return tuple(hits[0])


def _streams_with(data, needle):
    with pymupdf.open("pdf", data) as doc:
        return [x for x in range(1, doc.xref_length())
                if doc.xref_is_stream(x) and needle in (doc.xref_stream(x) or b"")]


# ── one type of refusal, with the cause kept and its text left out ───────

def test_a_library_error_while_redacting_is_a_refusal(monkeypatch):
    page = stream_doc(PLAIN)[0]

    def boom(*args, **kwargs):
        raise RuntimeError("SECRET came up in a library message")

    monkeypatch.setattr(redaction, "snapshot_render", boom)
    with pytest.raises(RedactionVerificationError) as info:
        redact_areas(page, [_target(page)])
    assert info.value.checks == ("error",) and info.value.page_index == 0
    assert isinstance(info.value.__cause__, RuntimeError)
    assert "SECRET" not in str(info.value)
    assert "RuntimeError" in str(info.value)


def test_a_safety_error_is_not_wrapped_again():
    page = stream_doc(PLAIN)[0]
    page.parent.xref_set_key(page.xref, "Rotate", "45")
    with pytest.raises(PdfSafetyError) as info:
        redact_areas(page, [(72, 80, 120, 96)])
    assert type(info.value).__name__ == "UnsupportedPageGeometry"
    assert info.value.__cause__ is None


def test_a_final_snapshot_that_fails_is_a_refusal():
    doc = stream_doc(PLAIN)
    record = RedactionRecord(5, ((0, 0, 10, 10),), ())
    with pytest.raises(RedactionVerificationError) as info:
        take_final_snapshots(doc, [record])
    assert info.value.checks == ("final",) and info.value.page_index == 5
    assert info.value.__cause__ is not None


@pytest.mark.parametrize("content", [None, b"not a PDF at all", b""],
                         ids=["missing", "garbage", "empty"])
def test_a_written_file_that_does_not_read_back_is_a_refusal(tmp_path, content):
    doc = stream_doc(PLAIN)
    page = doc[0]
    record = redact_areas(page, [_target(page)])
    take_final_snapshots(doc, [record])
    path = tmp_path / "saída ç.pdf"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(RedactionVerificationError) as info:
        verify_saved(path, [record])
    assert info.value.checks == ("saved",) and info.value.page_index == 0
    assert info.value.__cause__ is not None
    assert "SECRET" not in str(info.value)


def test_a_record_without_its_final_snapshot_is_refused(tmp_path):
    doc = stream_doc(PLAIN)
    page = doc[0]
    record = redact_areas(page, [_target(page)])
    path = tmp_path / "out.pdf"
    doc.save(path, garbage=4)
    with pytest.raises(RedactionVerificationError) as info:
        verify_saved(path, [record])
    assert info.value.checks == ("final",)


def test_the_refusals_are_not_value_errors():
    """show_error routes by type, and compress's ``except ValueError``
    would report a refusal as a harmless outcome."""
    for cls in (PdfSafetyError, RedactionVerificationError,
                redaction.RedactionOverAnnotations):
        assert not issubclass(cls, ValueError)


# ── I-3: the Form the structure tree keeps ───────────────────────────────

def _hold_in_structure_tree(doc, form_xref, page):
    mcr = doc.get_new_xref()
    doc.update_object(mcr, f"<</Type/MCR/Pg {page.xref} 0 R/MCID 0"
                           f"/Stm {form_xref} 0 R>>")
    elem = doc.get_new_xref()
    root = doc.get_new_xref()
    doc.update_object(elem, f"<</Type/StructElem/S/P/P {root} 0 R/K {mcr} 0 R>>")
    doc.update_object(root, f"<</Type/StructTreeRoot/K {elem} 0 R>>")
    doc.xref_set_key(doc.pdf_catalog(), "StructTreeRoot", f"{root} 0 R")


def _page_form(doc, page):
    kind, value = doc.xref_get_key(page.xref, "Resources/XObject")
    assert kind == "dict", (kind, value)
    return int(value.split()[1])


def test_a_form_only_the_structure_tree_holds_is_emptied():
    doc = form_doc(PLAIN)
    page = doc[0]
    _hold_in_structure_tree(doc, _page_form(doc, page), page)
    assert _streams_with(doc.tobytes(garbage=4), b"SECRET")

    redact_areas(page, [_target(page)], fill=(0, 0, 0))

    data = doc.tobytes(garbage=4)
    assert _streams_with(data, b"SECRET") == []
    with pymupdf.open("pdf", data) as out:
        assert out[0].get_text().split() == ["Other"]


def test_a_form_another_page_draws_keeps_its_content():
    source = stream_doc(PLAIN)
    doc = pymupdf.open()
    for _ in range(2):
        page = doc.new_page(width=612, height=792)
        page.show_pdf_page(page.rect, source, 0)
    _hold_in_structure_tree(doc, _page_form(doc, doc[0]), doc[0])

    redact_areas(doc[0], [_target(doc[0])], fill=(0, 0, 0))

    with pymupdf.open("pdf", doc.tobytes(garbage=4)) as out:
        assert out[0].get_text().split() == ["Other"]
        assert out[1].get_text().split() == ["SECRET", "Other"]


def test_a_form_an_annotation_shows_keeps_its_content():
    """Reached through the page's annotation, not the structure tree."""
    doc = form_doc(PLAIN)
    page = doc[0]
    form = _page_form(doc, page)
    annot = page.add_stamp_annot(pymupdf.Rect(300, 300, 400, 350), stamp=0)
    ap = doc.xref_get_key(annot.xref, "AP/N")
    assert ap[0] == "xref"
    doc.xref_set_key(annot.xref, "AP/N", f"{form} 0 R")

    redact_areas(page, [_target(page)], fill=(0, 0, 0))

    assert doc.xref_stream(form), "the annotation still shows it"
