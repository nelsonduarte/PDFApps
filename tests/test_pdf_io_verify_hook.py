"""The ``verify`` hook of app.pdf_io.atomic_pdf_write (PR-SEC1, R2).

The order is save, close, verify, replace: a ``verify`` that raises leaves
the destination as it was (or absent), no temporary file behind, and the
exception reaches the caller. ``BasePage._atomic_pdf_write`` passes it on.
"""

import inspect
import os
from pathlib import Path

import pymupdf
import pytest
from pypdf import PdfWriter

from app import pdf_io


class _Refused(Exception):
    pass


class _SpyDoc:
    """Looks like a pymupdf.Document to atomic_pdf_write (module and
    ``save``), and logs every step."""

    def __init__(self, events, payload=b"%PDF-1.7 new\n"):
        self.events = events
        self.payload = payload
        self.closed = False

    def save(self, path, **opts):
        self.events.append(("save", path))
        with open(path, "wb") as fh:
            fh.write(self.payload)

    def close(self):
        self.events.append(("close",))
        self.closed = True


_SpyDoc.__module__ = "pymupdf.spy"


def _folder(tmp_path):
    folder = tmp_path / "pasta com espaço ç"
    folder.mkdir()
    return folder


def test_verify_runs_after_save_and_close_and_before_replace(tmp_path):
    folder = _folder(tmp_path)
    dst = folder / "destino ç.pdf"
    dst.write_bytes(b"%PDF-1.7 old\n")
    events = []
    doc = _SpyDoc(events)

    def verify(path):
        events.append(("verify", path))
        assert doc.closed, "verify must see the writer closed"
        assert Path(path).read_bytes() == doc.payload
        assert dst.read_bytes() == b"%PDF-1.7 old\n", "replace came first"

    pdf_io.atomic_pdf_write(doc, str(dst), close_writer=True, verify=verify)

    assert [e[0] for e in events] == ["save", "close", "verify"]
    tmp = events[0][1]
    assert events[2][1] == tmp
    assert Path(tmp).parent == folder and tmp.endswith(".pdf")
    assert dst.read_bytes() == doc.payload
    assert sorted(p.name for p in folder.iterdir()) == ["destino ç.pdf"]


@pytest.mark.parametrize("existing", [True, False], ids=["overwrite", "new"])
def test_a_verify_that_raises_leaves_the_destination_and_no_temporary(
        tmp_path, existing):
    folder = _folder(tmp_path)
    dst = folder / "destino ç.pdf"
    if existing:
        dst.write_bytes(b"%PDF-1.7 old\n")
    before = sorted(p.name for p in folder.iterdir())
    seen = []
    refusal = _Refused("not verified")

    def verify(path):
        seen.append(path)
        assert os.path.exists(path)
        raise refusal

    with pytest.raises(_Refused) as info:
        pdf_io.atomic_pdf_write(_SpyDoc([]), str(dst), close_writer=True,
                                verify=verify)

    assert info.value is refusal
    assert len(seen) == 1 and not os.path.exists(seen[0])
    assert sorted(p.name for p in folder.iterdir()) == before
    if existing:
        assert dst.read_bytes() == b"%PDF-1.7 old\n"
    else:
        assert not dst.exists()


def test_without_verify_nothing_changes(tmp_path):
    folder = _folder(tmp_path)
    dst = folder / "destino ç.pdf"
    events = []
    pdf_io.atomic_pdf_write(_SpyDoc(events), str(dst), close_writer=True)
    assert [e[0] for e in events] == ["save", "close"]
    assert dst.read_bytes() == b"%PDF-1.7 new\n"


def test_the_pypdf_writer_is_verified_too(tmp_path):
    folder = _folder(tmp_path)
    dst = folder / "destino ç.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    seen = []

    def verify(path):
        seen.append(Path(path).read_bytes()[:5])
        raise _Refused()

    with pytest.raises(_Refused):
        pdf_io.atomic_pdf_write(writer, str(dst), verify=verify)
    assert seen == [b"%PDF-"]
    assert list(folder.iterdir()) == []


def test_a_verify_that_opens_and_closes_the_file_lets_the_replace_through(
        tmp_path):
    """The real use: the check opens the written PDF with PyMuPDF. On
    Windows an open handle would make ``os.replace`` fail."""
    folder = _folder(tmp_path)
    src = folder / "original ç.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Hello")
    doc.save(src)
    doc.close()
    dst = folder / "destino ç.pdf"
    dst.write_bytes(b"%PDF-1.7 old\n")
    doc = pymupdf.open(src)
    texts = []

    def verify(path):
        check = pymupdf.open(path)
        try:
            texts.append(check[0].get_text().strip())
        finally:
            check.close()

    pdf_io.atomic_pdf_write(doc, str(dst), save_opts={"garbage": 4},
                            close_writer=True, verify=verify)
    assert doc.is_closed
    assert texts == ["Hello"]
    with pymupdf.open(dst) as out:
        assert out[0].get_text().strip() == "Hello"
    os.replace(dst, folder / "movido.pdf")  # nothing holds it open


def test_base_page_passes_verify_through(tmp_path):
    from app.base import BasePage

    folder = _folder(tmp_path)
    dst = folder / "destino ç.pdf"
    dst.write_bytes(b"%PDF-1.7 old\n")
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)

    def verify(path):
        raise _Refused()

    with pytest.raises(_Refused):
        BasePage._atomic_pdf_write(writer, str(dst), verify=verify)
    assert dst.read_bytes() == b"%PDF-1.7 old\n"
    assert sorted(p.name for p in folder.iterdir()) == ["destino ç.pdf"]


def test_verify_is_keyword_only(tmp_path):
    verify = inspect.signature(pdf_io.atomic_pdf_write).parameters["verify"]
    assert verify.kind is inspect.Parameter.KEYWORD_ONLY
    # inspect.signature follows __wrapped__, so a functools.wraps wrapper
    # that takes the options positionally passes the check above: the call
    # must fail too, on the arity check and not inside. A list, not a
    # tuple: CodeQL (py/call/wrong-arguments) counts a starred tuple's
    # items and would flag this deliberate call.
    dst = tmp_path / "x.pdf"
    positional = [PdfWriter(), str(dst), None, None, False, lambda p: None]
    with pytest.raises(TypeError,
                       match="takes 2 positional arguments but 6 were given"):
        pdf_io.atomic_pdf_write(*positional)
    assert list(tmp_path.iterdir()) == []
