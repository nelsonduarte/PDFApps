"""The rewrite of the quote operators before a redaction (PR-SEC1, R5a).

``'`` and ``"`` become what ISO 32000-1 Table 109 says they are, in the
page's content streams and in the Form XObjects it reaches, so PyMuPDF
1.28.2's #5152 has nothing to act on. Only what the tokenizer is sure of,
in streams that can be put back exactly; after the rewrite the page, and
every other page drawing a stream rewritten, must show the same, or the
raw bytes go back with their stream dictionary entries.

With the MuPDF of PyMuPDF 2.x the same pass also cuts the strings shown
into one per character code (#5201): tests/test_cut_shown_strings.py. The
tests below run on both versions requirements.txt admits, and each says so
where the two differ: ``QUOTES_MOVE`` is the version with #5152, ``CUTS``
the ones with #5201.
"""

import io
import zlib

import pymupdf
import pytest
from _quote_rewrite_helpers import AT as _AT
from _quote_rewrite_helpers import indirect_stream as _indirect_stream
from _quote_rewrite_helpers import others as _others
from _quote_rewrite_helpers import state as _state
from _quote_rewrite_helpers import target as _target
from _redaction_fixtures import (
    HEAD,
    INLINE_IMAGE,
    QUOTE_AFFECTED,
    QUOTE_CLEAN,
    QUOTE_SPLIT,
    QUOTES_MOVE,
    form_doc,
    set_resource,
    split_stream_doc,
    stream_doc,
)
from pypdf import PdfReader

from app import quote_rewrite, redaction
from app._content_tokens import iter_operations
from app.editor.apply_edits import apply_pending_edits
from app.editor.text_reinsert import _reinsert_edited_text
from app.form_xobjects import _form_xrefs
from app.quote_rewrite import (
    CUT_FROM_MUPDF,
    KEPT,
    MAX_SHARING_PAGES,
    NONE,
    RESTORED,
    SHARED,
    UNSURE,
    QuoteRewrite,
    normalize_quote_operators,
    rewrite_quote_operators,
)
from app.redaction import (
    RedactionVerificationError,
    page_view,
    redact_areas,
    snapshot_chars,
    snapshot_render,
    verify_saved,
)

QUOTE_TAIL = QUOTE_AFFECTED["quote_tail"]
CUTS = pymupdf.mupdf_version_tuple >= CUT_FROM_MUPDF


def _ops(data):
    return [(op.value, [t.value for t in operands])
            for op, operands in iter_operations(data)]


def _text(page):
    return "".join(snapshot_chars(page).chars)


def _no_quote_operator(doc, xrefs):
    return all(op not in (b"'", b'"') for x in xrefs
               for op, _ in _ops(doc.xref_stream(x)))


def _raw_stream_doc(raw, **keys):
    """``stream_doc`` whose content stream holds ``raw`` as stored, with
    the dictionary entries ``keys``."""
    doc = stream_doc(b"")
    xref = doc[0].get_contents()[0]
    doc.update_stream(xref, raw, compress=0)
    for key, value in keys.items():
        doc.xref_set_key(xref, key, value)
    return doc, xref


def _share_contents(doc, pages=1):
    """Add ``pages`` pages drawing the first page's content stream."""
    first = doc[0]
    resources = doc.xref_get_key(first.xref, "Resources")[1]
    contents = first.get_contents()[0]
    for _ in range(pages):
        page = doc.new_page(width=612, height=792)
        doc.xref_set_key(page.xref, "Resources", resources)
        doc.xref_set_key(page.xref, "Contents", f"{contents} 0 R")
    return doc


# ── the bytes ────────────────────────────────────────────────────────────

def test_a_single_quote_becomes_t_star_and_tj():
    new, count = rewrite_quote_operators(b"(a) '")
    assert count == 1
    assert new == b" T* (a)  Tj "
    assert _ops(new) == [(b"T*", []), (b"Tj", [b"a"])]


def test_a_double_quote_sets_word_then_char_spacing_first():
    new, count = rewrite_quote_operators(b'3 1.5 (a) "')
    assert count == 1
    assert _ops(new) == [(b"Tw", [b"3"]), (b"Tc", [b"1.5"]), (b"T*", []),
                         (b"Tj", [b"a"])]


