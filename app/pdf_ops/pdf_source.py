"""PDFApps – pdf_ops.pdf_source: the objects and the content streams of an
open PDF, read and written as PDF source.

Pure: no Qt, no ``app.utils``, no translation and no ``pymupdf`` import.
What an object holds is given as the text that MuPDF writes for it. A name
is a ``str`` without its slash, spelled as MuPDF writes it in an object and
as it stands in a content stream: one name can come in two spellings.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app._content_tokens import Token, tokenize

if TYPE_CHECKING:
    import pymupdf

__all__ = [
    "GAP", "NAME", "REGULAR", "StoredStream", "called_names", "dictionary",
    "entries", "is_image", "items", "read_object", "resolve", "resolve_parts",
    "stream_data", "stream_number", "tokens",
]


# ── content streams ──────────────────────────────────────────────────────

REGULAR = rb"[^\x00\t\n\x0c\r ()<>\[\]{}/%]"
# A space or a comment, which is given a limit so that a long run of names
# is not read again and again.
GAP = rb"(?:[\x00\t\n\x0c\r ]|%[^\r\n]{0,255}[\r\n])"
NAME = rb"/(" + REGULAR + rb"*)"
# The /Resources entry that holds what an operator names.
_CATEGORIES = {
    b"Do": "XObject", b"gs": "ExtGState", b"sh": "Shading", b"Tf": "Font",
    b"cs": "ColorSpace", b"CS": "ColorSpace", b"scn": "Pattern",
    b"SCN": "Pattern", b"BDC": "Properties", b"DP": "Properties",
}
# A name and the operator that takes it; Tf has a number in between.
_CALL = re.compile(NAME + GAP + rb"+(?:[-+.\d]+" + GAP + rb"+)?("
                   + b"|".join(_CATEGORIES) + rb")(?!" + REGULAR + rb")")


def called_names(content: bytes) -> Iterator[tuple[str, str]]:
    """The (category, name) of each operator in *content* that takes a name,
    as many times as it is there.

    A string or the data of an inline image can look like one, so there can
    be more of them than the content has.
    """
    for name, operator in _CALL.findall(content):
        yield _CATEGORIES[operator], name.decode("latin-1")


# ── objects ──────────────────────────────────────────────────────────────

_REFERENCE = re.compile(r"(\d+) \d+ R")


def read_object(doc: pymupdf.Document, xref: int) -> str:
    """The source of object *xref*. One that MuPDF cannot read counts as
    null, which is what it is for a page that refers to it."""
    try:
        return doc.xref_object(xref, compressed=True)
    except RuntimeError:
        return "null"


def resolve(doc: pymupdf.Document, source: str) -> str:
    """The object that *source* refers to, or *source* itself."""
    reference = _REFERENCE.fullmatch(source)
    return read_object(doc, int(reference[1])) if reference else source


def resolve_parts(doc: pymupdf.Document, source: str) -> str:
    """What :func:`resolve` gives, with each object that it refers to in
    place of the reference: any part of an array can be one. The references
    in those objects stay."""
    return _REFERENCE.sub(lambda reference: resolve(doc, reference[0]),
                          resolve(doc, source))


def is_image(doc: pymupdf.Document, xref: int) -> bool:
    return doc.xref_get_key(xref, "Subtype") == ("name", "/Image")


def dictionary(values: dict[str, str]) -> str:
    """The source of a dictionary: the reverse of :func:`entries`."""
    return "<<" + "".join(f"/{name} {value}"
                          for name, value in values.items()) + ">>"


def tokens(source: str) -> list[Token]:
    """*source* comes from MuPDF, in ASCII, so each offset of a token is one
    in *source* too."""
    return tokenize(source.encode("latin-1", "replace"))


def entries(source: str) -> dict[str, str]:
    """The entries of the dictionary *source*, names without the slash and
    values as PDF source; empty when it is not a dictionary."""
    found = tokens(source)
    if not found or found[0].kind != "dict_open":
        return {}
    keys: list[Token] = []
    depth = 0
    after_key = False
    for token in found[1:-1]:
        # A name is a value where it comes right after a key.
        after_key = depth == 0 and token.kind == "name" and not after_key
        if after_key:
            keys.append(token)
        depth += token.kind.endswith("_open") - token.kind.endswith("_close")
    ends = [key.start for key in keys[1:]] + [found[-1].start]
    return {source[key.start + 1:key.end]: source[key.end:end].strip()
            for key, end in zip(keys, ends)}


def items(source: str) -> list[str]:
    """The items of the array *source*, as PDF source: a reference is one of
    them. Empty when it is not an array."""
    found = tokens(source)
    if not found or found[0].kind != "array_open":
        return []
    spans: list[tuple[int, int]] = []
    depth = 0
    for token in found[1:-1]:
        start = token.start
        if depth:  # it goes on with the item before it
            start = spans.pop()[0]
        elif token.kind == "keyword" and token.value == b"R":
            start = spans[-2][0]
            del spans[-2:]
        spans.append((start, token.end))
        depth += token.kind.endswith("_open") - token.kind.endswith("_close")
    return [source[start:end] for start, end in spans]


# ── streams ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class StoredStream:
    """A stream object: its dictionary, and its data as it is stored."""

    source: str
    raw: bytes

    @classmethod
    def load(cls, doc: pymupdf.Document, xref: int) -> StoredStream:
        return cls(read_object(doc, xref), doc.xref_stream_raw(xref))

    def store(self, doc: pymupdf.Document, xref: int) -> None:
        """Make object *xref*, which has to be a dictionary, this stream."""
        doc.update_stream(xref, self.raw, compress=0)
        # Last, for the update of the stream drops /Filter.
        doc.update_object(xref, self.source)


def stream_data(doc: pymupdf.Document, xref: int) -> bytes:
    """The data of stream *xref*, decoded."""
    return doc.xref_stream(xref) or b""


def stream_number(doc: pymupdf.Document, source: str) -> int | None:
    """The number of the stream *source* refers to; None if it is not one."""
    reference = _REFERENCE.fullmatch(source)
    if reference and doc.xref_is_stream(int(reference[1])):
        return int(reference[1])
    return None
