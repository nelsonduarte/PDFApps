"""The strings cut into one per character code before a redaction (#5201).

``cut_shown_strings`` on bytes, then whole pages through
``normalize_quote_operators(cut_strings=True)`` and ``redact_areas``. The
pages must pass on both versions requirements.txt admits: ``redact_areas``
only cuts from ``CUT_FROM_MUPDF`` on, and PyMuPDF 1.28.2 needs no cut.

tests/test_quote_rewrite.py has the rest of the rewrite, and the test that
fails once the library no longer needs the strings cut.
"""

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
    QUOTE_CLEAN,
    QUOTE_SPLIT,
    form_doc,
    searchable_bytes,
    set_resource,
    split_stream_doc,
    stream_doc,
)

from app import redaction
from app.form_xobjects import _form_xrefs
from app.quote_rewrite import (
    KEPT,
    MAX_SHARING_PAGES,
    NONE,
    SHARED,
    cut_shown_strings,
    normalize_quote_operators,
)
from app.redaction import page_view, redact_areas

# ── the bytes ────────────────────────────────────────────────────────────

_SIZES = {b"F1": 1, b"F2": 2}  # F3 is a font whose code length is unknown


def _cut(data, state=None):
    return cut_shown_strings(data, _SIZES, state or [(None, False)])


@pytest.mark.parametrize("data, new", [
    (b"/F1 9 Tf (abc) Tj ET", b"/F1 9 Tf  [<61> <62> <63>] TJ  ET"),
    (b"/F1 9 Tf <6162> Tj", b"/F1 9 Tf  [<61> <62>] TJ "),
    (b"/F1 9 Tf (\\)a) Tj", b"/F1 9 Tf  [<29> <61>] TJ "),
    (b"/F1 9 Tf [(ab) -20.5 (c)] TJ", b"/F1 9 Tf  [<61> <62> -20.5 <63>] TJ "),
    (b"/F1 9 Tf [(ab) % (cd)\n3(e)]TJ", b"/F1 9 Tf  [<61> <62> 3 <65>] TJ "),
    # two bytes per code, and a last code cut short
    (b"/F2 9 Tf <00410042> Tj", b"/F2 9 Tf  [<0041> <0042>] TJ "),
    (b"/F2 9 Tf <004100> Tj", b"/F2 9 Tf  [<0041> <00>] TJ "),
    # under a horizontal scale, a TJ per code
    (b"/F1 9 Tf 80 Tz (ab) Tj", b"/F1 9 Tf 80 Tz  [<61>] TJ [ <62>] TJ [] TJ "),
    (b"/F1 9 Tf 80 Tz [(a) -20 (b)] TJ",
     b"/F1 9 Tf 80 Tz  [<61>] TJ [ -20 <62>] TJ [] TJ "),
    (b"80 Tz /F1 9 Tf (ab) Tj", b"80 Tz /F1 9 Tf  [<61>] TJ [ <62>] TJ [] TJ "),
    (b"/F1 9 Tf 100.0 Tz (ab) Tj", b"/F1 9 Tf 100.0 Tz  [<61> <62>] TJ "),
    (b"/F1 9 Tf 80 Tz 100 Tz (ab) Tj", b"/F1 9 Tf 80 Tz 100 Tz  [<61> <62>] TJ "),
    # q and Q keep the font and the scale; a Q too many is ignored
    (b"/F1 9 Tf q /F3 9 Tf 80 Tz (ab) Tj Q (cd) Tj",
     b"/F1 9 Tf q /F3 9 Tf 80 Tz (ab) Tj Q  [<63> <64>] TJ "),
    (b"Q /F1 9 Tf (ab) Tj", b"Q /F1 9 Tf  [<61> <62>] TJ "),
], ids=["Tj", "hex", "escape", "TJ", "comment", "two bytes", "odd bytes", "Tz",
        "Tz with TJ", "Tz before Tf", "Tz 100", "Tz back to 100", "q Q",
        "Q alone"])
def test_each_character_code_becomes_a_string(data, new):
    assert _cut(data) == new
    assert _cut(new) == new, "a second pass changes nothing"


@pytest.mark.parametrize("data", [
    b"/F1 9 Tf (a) Tj [(a) -20 (b)] TJ () Tj [] TJ",  # one code at a time
    b"/F2 9 Tf <0041> Tj",
    b"/F1 9 Tf 80 Tz (a) Tj",
    b"/F3 9 Tf (abc) Tj",                             # a font not in sizes
    b"(abc) Tj",                                      # no font yet
    b"/F1 9 Tf (ab) ' 1 2 (cd) \"",                   # rewritten before
    b"/F1 9 Tf q Q 1 0 0 1 72 72 Tm",
])
def test_strings_the_library_removes_well_are_left_whole(data):
    assert _cut(data) == data


def test_the_font_and_the_scale_run_on_into_the_next_stream():
    state = [(None, False)]
    assert _cut(b"q /F1 9 Tf 80 Tz", state) == b"q /F1 9 Tf 80 Tz"
    assert _cut(b"(ab) Tj", state) == b" [<61>] TJ [ <62>] TJ [] TJ "