def test_operators_touching_their_neighbours_stay_apart():
    # ' and " are regular characters: "'1" would be one word, so a space
    # follows each; the strings and numbers before them touch them
    new, count = rewrite_quote_operators(b"[(x)]TJ(a)'(b)' 1 2(c)\"<41>' Q")
    assert count == 4
    assert _ops(new) == [
        (b"TJ", [b"["]), (b"T*", []), (b"Tj", [b"a"]), (b"T*", []),
        (b"Tj", [b"b"]), (b"Tw", [b"1"]), (b"Tc", [b"2"]), (b"T*", []),
        (b"Tj", [b"c"]), (b"T*", []), (b"Tj", [b"A"]), (b"Q", [])]


def test_bytes_outside_the_operations_are_kept():
    data = b"% it's a comment\nq 1 0 0 1 5 5 cm BT /F1 9 Tf (x) ' ET Q\n"
    new, count = rewrite_quote_operators(data)
    assert count == 1
    assert new == (b"% it's a comment\nq 1 0 0 1 5 5 cm BT /F1 9 Tf  T* (x)  Tj "
                   b" ET Q\n")


@pytest.mark.parametrize("data", [b"BT (it's) Tj ET", b'BT (say "hi") Tj ET',
                                  b"% ' and \"\nBT (x) Tj ET", b""])
def test_quotes_that_are_not_operators_change_nothing(data):
    assert rewrite_quote_operators(data) == (data, 0)


def test_the_rewrite_is_idempotent():
    new, _ = rewrite_quote_operators(QUOTE_TAIL)
    assert rewrite_quote_operators(new) == (new, 0)


@pytest.mark.parametrize("data", [
    INLINE_IMAGE + b"BT (a) ' ET",       # an inline image
    b"BT ' ET",                          # no operand
    b"BT 1 (a) ' ET",                    # one operand too many
    b"BT 1 ' ET",                        # a number to show
    b'BT 1 (a) " ET',                    # " short of an operand
    b'BT (w) 1 (a) " ET',                # a string as word spacing
    b"BT [(a)] ' ET",                    # an array to show
    b"BT (a ' ET",                       # an unbalanced string
    b"BT (a) ' 1",                       # an operand left at the end
    b"/P << /A 1 ] BDC BT (a) ' ET EMC",  # a ] closing a <<
    b"/P [ /A 1 >> BDC BT (a) ' ET EMC",  # a >> closing a [
])
def test_a_stream_it_is_not_sure_of_raises(data):
    with pytest.raises(ValueError):
        rewrite_quote_operators(data)


# ── a page ───────────────────────────────────────────────────────────────

_FIXTURES = {**QUOTE_AFFECTED, **QUOTE_CLEAN}


@pytest.mark.parametrize("name", sorted(_FIXTURES))
def test_every_fixture_is_rewritten_and_shows_the_same(name):
    content = _FIXTURES[name]
    page = stream_doc(content)[0]
    quotes = content.count(b"'") + content.count(b'"')
    before = page_view(page)
    result = normalize_quote_operators(page, page_view)
    if not quotes:
        assert result == QuoteRewrite(NONE)
        return
    assert result.outcome == KEPT
    assert result.streams == tuple(page.get_contents())
    assert result.operators == quotes
    assert page_view(page) == before
    assert _no_quote_operator(page.parent, result.streams)


def test_a_page_without_quote_operators_is_left_alone():
    doc = stream_doc(HEAD + b"72 700 Td (it's SECRET) Tj ET")
    xref = doc[0].get_contents()[0]
    state = _state(doc, xref)
    assert normalize_quote_operators(doc[0], page_view) == QuoteRewrite(NONE)
    assert _state(doc, xref) == state


def test_a_second_call_finds_nothing_to_do():
    page = stream_doc(QUOTE_TAIL)[0]
    assert normalize_quote_operators(page, page_view).outcome == KEPT
    assert normalize_quote_operators(page, page_view).outcome == NONE


def test_the_written_stream_has_no_stale_entries():
    doc = stream_doc(QUOTE_TAIL)
    xref = doc[0].get_contents()[0]
    doc.xref_set_key(xref, "DL", str(len(QUOTE_TAIL)))
    assert normalize_quote_operators(doc[0], page_view).outcome == KEPT
    raw, keys = _state(doc, xref)
    assert [kind for kind, _value in keys] == ["null", "null", "null"]
    assert raw == doc.xref_stream(xref)


