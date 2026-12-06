"""PDFApps – quote_rewrite: rewrite the ``'`` and ``"`` text operators of a
page before it is redacted (PR-SEC1, R5a).

PyMuPDF 1.28.2's ``apply_redactions`` mishandles text shown by ``'`` or
``"`` after ``TL`` and ``Td`` (its issue #5152, fixed in 2.x): it moves the
target, or the text after it, instead of only removing the target. The
checks of ``app.redaction`` see it (V2, V3) and refuse the save. Ghostscript
writes ``'`` after ``TL`` all the time, so a compressed file was refused
often. This module removes the cause first: it rewrites every ``'`` and
``"`` operator of the page's content streams and of the Form XObjects the
page reaches through its resources as ISO 32000-1 (Table 109) defines
them::

    string '          ->  T* string Tj
    aw ac string "    ->  aw Tw ac Tc T* string Tj

``Tw`` and ``Tc`` stay set afterwards, as ``"`` leaves them. The rewrite is
neutral by the specification, so it is harmless on 2.x too.

It only rewrites what it is sure of, and it proves the result:

* a stream is rewritten only if the tokenizer finds ``'`` or ``"`` as an
  operator in it; any doubt of the tokenizer (an inline image, an
  operation split between streams, unbalanced delimiters), or an operator
  whose operands are not what Table 109 says, leaves the whole page as it
  is;
* only streams it can read whole and put back exactly: no filter, or
  ``/FlateDecode`` whose zlib data ends cleanly, and in both cases no
  ``/DecodeParms`` and no ``/F`` (the data in an external file). A stream
  MuPDF decodes only in part would be cut short by the rewrite;
* after the rewrite the page, and every other page that draws one of the
  streams rewritten, must show exactly what it showed before (the
  caller's ``view``: the same glyphs at the same positions and the same
  render, pixel for pixel). If one does not, the raw bytes go back with
  their ``/Filter``, ``/DecodeParms`` and ``/DL``. So do they when
  anything raises on the way.

When nothing is rewritten the redaction's own checks decide, as before
this module. More than ``MAX_SHARING_PAGES`` other pages drawing the
streams leaves the page as it is too: checking them all would freeze the
editor, which saves on the GUI thread.

Pure: no Qt, no ``app.utils``, no ``pymupdf`` import; the functions take an
open document.
"""

import zlib
from dataclasses import dataclass

from app._content_tokens import iter_operations
from app.form_xobjects import _form_xrefs

__all__ = ["KEPT", "MAX_SHARING_PAGES", "NONE", "RESTORED", "SHARED",
           "UNSURE", "QuoteRewrite", "normalize_quote_operators",
           "rewrite_quote_operators"]

# What normalize_quote_operators did on a page.
NONE = "none"          # no quote operator: nothing to do
KEPT = "kept"          # rewritten, and the pages show the same
RESTORED = "restored"  # rewritten, a page changed: the bytes went back
UNSURE = "unsure"      # a doubt before writing: nothing rewritten
SHARED = "shared"      # too many other pages to check: nothing rewritten

MAX_SHARING_PAGES = 16

_WHITESPACE = b"\x00\t\n\x0c\r "
_STRING = ("string", "hexstring")
_NUMBER = ("number",)
# (kinds of the operands, in order) of each quote operator
_SIGNATURES = {b"'": (_STRING,), b'"': (_NUMBER, _NUMBER, _STRING)}
# The stream dictionary entries a rewrite changes and a restore puts back.
_STREAM_KEYS = ("Filter", "DecodeParms", "DL")
_RESTORABLE = ("null", "name", "array", "dict", "int", "float", "xref")


@dataclass(frozen=True)
class QuoteRewrite:
    """``outcome`` is one of the module's constants; ``streams`` the xrefs
    rewritten (or that would have been), ``operators`` how many quote
    operators they hold, ``other_pages`` the other pages checked."""

    outcome: str
    streams: tuple = ()
    operators: int = 0
    other_pages: tuple = ()


def _operands(op, operands):
    kinds = _SIGNATURES[op.value]
    if len(operands) != len(kinds) or any(
            tok.kind not in kind for tok, kind in zip(operands, kinds)):
        raise ValueError(f"{op.value.decode('latin-1')!r} with operands "
                         f"Table 109 does not give it, at {op.start}")
    return operands


def _edits(op, operands):
    """Insertions and replacements, as ``(start, end, bytes)``. Every one
    is padded with spaces: whitespace between two tokens never changes
    them, and a bare ``Tj`` next to a regular character would."""
    if op.value == b"'":
        (string,) = _operands(op, operands)
        return [(string.start, string.start, b" T* "),
                (op.start, op.end, b" Tj ")]
    word_space, char_space, string = _operands(op, operands)
    return [(word_space.end, word_space.end, b" Tw "),
            (char_space.end, char_space.end, b" Tc "),
            (string.start, string.start, b" T* "),
            (op.start, op.end, b" Tj ")]


def rewrite_quote_operators(data):
    """``data`` with every ``'`` and ``"`` operator rewritten as Table 109
    defines it, and how many there were: ``(new_data, count)``. Bytes
    outside the operations rewritten are kept as they are.

    Raises ``ValueError`` where the tokenizer is not sure of the stream,
    or where an operator's operands are not the ones Table 109 gives it.
    """
    data = bytes(data)
    edits = []
    count = 0
    for op, operands in iter_operations(data):
        if op.value in _SIGNATURES:
            edits += _edits(op, operands)
            count += 1
    if not edits:
        return data, 0
    out, pos = [], 0
    # In stream order already, and never re-sorted: in "1 2(c)" the Tc
    # after the 2 and the T* before the (c) go at the same byte, Tc first.
    for start, end, text in edits:
        out += [data[pos:start], text]
        pos = end
    out.append(data[pos:])
    return b"".join(out), count