@pytest.mark.parametrize("data", [INLINE_IMAGE + b"/F1 9 Tf (ab) Tj",
                                  b"/F1 9 Tf (w) Tz (ab) Tj"])
def test_the_cut_raises_where_it_is_not_sure(data):
    with pytest.raises(ValueError):
        _cut(data)


# ── whole pages ──────────────────────────────────────────────────────────

def _cid_doc(text):
    """A page with ``text`` in one string of a font of two-byte codes."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    writer = pymupdf.TextWriter(page.rect)
    writer.append((72, 92), text, font=pymupdf.Font("helv"), fontsize=12)
    writer.write_text(page)
    assert [(f[2], f[5]) for f in page.get_fonts()] == [("Type0", "Identity-H")]
    return doc


def _letterhead_doc(own, pages=MAX_SHARING_PAGES + 2):
    """``pages`` pages that draw one Form and then ``own``, each page from
    a content stream of its own."""
    doc = form_doc(HEAD + b"72 750 Td (The letterhead) Tj ET")
    first = doc[0]
    # not insert_font: it sees the Form's /helv and adds nothing to the page
    set_resource(doc, first, "Font", f"<</helv {first.get_fonts()[0][0]} 0 R>>")
    resources = doc.xref_get_key(first.xref, "Resources")[1]
    contents = b"\n".join([*map(doc.xref_stream, first.get_contents()), own])
    for _ in range(pages - 1):
        doc.new_page(width=612, height=792)
    for page in doc:
        doc.xref_set_key(page.xref, "Resources", resources)
        doc.xref_set_key(page.xref, "Contents", _indirect_stream(doc, contents))
    return doc


def _same_font_name_doc():
    """A page and a Form over it that both call their font ``/F0``: two bytes
    per code in the page, one in the Form."""
    def rename_font(doc, page):
        set_resource(doc, page, "Font", f"<</F0 {page.get_fonts()[0][0]} 0 R>>")

    # SECRET starts at an odd byte: in pairs, its S would go with the space
    form = stream_doc(b"BT /F0 12 Tf 72 600 Td [(My SECRET b)] TJ (Next) Tj ET",
                      prepare=rename_font)
    doc = _cid_doc("Body")
    page = doc[0]
    page.show_pdf_page(page.rect, form, 0)
    assert [(f[2], f[4]) for f in page.get_fonts(full=True)] == [
        ("Type0", "F0"), ("Type1", "F0")]
    return doc


# SECRET is a part of what one operator shows, and "Next" follows it on the
# line. The library alone moves it on 2.x in all but "Tj".
_PARTIAL = {
    "Tj": lambda: stream_doc(_AT + b"(A SECRET b) Tj (Next) Tj ET"),
    # from a Tj, #5201 needs exactly one character removed
    "Tj, one character": lambda: stream_doc(_AT + b"(A X b) Tj (Next) Tj ET"),
    "two bytes per code": lambda: _cid_doc("A SECRET b"),
    "TJ": lambda: stream_doc(_AT + b"[(A SECRET b)] TJ (Next) Tj ET"),
    "TJ with kerning": lambda: stream_doc(
        _AT + b"[(A SE) -40 (CR) 15 (ET b)] TJ (Next) Tj ET"),
    "spacing": lambda: stream_doc(
        _AT + b"1 Tc 5 Tw [(A SECRET b)] TJ (Next) Tj ET"),
    "scale": lambda: stream_doc(_AT + b"80 Tz [(A SECRET b)] TJ (Next) Tj ET"),
    "scale before the font": lambda: stream_doc(
        b"BT 80 Tz /helv 12 Tf 72 700 Td [(A SECRET b)] TJ (Next) Tj ET"),
    "scale, whole string": lambda: stream_doc(
        _AT + b"150 Tz [(A ) (SECRET) ( b)] TJ (Next) Tj ET"),
    "font in the stream before": lambda: split_stream_doc(
        b"BT /helv 12 Tf 80 Tz 72 700 Td", b"[(A SECRET b)] TJ (Next) Tj ET"),
    "form": lambda: form_doc(_AT + b"[(A SECRET b)] TJ (Next) Tj ET", depth=2),
    "form with the page's font name": _same_font_name_doc,
    "quote after it": lambda: stream_doc(QUOTE_SPLIT),
    "quote, one character": lambda: stream_doc(
        _AT + b"20 TL (Line1) Tj (A X b) ' (Next) Tj ET"),
    "letterhead": lambda: _letterhead_doc(_AT + b"[(A SECRET b)] TJ (Next) Tj ET"),
}


def _word(name):
    return "X" if name.endswith("one character") else "SECRET"


@pytest.mark.parametrize("name", sorted(_PARTIAL))
def test_a_word_inside_a_string_is_removed_and_the_rest_stays(name):
    page = _PARTIAL[name]()[0]
    word = _word(name)
    before = _others(page, word)
    assert len(before) >= 2
    record = redact_areas(page, [_target(page, word)])
    if len(word) >= redaction.MIN_HIDDEN_RUN:  # shorter runs are not kept
        assert record.removed == (word,)
    after = _others(page, word)
    assert [c for c, _at in after] == [c for c, _at in before]
    for (_c, at), (_d, was) in zip(after, before, strict=True):
        assert at == pytest.approx(was, abs=0.01)


@pytest.mark.parametrize("name", sorted(_PARTIAL))
def test_the_cut_shows_the_same(name):
    page = _PARTIAL[name]()[0]
    before = page_view(page)
    result = normalize_quote_operators(page, page_view, cut_strings=True)
    assert result.outcome == KEPT
    assert result.operators == (1 if name.startswith("quote") else 0)
    assert page_view(page) == before
    again = normalize_quote_operators(page, page_view, cut_strings=True)
    assert again.outcome == (SHARED if name == "letterhead" else NONE)


@pytest.mark.parametrize("scale", [b"", b"80 Tz "], ids=["one_TJ", "TJ_per_code"])
def test_a_word_only_cut_is_still_found_in_the_file(scale):
    """What the redaction tests rest on: cut and not removed is there."""
    doc = stream_doc(_AT + scale + b"(SECRET) Tj ET")
    result = normalize_quote_operators(doc[0], page_view, cut_strings=True)
    assert result.outcome == KEPT
    data = doc.tobytes(garbage=4, deflate=False)
    assert b"SECRET" not in data, "it is in no stream in one piece"
    assert b"SECRET" in searchable_bytes(data)


def test_a_letterhead_many_pages_draw_does_not_leave_the_page_uncut():
    doc = _letterhead_doc(_AT + b"(A SECRET b) Tj ET")
    page = doc[0]
    states = [(x, _state(doc, x)) for x in sorted(_form_xrefs(doc, page))]
    result = normalize_quote_operators(page, page_view, cut_strings=True)
    assert result.outcome == KEPT and result.other_pages == ()
    assert result.streams == tuple(page.get_contents())
    assert [(x, _state(doc, x)) for x, _old in states] == states
    # nothing of its own to cut: the Form is left, and the outcome says so
    page = _letterhead_doc(b"")[0]
    result = normalize_quote_operators(page, page_view, cut_strings=True)
    assert result.outcome == SHARED
    assert len(result.other_pages) == MAX_SHARING_PAGES + 1


@pytest.mark.parametrize("others, form_cut", [(MAX_SHARING_PAGES, True),
                                              (MAX_SHARING_PAGES + 1, False)])
def test_a_letterhead_is_cut_up_to_the_limit_of_pages_to_check(others, form_cut):
    doc = _letterhead_doc(_AT + b"(A SECRET b) Tj ET", pages=others + 1)
    page = doc[0]
    result = normalize_quote_operators(page, page_view, cut_strings=True)
    assert result.outcome == KEPT
    assert result.other_pages == (tuple(range(1, others + 1)) if form_cut else ())
    assert bool(_form_xrefs(doc, page) & set(result.streams)) == form_cut


def test_vertical_text_is_cut_too():
    """Not a row of _PARTIAL: search_for does not find the word when it is
    vertical."""
    doc = _cid_doc("A SECRET b")
    doc.xref_set_key(doc[0].get_fonts()[0][0], "Encoding", "/Identity-V")
    page = doc[0]
    before = page_view(page)
    result = normalize_quote_operators(page, page_view, cut_strings=True)
    assert result.outcome == KEPT
    assert page_view(page) == before


def test_a_font_of_mixed_code_lengths_is_left_whole():
    doc = _cid_doc("A SECRET b")
    page = doc[0]
    font = page.get_fonts()[0][0]
    doc.xref_set_key(font, "Encoding", "/GBK-EUC-H")
    state = [_state(doc, x) for x in page.get_contents()]
    result = normalize_quote_operators(doc[0], page_view, cut_strings=True)
    assert result.outcome == NONE
    assert [_state(doc, x) for x in page.get_contents()] == state


@pytest.mark.parametrize("version, cuts, outcome", [
    ((1, 28, 2), False, NONE), ((1, 28, 4), False, NONE),
    ((1, 28, 5), True, KEPT), ((1, 28, 7), True, KEPT), ((1, 29, 0), True, KEPT)])
def test_the_strings_are_cut_from_mupdf_1_28_5_on(monkeypatch, version, cuts,
                                                  outcome):
    seen = []
    real = redaction.normalize_quote_operators

    def spy(page, view, **kwargs):
        result = real(page, view, **kwargs)
        seen.append((kwargs["cut_strings"], result.outcome))
        return result

    monkeypatch.setattr(redaction, "normalize_quote_operators", spy)
    monkeypatch.setattr(pymupdf, "mupdf_version_tuple", version)
    # each string leaves or stays whole, so either way the page passes
    page = stream_doc(QUOTE_CLEAN["tj"])[0]
    redact_areas(page, [_target(page)])
    assert seen == [(cuts, outcome)]
