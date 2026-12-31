"""PDFApps – quote_rewrite: rewrite the text operators of a page that the
library would misplace, before it is redacted (PR-SEC1, R5a).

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

PyMuPDF 2.0 to 2.3 have another defect: when the redaction takes only part
of a string, the text after it moves (issue #5201). With ``cut_strings``
this module also shows each character code of the page's ``Tj`` and ``TJ``
strings as a string of its own (:func:`cut_shown_strings`), which is
neutral too, so nothing is ever taken from inside one. PyMuPDF 1.28.2 does
not need it, and without ``cut_strings`` only the quote operators change.

It only rewrites what it is sure of, and it proves the result:

* a stream is rewritten only if it has something to rewrite; any doubt of
  the tokenizer (an inline image, an operation split between streams,
  unbalanced delimiters), or a quote operator whose operands are not what
  Table 109 says, leaves the whole page as it is;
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
editor, which saves on the GUI thread. With ``cut_strings`` only the Forms
are left then, and the page's own streams are still rewritten: a letterhead
every page draws must not leave the text of the page uncut.

Pure: no Qt, no ``app.utils``, no ``pymupdf`` import; the functions take an
open document.
"""

import zlib
from dataclasses import dataclass

from app._content_tokens import iter_operations, tokenize
from app.form_xobjects import _form_xrefs

__all__ = ["CUT_FROM_MUPDF", "KEPT", "MAX_SHARING_PAGES", "NONE", "RESTORED",
           "SHARED", "UNSURE", "QuoteRewrite", "cut_shown_strings",
           "normalize_quote_operators", "rewrite_quote_operators"]

# What normalize_quote_operators did on a page.
NONE = "none"          # nothing to rewrite
KEPT = "kept"          # rewritten, and the pages show the same
RESTORED = "restored"  # rewritten, a page changed: the bytes went back
UNSURE = "unsure"      # a doubt before writing: nothing rewritten
SHARED = "shared"      # too many other pages to check: nothing rewritten

MAX_SHARING_PAGES = 16

# The first MuPDF whose redaction needs the strings cut (PyMuPDF 2.0 has
# it). There is no upper bound: the cut is harmless where it is not needed.
# test_mupdf_still_needs_the_strings_cut (tests/test_quote_rewrite.py) fails
# with the first MuPDF that does not need it; cut_shown_strings, _cut,
# _code_sizes and every cut_strings can go once requirements.txt admits no
# older 2.x.
CUT_FROM_MUPDF = (1, 28, 5)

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
    return _splice(data, edits), count


def _splice(data, edits):
    """``data`` with the ``(start, end, bytes)`` of ``edits`` put in."""
    out, pos = [], 0
    # In stream order already, and never re-sorted: in "1 2(c)" the Tc
    # after the 2 and the T* before the (c) go at the same byte, Tc first.
    for start, end, text in edits:
        out += [data[pos:start], text]
        pos = end
    out.append(data[pos:])
    return b"".join(out)


def _cut(items, size, scaled):
    """The operand of a ``Tj`` or ``TJ`` (its tokens, ``items``) and its
    operator, with one string of ``size`` bytes per character code; None if
    the library needs no cut there. ``scaled`` also gives each code a
    ``TJ`` of its own, so no adjustment is between two codes of one."""
    lengths = [len(tok.value) for tok in items if tok.kind in _STRING]
    if (sum(lengths) if scaled else max(lengths, default=0)) <= size:
        return None
    out = []
    for tok in items:
        if tok.kind in _STRING:
            for at in range(0, len(tok.value), size):
                code = tok.value[at:at + size].hex().encode("ascii")
                out.append(b"<" + code + (b">] TJ [" if scaled else b">"))
        elif tok.kind in _NUMBER:
            out.append(tok.value)
    return b" [" + b" ".join(out) + b"] TJ "