@pytest.mark.parametrize("depth", [1, 2])
def test_quote_operators_inside_forms_are_rewritten(depth):
    doc = form_doc(QUOTE_TAIL, depth=depth)
    page = doc[0]
    forms = _form_xrefs(doc, page)
    result = normalize_quote_operators(page, page_view)
    assert result.outcome == KEPT
    assert set(result.streams) <= forms | set(page.get_contents())
    assert result.operators == 2
    assert _no_quote_operator(doc, forms)


def test_a_form_redaction_passes_with_the_rewrite():
    page = form_doc(QUOTE_TAIL, depth=2)[0]
    before = _text(page)
    redact_areas(page, [_target(page)])
    assert _text(page) == before.replace("SECRET", "")


def _indirect(doc, value):
    xref = doc.get_new_xref()
    doc.update_object(xref, value)
    return f"{xref} 0 R"


def test_a_form_reached_through_indirect_values_is_rewritten():
    """Review S-11: /XObject, and the Form's /Subtype, given by reference."""
    doc = form_doc(QUOTE_TAIL)
    page = doc[0]
    forms = sorted(_form_xrefs(doc, page))
    kind, value = doc.xref_get_key(page.xref, "Resources/XObject")
    assert kind == "dict"
    set_resource(doc, page, "XObject", _indirect(doc, value))
    for xref in forms:
        doc.xref_set_key(xref, "Subtype", _indirect(doc, "/Form"))
    assert "SECRET" in page.get_text(), "MuPDF still draws the Forms"
    assert sorted(_form_xrefs(doc, page)) == forms
    result = normalize_quote_operators(page, page_view)
    assert result.outcome == KEPT and result.operators == 2
    assert _no_quote_operator(doc, forms)


def test_the_page_is_left_alone_at_the_first_doubt():
    """All or nothing: the first stream is fine, the second has an inline
    image."""
    doc = split_stream_doc(QUOTE_TAIL, INLINE_IMAGE)
    states = [_state(doc, x) for x in doc[0].get_contents()]
    assert normalize_quote_operators(doc[0], page_view) == QuoteRewrite(UNSURE)
    assert [_state(doc, x) for x in doc[0].get_contents()] == states


