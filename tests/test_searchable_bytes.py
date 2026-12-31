"""``searchable_bytes`` (tests/_redaction_fixtures.py), which the redaction
tests ask whether a word is still in a file: one it missed would let them
pass with the word there.

The word as the app itself cuts it before a redaction is in
tests/test_cut_shown_strings.py.
"""

import logging

import pytest
from _redaction_fixtures import (
    HEAD,
    form_doc,
    image_doc,
    searchable_bytes,
    stream_doc,
)
from pypdf.errors import PdfStreamError

CUT = b"[(S)(E)(C)(R)(E)(T)]TJ"
WRITTEN = {
    "whole": b"(SECRET) Tj",
    "whole_hex": b"<534543524554> Tj",
    "escaped": b"(S\\105CR\\\nET) Tj",
    "cut_in_one_TJ": CUT,
    "cut_in_one_TJ_hex": b"[<53> <45> <43> -20 <52> <45> <54>] TJ",
    "a_TJ_per_letter": b"[(S)]TJ [(E)]TJ [(C)]TJ [(R)]TJ [ -20 (E)]TJ [(T)]TJ []TJ",
    "a_Tj_per_letter": b"(S) Tj (E) Tj (C) Tj (R) Tj <45> Tj <54> Tj",
    "a_quote_per_part": b"(SE) ' (CR) ' (ET) '",
    "a_double_quote_per_part": b'0 0 (SE) " 0 0 (CR) " 0 0 <4554> "',
}


def _page(shown):
    return HEAD + b"72 700 Td 20 TL " + shown + b" 0 -40 Td (Other) Tj ET"


def _loose_stream(source, content):
    """A file with one more stream, which nothing draws, as it is."""
    doc = stream_doc(_page(b"(Line) Tj"))
    xref = doc.get_new_xref()
    doc.update_object(xref, source)
    doc.update_stream(xref, content, compress=False)
    if "/Filter" in source:
        doc.xref_set_key(xref, "Filter", "/FlateDecode")
    return doc.tobytes()


@pytest.mark.parametrize("deflate", [False, True], ids=["plain", "deflated"])
@pytest.mark.parametrize("kind", WRITTEN)
def test_a_word_is_found_however_its_letters_are_written(kind, deflate):
    data = stream_doc(_page(WRITTEN[kind])).tobytes(garbage=4, deflate=deflate)
    found = searchable_bytes(data)
    assert b"SECRET" in found and b"Other" in found


def test_what_is_between_the_letters_keeps_them_apart():
    data = stream_doc(_page(b"[(S)(E)(C)]TJ (Tail) Tj [(R)(E)(T)]TJ")).tobytes()
    found = searchable_bytes(data)
    assert b"SECTailRET" in found and b"SECRET" not in found


@pytest.mark.parametrize("make", [
    lambda: form_doc(_page(CUT), depth=2).tobytes(),
    lambda: _loose_stream("<<>>", CUT),
    lambda: _loose_stream("<</Type /Pattern /PatternType 1>>", CUT),
    lambda: stream_doc(b"/Span <</ActualText (SECRET)>> BDC EMC").tobytes(deflate=True),
    lambda: stream_doc(b"").tobytes() + b"% SECRET\n",
], ids=["form", "no_longer_drawn", "pattern", "not_shown", "no_object"])
def test_a_word_is_found_wherever_it_is(make):
    assert b"SECRET" in searchable_bytes(make())


def test_an_image_is_not_read_as_text():
    assert b"SECRET" in searchable_bytes(image_doc().tobytes(garbage=4))


@pytest.mark.parametrize("source, content, error", [
    ("<</Filter /FlateDecode>>", b"\x78\x9c" + b"\xff" * 15, ValueError),
    ("<<>>", b"(SECR", PdfStreamError),
    ("<<>>", b"(SE\\CRET) Tj", ValueError),
], ids=["bad_deflate", "cut_short", "bad_escape"])
def test_a_stream_that_is_not_read_whole_is_an_error(source, content, error):
    handlers = list(logging.getLogger("pypdf").handlers)
    with pytest.raises(error):
        searchable_bytes(_loose_stream(source, content))
    assert logging.getLogger("pypdf").handlers == handlers
