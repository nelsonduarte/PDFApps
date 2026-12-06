"""app._content_tokens: the strict content-stream tokenizer (R1; the
rewrite of ' and " comes in a later round)."""

import pytest

from app._content_tokens import iter_operations, read_string, tokenize


def _ops(data):
    return [(op.value, [(t.kind, t.value) for t in operands])
            for op, operands in iter_operations(data)]


def test_tokens_keep_their_kind_value_and_span():
    data = b"/F1 12 Tf [(a) -20 <4142>] TJ % note\n1 0 0 1 .5 -3. cm"
    tokens = tokenize(data)
    assert [(t.kind, t.value) for t in tokens] == [
        ("name", b"F1"), ("number", b"12"), ("keyword", b"Tf"),
        ("array_open", b"["), ("string", b"a"), ("number", b"-20"),
        ("hexstring", b"AB"), ("array_close", b"]"), ("keyword", b"TJ"),
        ("comment", b"% note"), ("number", b"1"), ("number", b"0"),
        ("number", b"0"), ("number", b"1"), ("number", b".5"),
        ("number", b"-3."), ("keyword", b"cm")]
    for t in tokens:
        if t.kind in ("number", "keyword", "comment"):
            assert data[t.start:t.end] == t.value
    string = tokens[4]
    assert data[string.start:string.end] == b"(a)"


@pytest.mark.parametrize("raw, value", [
    (rb"(a\nb\rc\td\be\ff)", b"a\nb\rc\td\be\ff"),
    (rb"(\(\)\\)", b"()\\"),
    (rb"(\101\7\0123)", b"A\x07\n3"),
    (rb"(\q)", b"q"),
    (b"(a\\\nb)", b"ab"),
    (b"(a\\\r\nb)", b"ab"),
    (b"(a\\\rb)", b"ab"),
    (b"(a(b(c))d)", b"a(b(c))d"),
    (b"(it's)", b"it's"),
    (b"<48 65 6C6C 6F>", b"Hello"),
    (b"<414>", b"A@"),
    (b"<>", b""),
])
def test_read_string(raw, value):
    assert read_string(raw + b" Tj", 0) == (value, len(raw))


@pytest.mark.parametrize("raw", [b"(abc", b"(a(b)", b"<4G>", b"<<", b"abc"])
def test_read_string_refuses(raw):
    with pytest.raises(ValueError):
        read_string(raw, 0)


def test_name_escapes():
    assert tokenize(b"/A#20B /C#23")[0].value == b"A B"
    assert tokenize(b"/A#20B /C#23")[1].value == b"C#"


def test_apostrophe_inside_a_string_is_not_an_operator():
    assert _ops(b"BT (it's) Tj (x) ' ET") == [
        (b"BT", []), (b"Tj", [("string", b"it's")]),
        (b"'", [("string", b"x")]), (b"ET", [])]


def test_quote_operators_with_their_operands():
    assert _ops(b'1 2 (s) " (t) \'') == [
        (b'"', [("number", b"1"), ("number", b"2"), ("string", b"s")]),
        (b"'", [("string", b"t")])]


def test_array_and_dictionary_are_one_operand_each():
    ops = _ops(b"[(a) [1 2] (b)] TJ /Span <</ActualText (x) /K [1]>> BDC EMC")
    assert ops == [(b"TJ", [("array_open", b"[")]),
                   (b"BDC", [("name", b"Span"), ("dict_open", b"<<")]),
                   (b"EMC", [])]


def test_true_false_null_are_operands():
    assert _ops(b"true false null d0") == [
        (b"d0", [("keyword", b"true"), ("keyword", b"false"),
                 ("keyword", b"null")])]


def test_comments_are_not_operands():
    assert _ops(b"(a) % (b) '\nTj") == [(b"Tj", [("string", b"a")])]


@pytest.mark.parametrize("data", [
    b"q 1 0 0 1 0 0 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \x80 EI Q",
    b"(a)) Tj",
    b"[(a) TJ",
    b"(a)] TJ",
    b"<</A 1 Tf",
    b"1 0 0 1 0 0 cm >> q",
    b"{ 1 }",
    b"(unterminated Tj",
])
def test_tokenize_refuses_what_it_cannot_be_sure_of(data):
    with pytest.raises(ValueError):
        tokenize(data)


def test_quote_with_its_operands_in_the_previous_stream_is_refused():
    # /Contents [first second]: PDF may split an operation between streams
    first, second = b"BT /F1 12 Tf 72 700 Td (SECRET)", b"' ET"
    with pytest.raises(ValueError):
        list(iter_operations(first))
    with pytest.raises(ValueError):
        list(iter_operations(second))
    with pytest.raises(ValueError):
        list(iter_operations(b'1 (s) " ET'))


def test_a_clean_stream_yields_every_operation():
    data = b"q BT /F1 12 Tf 72 700 Td 20 TL (Line1) Tj (it's) ' ET Q"
    assert [op for op, _ in _ops(data)] == [b"q", b"BT", b"Tf", b"Td", b"TL",
                                            b"Tj", b"'", b"ET", b"Q"]