# ── the streams ──────────────────────────────────────────────────────────

def _page_streams(doc, page):
    """The page's content streams, then the Form XObjects it reaches."""
    return list(dict.fromkeys([*page.get_contents(),
                               *sorted(_form_xrefs(doc, page))]))


def _require_rewritable(doc, xref, decoded):
    """Raise ``ValueError`` unless ``decoded`` is the whole stream and the
    stream can be put back exactly (see the module's docstring)."""
    keys = {key: doc.xref_get_key(xref, key) for key in _STREAM_KEYS}
    if keys["DecodeParms"][0] != "null" or doc.xref_get_key(xref, "F")[0] != "null":
        raise ValueError(f"stream {xref} has decode parameters or a file")
    if any(kind not in _RESTORABLE for kind, _value in keys.values()):
        raise ValueError(f"stream {xref} has an entry it cannot put back")
    raw = doc.xref_stream_raw(xref) or b""
    kind, value = keys["Filter"]
    if kind == "null":
        if raw != decoded:
            raise ValueError(f"stream {xref} is not read as it is stored")
        return
    if (kind, "".join(value.split())) not in (("name", "/FlateDecode"),
                                               ("array", "[/FlateDecode]")):
        raise ValueError(f"stream {xref} has a filter other than Flate")
    inflater = zlib.decompressobj()
    try:
        whole = inflater.decompress(raw) + inflater.flush()
    except zlib.error as exc:
        raise ValueError(f"stream {xref} has bad zlib data") from exc
    if (not inflater.eof or inflater.unused_data.strip(_WHITESPACE)
            or whole != decoded):
        raise ValueError(f"stream {xref} is not read whole")


def _plan(doc, page):
    """``[(xref, new_data, count)]`` of the streams to rewrite. Raises
    ``ValueError`` at the first doubt."""
    plan = []
    for xref in _page_streams(doc, page):
        data = doc.xref_stream(xref) or b""
        if b"'" not in data and b'"' not in data:
            continue  # a cheap filter: most streams have neither byte
        new, count = rewrite_quote_operators(data)
        if count:
            _require_rewritable(doc, xref, data)
            plan.append((xref, new, count))
    contents = page.get_contents()
    if plan and len(contents) > 1:
        # An operation may run on from one content stream into the next:
        # its operands are then left at the end of a stream the filter
        # skipped, and read alone the next one looks whole.
        planned = {xref for xref, _new, _count in plan}
        for xref in contents:
            if xref not in planned:
                for _operation in iter_operations(doc.xref_stream(xref) or b""):
                    pass
    return plan


def _pages_sharing(doc, page, xrefs):
    """The other pages whose content streams or Forms include ``xrefs``."""
    others = []
    for index in range(doc.page_count):
        if index == page.number:
            continue
        other = doc[index]
        if xrefs.intersection(other.get_contents()) or (
                xrefs & _form_xrefs(doc, other)):
            others.append(index)
    return others


def _save(doc, xref):
    return (xref, doc.xref_stream_raw(xref) or b"",
            {key: doc.xref_get_key(xref, key) for key in _STREAM_KEYS})


def _write(doc, xref, data):
    # Stored uncompressed: compress=0 also drops /Filter and /DecodeParms,
    # where PyMuPDF's default compression would keep a stale /DecodeParms
    # (a PNG predictor) over the new Flate data and garble the stream
    # (measured on 1.28.2). The save deflates it.
    doc.update_stream(xref, data, compress=0)
    if doc.xref_get_key(xref, "DL")[0] != "null":
        doc.xref_set_key(xref, "DL", "null")


def _restore(doc, saved):
    for xref, raw, keys in saved:
        doc.update_stream(xref, raw, compress=0)
        for key, (kind, value) in keys.items():
            if kind != "null":
                doc.xref_set_key(xref, key, value)


def normalize_quote_operators(page, view, *, before=None,
                              max_sharing_pages=MAX_SHARING_PAGES):
    """Rewrite the quote operators the page draws, and prove it changed
    nothing it shows. Returns a :class:`QuoteRewrite`.

    ``view(page)`` returns what the page shows, comparable with ``==``;
    ``before`` is ``view(page)`` already taken, if the caller has it.
    Errors other than a doubt about a stream propagate, after the streams
    are put back.
    """
    doc = page.parent
    try:
        plan = _plan(doc, page)
    except ValueError:
        return QuoteRewrite(UNSURE)
    if not plan:
        return QuoteRewrite(NONE)
    streams = tuple(xref for xref, _data, _count in plan)
    operators = sum(count for _xref, _data, count in plan)
    others = _pages_sharing(doc, page, set(streams))
    if len(others) > max_sharing_pages:
        return QuoteRewrite(SHARED, streams, operators, tuple(others))
    pages = [page] + [doc[index] for index in others]
    views = [view(page) if before is None else before]
    views += [view(other) for other in pages[1:]]
    saved = [_save(doc, xref) for xref in streams]
    try:
        for xref, data, _count in plan:
            _write(doc, xref, data)
        same = all(view(p) == shown for p, shown in zip(pages, views))
    except BaseException:
        _restore(doc, saved)
        raise
    if not same:
        _restore(doc, saved)
        return QuoteRewrite(RESTORED, streams, operators, tuple(others))
    return QuoteRewrite(KEPT, streams, operators, tuple(others))