def cut_shown_strings(data, sizes, state):
    """``data`` with each string a ``Tj`` or a ``TJ`` shows cut into one
    string per character code. PDF shows both the same; the redaction
    filter of MuPDF from ``CUT_FROM_MUPDF`` on does not:

    * #5201: where it removes a character after one it keeps in the same
      string, it loses the advance of that first removed character, and the
      rest of the line moves over the removed text. A string of one code is
      either kept whole or removed whole;
    * under a ``Tz`` other than 100 it multiplies the adjustments between
      the strings of a ``TJ`` by the scale instead of dividing by it. With
      one ``TJ`` per code it writes no adjustment at all.

    ``sizes`` gives the bytes per character code of each font by its
    resource name; a string in a font that is not there stays whole.
    ``state`` is a stack of ``(font, scaled)``, kept up to date here so that
    the content streams of one page can share it.

    Raises ``ValueError`` where the tokenizer is not sure of the stream.
    """
    edits = []
    for op, operands in iter_operations(data):
        font, scaled = state[-1]
        if op.value == b"q":
            state.append(state[-1])
        elif op.value == b"Q" and len(state) > 1:
            state.pop()
        elif op.value == b"Tf" and operands:
            state[-1] = (operands[0].value, scaled)
        elif op.value == b"Tz" and operands:
            state[-1] = (font, float(operands[0].value) != 100)
        elif op.value in (b"Tj", b"TJ") and operands and sizes.get(font):
            start = operands[0].start
            new = _cut(tokenize(data[start:op.start]), sizes[font], scaled)
            if new is not None:
                edits.append((start, op.end, new))
    return _splice(data, edits)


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


def _code_sizes(page):
    """``{stream xref: {font resource name: bytes per character code}}``,
    with 0 for the page itself. A composite font is there only with an
    Identity CMap (two bytes): any other may mix code lengths."""
    sizes = {}
    for font in page.get_fonts(full=True):
        _xref, _ext, kind, _base, name, encoding, owner = font
        if kind != "Type0" or encoding.startswith("Identity"):
            sizes.setdefault(owner, {})[name.encode("utf-8", "replace")] = (
                2 if kind == "Type0" else 1)
    return sizes


def _plan(doc, page, cut_strings):
    """``[(xref, new_data, count)]`` of the streams to rewrite, ``count``
    being the quote operators in each. Raises ``ValueError`` at the first
    doubt."""
    plan = []
    contents = page.get_contents()
    sizes = _code_sizes(page) if cut_strings else {}
    page_state = [(None, False)]
    for xref in _page_streams(doc, page):
        data = doc.xref_stream(xref) or b""
        new, count = data, 0
        if b"'" in data or b'"' in data:  # most streams have neither byte
            new, count = rewrite_quote_operators(data)
        if cut_strings:
            own = xref in contents
            new = cut_shown_strings(new, sizes.get(0 if own else xref, {}),
                                    page_state if own else [(None, False)])
        if new != data:
            _require_rewritable(doc, xref, data)
            plan.append((xref, new, count))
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


def normalize_quote_operators(page, view, *, before=None, cut_strings=False,
                              max_sharing_pages=MAX_SHARING_PAGES):
    """Rewrite the quote operators the page draws, and prove it changed
    nothing it shows. Returns a :class:`QuoteRewrite`.

    ``view(page)`` returns what the page shows, comparable with ``==``;
    ``before`` is ``view(page)`` already taken, if the caller has it.
    ``cut_strings`` also cuts the strings shown (see
    :func:`cut_shown_strings`); the caller sets it from ``CUT_FROM_MUPDF``.
    Errors other than a doubt about a stream propagate, after the streams
    are put back.
    """
    doc = page.parent
    try:
        plan = _plan(doc, page, cut_strings)
    except ValueError:
        return QuoteRewrite(UNSURE)
    if not plan:
        return QuoteRewrite(NONE)
    others = _pages_sharing(doc, page, {item[0] for item in plan})
    if cut_strings and len(others) > max_sharing_pages:
        contents = page.get_contents()
        plan = [item for item in plan if item[0] in contents] or plan
        others = _pages_sharing(doc, page, {item[0] for item in plan})
    streams = tuple(xref for xref, _data, _count in plan)
    operators = sum(count for _xref, _data, count in plan)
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
