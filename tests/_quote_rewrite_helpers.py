"""What the tests of app.quote_rewrite share.

tests/test_quote_rewrite.py and tests/test_cut_shown_strings.py use it. Not
a test module: tests/_requirements_parsing.py says why pytest does not
collect it and why the tests can import it by bare name.
"""

from __future__ import annotations

import pymupdf
from _redaction_fixtures import HEAD

from app.redaction import snapshot_chars

# The start of a content stream: what it shows next begins at (72, 92).
AT = HEAD + b"72 700 Td "


def state(doc: pymupdf.Document, xref: int) -> tuple[bytes, list[tuple[str, str]]]:
    """The raw bytes and the entries a rewrite changes."""
    return (doc.xref_stream_raw(xref),
            [doc.xref_get_key(xref, k) for k in ("Filter", "DecodeParms", "DL")])


def target(page: pymupdf.Page, word: str = "SECRET") -> tuple[float, ...]:
    """The box of the first ``word`` of the page."""
    return tuple(page.search_for(word)[0])


def indirect_stream(doc: pymupdf.Document, data: bytes) -> str:
    """A new stream object that holds ``data``, as a reference to it."""
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, data)
    return f"{xref} 0 R"


def others(page: pymupdf.Page,
           word: str = "SECRET") -> list[tuple[str, tuple[float, float]]]:
    """The glyphs before and after ``word``, with their origins."""
    snap = snapshot_chars(page)
    text = "".join(snap.chars)
    start = text.find(word)
    return [(c, snap.origin(i)) for i, c in enumerate(text)
            if start < 0 or not start <= i < start + len(word)]