@pytest.mark.parametrize("first, second", [
    (HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td (SECRET)", b"' ET"),
    # the second stream reads well alone: the operand left at the end of
    # the first, which has no quote, belongs to its "
    (HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td 3", b'1 2 (SECRET) " ET'),
], ids=["operator without its operands", "operand left before"])
def test_an_operation_split_between_streams_is_left_alone(first, second):
    doc = split_stream_doc(first, second)
    states = [_state(doc, x) for x in doc[0].get_contents()]
    assert normalize_quote_operators(doc[0], page_view).outcome == UNSURE
    assert [_state(doc, x) for x in doc[0].get_contents()] == states


# ── streams it can put back exactly (review S-5) ─────────────────────────

_FLATE = zlib.compress(QUOTE_TAIL)


@pytest.mark.parametrize("raw, keys", [
    (QUOTE_TAIL, {}),
    (_FLATE, {"Filter": "/FlateDecode"}),
    (_FLATE, {"Filter": "[/FlateDecode]"}),
    (_FLATE + b"\r\n", {"Filter": "/FlateDecode"}),
], ids=["no filter", "flate", "flate in an array", "flate then a new line"])
def test_streams_it_can_read_whole_are_rewritten(raw, keys):
    doc, xref = _raw_stream_doc(raw, **keys)
    assert normalize_quote_operators(doc[0], page_view).outcome == KEPT
    assert _no_quote_operator(doc, [xref])


# Comment lines after the operators: a stream cut in the middle of them
# still reads as whole operations, only zlib knows it ended early.
_LONG = zlib.compress(QUOTE_TAIL + b"\n" + b"".join(
    b"%% line %d\n" % (i * 7919 % 100003) for i in range(3000)))


@pytest.mark.parametrize("raw, keys", [
    (_FLATE, {"Filter": "/FlateDecode", "DecodeParms": "<</Predictor 1>>"}),
    # Stored as is: with /F, MuPDF 1.28.2 reads the bytes undecoded, so
    # Flate data would show no quote and never reach the check.
    (QUOTE_TAIL, {"F": "(external.bin)"}),
    (_FLATE[:-4], {"Filter": "/FlateDecode"}),
    (_LONG[:len(_LONG) // 2], {"Filter": "/FlateDecode"}),
    (_FLATE + b"junk", {"Filter": "/FlateDecode"}),
    (QUOTE_TAIL.hex().encode() + b">", {"Filter": "/ASCIIHexDecode"}),
    (zlib.compress(QUOTE_TAIL.hex().encode() + b">"),
     {"Filter": "[/FlateDecode /ASCIIHexDecode]"}),
], ids=["decode parameters", "external file", "no checksum",
        "cut in the middle", "data after the end", "hex", "two filters"])
def test_streams_it_cannot_put_back_exactly_are_left_alone(raw, keys):
    doc, xref = _raw_stream_doc(raw, **keys)
    state = _state(doc, xref)
    assert normalize_quote_operators(doc[0], page_view).outcome == UNSURE
    assert _state(doc, xref) == state


# ── the proof, and putting the bytes back (review S-2) ───────────────────

def _bad_rewrite(data):
    """A rewrite that is not Table 109's: ' becomes Tj, without the T*."""
    new, count = rewrite_quote_operators(data)
    return new.replace(b" T* ", b" "), count


@pytest.mark.parametrize("encrypted", [False, True])
@pytest.mark.parametrize("filter_", ["/FlateDecode", "[/FlateDecode]"])
def test_a_rewrite_that_changes_the_page_is_undone(monkeypatch, filter_,
                                                   encrypted):
    doc, xref = _raw_stream_doc(_FLATE, Filter=filter_,
                                DL=str(len(QUOTE_TAIL)))
    if encrypted:
        data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                           user_pw="u", owner_pw="o")
        doc = pymupdf.open("pdf", data)
        assert doc.authenticate("u")
        xref = doc[0].get_contents()[0]
    state = _state(doc, xref)
    before = page_view(doc[0])
    monkeypatch.setattr(quote_rewrite, "rewrite_quote_operators", _bad_rewrite)
    result = normalize_quote_operators(doc[0], page_view)
    assert result.outcome == RESTORED and result.streams == (xref,)
    assert _state(doc, xref) == state, "the raw bytes and entries are back"
    assert page_view(doc[0]) == before


def _grey_rewrite(data):
    """Table 109's rewrite, but the text turns grey: the same glyphs in the
    same places, other pixels."""
    new, count = rewrite_quote_operators(data)
    return new.replace(b" T* ", b" 0.5 g T* "), count


def test_a_rewrite_that_changes_only_the_pixels_is_undone(monkeypatch):
    control = stream_doc(QUOTE_TAIL)
    xref = control[0].get_contents()[0]
    chars, render = snapshot_chars(control[0]), snapshot_render(control[0])
    control.update_stream(xref, _grey_rewrite(control.xref_stream(xref))[0])
    assert page_view(control[0])[:3] == page_view(control[0], chars, render)[:3]
    assert snapshot_render(control[0]) != render, "only the render differs"

    page = stream_doc(QUOTE_TAIL)[0]
    xref = page.get_contents()[0]
    state = _state(page.parent, xref)
    monkeypatch.setattr(quote_rewrite, "rewrite_quote_operators", _grey_rewrite)
    assert normalize_quote_operators(page, page_view).outcome == RESTORED
    assert _state(page.parent, xref) == state


def test_a_bad_rewrite_leaves_the_redaction_to_the_checks(monkeypatch):
    # on 2.x the strings cut in the same pass go back with it
    page = stream_doc(QUOTE_SPLIT)[0]
    monkeypatch.setattr(quote_rewrite, "rewrite_quote_operators", _bad_rewrite)
    with pytest.raises(RedactionVerificationError):
        redact_areas(page, [_target(page)])


def test_an_error_while_checking_puts_the_bytes_back():
    doc = stream_doc(QUOTE_TAIL)
    xref = doc[0].get_contents()[0]
    state = _state(doc, xref)
    calls = []

    def view(page):
        calls.append(page.number)
        if len(calls) == 2:
            raise MemoryError("render failed")
        return page_view(page)

    with pytest.raises(MemoryError):
        normalize_quote_operators(doc[0], view)
    assert _state(doc, xref) == state


def test_the_view_given_before_is_the_one_compared():
    page = stream_doc(QUOTE_TAIL)[0]
    xref = page.get_contents()[0]
    state = _state(page.parent, xref)
    result = normalize_quote_operators(page, page_view, before=("other",))
    assert result.outcome == RESTORED
    assert _state(page.parent, xref) == state


# ── streams other pages draw too (review S-6) ────────────────────────────

def test_a_shared_content_stream_is_checked_on_the_other_page():
    doc = _share_contents(stream_doc(QUOTE_TAIL))
    other_before = page_view(doc[1])
    result = normalize_quote_operators(doc[0], page_view)
    assert result.outcome == KEPT and result.other_pages == (1,)
    assert page_view(doc[1]) == other_before


def test_a_change_on_the_other_page_alone_undoes_the_rewrite():
    doc = _share_contents(stream_doc(QUOTE_TAIL))
    xref = doc[0].get_contents()[0]
    state = _state(doc, xref)

    def view(page):
        # page 2 "shows" the bytes of the stream: the rewrite changes them
        return page_view(page) if page.number == 0 else doc.xref_stream(xref)

    result = normalize_quote_operators(doc[0], view)
    assert result.outcome == RESTORED and result.other_pages == (1,)
    assert _state(doc, xref) == state


@pytest.mark.parametrize("draws", [True, False],
                         ids=["draws it", "only lists it"])
def test_a_form_another_page_reaches_is_checked_there(draws):
    """The other page has its own content stream and the same resources:
    it is checked whether it draws the Form or only lists it."""
    doc = form_doc(QUOTE_TAIL)
    first = doc[0]
    forms = _form_xrefs(doc, first)
    resources = doc.xref_get_key(first.xref, "Resources")[1]
    own = doc.xref_stream(first.get_contents()[0]) if draws else b"q Q"
    other = doc.new_page(width=612, height=792)  # first is stale from here
    doc.xref_set_key(other.xref, "Resources", resources)
    doc.xref_set_key(other.xref, "Contents", _indirect_stream(doc, own))
    assert _form_xrefs(doc, doc[1]) == forms
    assert ("SECRET" in doc[1].get_text()) == draws
    before = [page_view(doc[i]) for i in (0, 1)]
    result = normalize_quote_operators(doc[0], page_view)
    assert result.outcome == KEPT and result.other_pages == (1,)
    assert not set(result.streams) & set(doc[1].get_contents())
    assert [page_view(doc[i]) for i in (0, 1)] == before


# With cut_strings a Form too many pages draw is left out and the page's own
# streams go on alone, but they are counted again: other pages may draw them.
@pytest.mark.parametrize("cut_strings", [False, True], ids=["quotes", "cut"])
@pytest.mark.parametrize("extra, outcome", [(MAX_SHARING_PAGES, KEPT),
                                            (MAX_SHARING_PAGES + 1, SHARED)])
def test_beyond_the_limit_of_pages_to_check_nothing_is_rewritten(
        extra, outcome, cut_strings):
    doc = _share_contents(stream_doc(QUOTE_TAIL), pages=extra)
    xref = doc[0].get_contents()[0]
    state = _state(doc, xref)
    result = normalize_quote_operators(doc[0], page_view, cut_strings=cut_strings)
    assert result.outcome == outcome
    assert len(result.other_pages) == extra
    assert (_state(doc, xref) == state) == (outcome == SHARED)


# ── the three paths that redact ──────────────────────────────────────────

def _off(monkeypatch):
    monkeypatch.setattr(redaction, "normalize_quote_operators",
                        lambda page, view, **kwargs: QuoteRewrite(NONE))


def test_the_rewrite_comes_before_the_redaction_annotation(monkeypatch):
    seen = []
    real = redaction.normalize_quote_operators

    def spy(page, view, **kwargs):
        seen.append(len(list(page.annots())))
        return real(page, view, **kwargs)

    monkeypatch.setattr(redaction, "normalize_quote_operators", spy)
    page = stream_doc(QUOTE_TAIL)[0]
    redact_areas(page, [_target(page)])
    assert seen == [0]


def test_normalize_false_skips_the_rewrite(monkeypatch):
    seen = []
    monkeypatch.setattr(redaction, "normalize_quote_operators",
                        lambda *a, **k: seen.append(a))
    page = stream_doc(QUOTE_CLEAN["tj"])[0]
    redact_areas(page, [_target(page)], normalize=False)
    assert seen == []


def _redact_edit(page):
    x0, y0, x1, y1 = _target(page)
    return {"type": "redact", "page": 0, "fill": (0, 0, 0),
            "rect": pymupdf.Rect(x0 - 1, y0 - 1, x1 + 1, y1 + 1)}


@pytest.mark.parametrize("name", sorted(QUOTE_AFFECTED))
def test_the_redact_mode_saves_a_quote_page(name, tmp_path):
    doc = stream_doc(QUOTE_AFFECTED[name])
    result = apply_pending_edits(doc, [_redact_edit(doc[0])])
    path = tmp_path / "saída ç.pdf"
    doc.save(path, garbage=4, deflate=True)
    doc.close()
    verify_saved(str(path), result.redaction_records)
    with pymupdf.open(path) as saved:
        assert "SECRET" not in saved[0].get_text()
    data = path.read_bytes()
    assert "SECRET" not in PdfReader(io.BytesIO(data)).pages[0].extract_text()


def test_without_the_rewrite_the_redact_mode_refuses(monkeypatch):
    _off(monkeypatch)
    doc = stream_doc(QUOTE_SPLIT)
    with pytest.raises(RedactionVerificationError):
        apply_pending_edits(doc, [_redact_edit(doc[0])])


def _span_edit(page, needle, new_text):
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                if span["text"] == needle:
                    bb = span["bbox"]
                    return {"type": "text_edit", "page": 0, "bbox": list(bb),
                            "old_text": needle, "new_text": new_text,
                            "size": max(span["size"], bb[3] - bb[1]),
                            "font_size": span["size"], "color": span["color"],
                            "font": span["font"], "flags": span["flags"],
                            "ascender": span["ascender"],
                            "descender": span["descender"],
                            "origin": list(span["origin"])}
    raise AssertionError(needle)


@pytest.mark.parametrize("off", [False, True], ids=["rewrite", "no rewrite"])
def test_the_text_edit_of_a_quote_line(monkeypatch, off):
    # the edit removes a whole string: without the rewrite only the version
    # with #5152 misplaces text, and is refused
    if off:
        _off(monkeypatch)
    doc = stream_doc(QUOTE_TAIL)
    page = doc[0]
    edit = _span_edit(page, "SECRET", "Public")
    if off and QUOTES_MOVE:
        with pytest.raises(RedactionVerificationError):
            _reinsert_edited_text(pymupdf, doc, page, edit)
        return
    records = []
    _reinsert_edited_text(pymupdf, doc, page, edit, records=records)
    words = page.get_text().split()
    assert "SECRET" not in words
    assert {"Public", "Line1", "Tail"} <= set(words)
    assert records[0].removed == ("SECRET",)


# ── the library alone, for CUT_FROM_MUPDF ────────────────────────────────

@pytest.mark.parametrize("shown", [
    b"[(A SECRET b)] TJ",                  # #5201
    b"80 Tz [(A ) (SECRET) ( b)] TJ",      # the scale of the adjustments
], ids=["part of a string", "scaled adjustments"])
def test_mupdf_still_needs_the_strings_cut(shown):
    """The library alone, without the app. This fails with the first MuPDF
    that no longer moves the text: the cut can then be dropped, once
    requirements.txt admits no 2.x that does (the comment of
    CUT_FROM_MUPDF in app/quote_rewrite.py says what goes)."""
    page = stream_doc(_AT + shown + b" (Next) Tj ET")[0]
    before = _others(page)
    page.add_redact_annot(_target(page), fill=False)
    page.apply_redactions(images=2, graphics=1, text=0)
    after = _others(page)
    assert [c for c, _at in after] == [c for c, _at in before]
    moved = max(abs(a[0] - b[0])
                for (_c, a), (_d, b) in zip(after, before, strict=True))
    version = ".".join(map(str, pymupdf.mupdf_version_tuple))
    if CUTS:
        assert moved > 1, (
            f"MuPDF {version} leaves the text after a removed one in its "
            "place: it no longer needs cut_shown_strings for this case")
    else:
        assert moved < 0.01, (
            f"MuPDF {version} moves the text after a removed one by "
            f"{moved:.2f} pt: CUT_FROM_MUPDF must cover it")
