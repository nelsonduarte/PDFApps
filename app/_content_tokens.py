"""PDFApps – _content_tokens: a strict tokenizer for PDF content streams.

Standard library only (no ``pymupdf``, no Qt, no ``app`` module). It reads
literal strings with their escapes and nested parentheses, hexadecimal
strings, names with ``#xx`` escapes, numbers, arrays, dictionaries, comments
and operators, and keeps the byte span of every token so a later rewrite can
splice the stream without re-serialising it.

It is strict on purpose: at the first construct it cannot be sure of, it
raises ``ValueError`` and the caller must not touch the stream. That covers
an inline image (``BI ... ID <binary> EI``: the end of the binary data is a
guess), unbalanced parentheses, brackets or dictionary markers, an
unterminated string, a stray ``{``, ``}`` or ``>``, and, in
:func:`iter_operations`, operands left over at the end of a stream or an
operator short of operands (PDF lets a page split its content between
streams at any token boundary, so either means the operation is not whole
in this stream).
"""

import re
from typing import NamedTuple

__all__ = ["Token", "iter_operations", "read_string", "tokenize"]

_WHITESPACE = b"\x00\t\n\x0c\r "
# A run of regular characters: a number or a keyword.
_REGULAR = re.compile(rb"[^\x00\t\n\x0c\r ()<>\[\]{}/%]+")
_SPACE = re.compile(rb"[\x00\t\n\x0c\r ]+")
_COMMENT = re.compile(rb"%[^\r\n]*")
_NUMBER = re.compile(rb"[+-]?(\d+\.?\d*|\.\d+)\Z")
_HEX = re.compile(rb"<([0-9A-Fa-f\x00\t\n\x0c\r ]*)>")
_NAME_ESCAPE = re.compile(rb"#([0-9A-Fa-f]{2})")
_ESCAPES = {ord("n"): b"\n", ord("r"): b"\r", ord("t"): b"\t", ord("b"): b"\b",
            ord("f"): b"\f", ord("("): b"(", ord(")"): b")", ord("\\"): b"\\"}
_OPERAND_KEYWORDS = frozenset((b"true", b"false", b"null"))
# Inline images: their binary data cannot be delimited with certainty.
_INLINE_IMAGE = frozenset((b"BI", b"ID", b"EI"))
# Operands each quote operator takes (ISO 32000-1, Table 109).
_ARITY = {b"'": 1, b'"': 3}


class Token(NamedTuple):
    """``kind`` is one of: number, name, string, hexstring, keyword,
    array_open, array_close, dict_open, dict_close, comment. ``value`` is the
    decoded bytes for strings and names, the raw bytes otherwise."""

    kind: str
    start: int
    end: int
    value: bytes


def read_string(data, pos):
    """Read the string object starting at ``data[pos]`` (``(`` or ``<``).

    Returns ``(value, end)`` with the decoded bytes and the offset just past
    the string. Raises ``ValueError`` if it is not a string or does not end.
    """
    if data[pos:pos + 1] == b"(":
        return _read_literal(data, pos)
    if data[pos:pos + 1] == b"<" and data[pos + 1:pos + 2] != b"<":
        match = _HEX.match(data, pos)
        if match is None:
            raise ValueError(f"bad hexadecimal string at {pos}")
        digits = bytes(c for c in match.group(1) if c not in _WHITESPACE)
        if len(digits) % 2:
            digits += b"0"
        return bytes.fromhex(digits.decode("ascii")), match.end()
    raise ValueError(f"no string at {pos}")


def _read_literal(data, pos):
    out = bytearray()
    depth = 1
    i = pos + 1
    n = len(data)
    while i < n:
        c = data[i]
        if c == 0x5C:  # backslash
            i += 1
            if i >= n:
                break
            e = data[i]
            if e in _ESCAPES:
                out += _ESCAPES[e]
                i += 1
            elif 0x30 <= e <= 0x37:
                j = i
                while j < n and j < i + 3 and 0x30 <= data[j] <= 0x37:
                    j += 1
                out.append(int(data[i:j], 8) & 0xFF)
                i = j
            elif e == 0x0D:  # line continuation, \r or \r\n
                i += 2 if data[i + 1:i + 2] == b"\n" else 1
            elif e == 0x0A:
                i += 1
            else:  # an unknown escape: the backslash is ignored
                out.append(e)
                i += 1
            continue
        if c == 0x28:
            depth += 1
        elif c == 0x29:
            depth -= 1
            if depth == 0:
                return bytes(out), i + 1
        out.append(c)
        i += 1
    raise ValueError(f"unterminated literal string at {pos}")


# ── one reader per first byte ────────────────────────────────────────────
# Each takes (data, pos, stack), where ``stack`` holds the open ``[`` and
# ``<<``, and returns (token, end).

def _read_comment(data, pos, stack):
    end = _COMMENT.match(data, pos).end()  # to the end of the line
    return Token("comment", pos, end, data[pos:end]), end


def _read_string_token(data, pos, stack):
    value, end = _read_literal(data, pos)
    return Token("string", pos, end, value), end


def _read_angle(data, pos, stack):
    if data[pos + 1:pos + 2] == b"<":
        stack.append(b"<<")
        return Token("dict_open", pos, pos + 2, b"<<"), pos + 2
    value, end = read_string(data, pos)
    return Token("hexstring", pos, end, value), end


def _read_dict_close(data, pos, stack):
    if data[pos + 1:pos + 2] != b">" or not stack or stack[-1] != b"<<":
        raise ValueError(f"unbalanced '>' at {pos}")
    stack.pop()
    return Token("dict_close", pos, pos + 2, b">>"), pos + 2


def _read_array_open(data, pos, stack):
    stack.append(b"[")
    return Token("array_open", pos, pos + 1, b"["), pos + 1


def _read_array_close(data, pos, stack):
    if not stack or stack[-1] != b"[":
        raise ValueError(f"unbalanced ']' at {pos}")
    stack.pop()
    return Token("array_close", pos, pos + 1, b"]"), pos + 1


def _refuse_close_paren(data, pos, stack):
    raise ValueError(f"unbalanced ')' at {pos}")


def _refuse_brace(data, pos, stack):
    raise ValueError(f"'{{' or '}}' in a content stream at {pos}")


def _unescape_name(match):
    return bytes((int(match.group(1), 16),))


def _read_name(data, pos, stack):
    match = _REGULAR.match(data, pos + 1)
    end = match.end() if match else pos + 1
    name = _NAME_ESCAPE.sub(_unescape_name, data[pos + 1:end])
    return Token("name", pos, end, name), end


def _read_word(data, pos, stack):
    """A number or a keyword: every byte no other reader takes is regular."""
    match = _REGULAR.match(data, pos)
    word = match.group()
    end = match.end()
    if _NUMBER.match(word):
        return Token("number", pos, end, word), end
    if word in _INLINE_IMAGE:
        raise ValueError(f"inline image at {pos}")
    return Token("keyword", pos, end, word), end


_READERS = {
    0x25: _read_comment,        # %
    0x28: _read_string_token,   # (
    0x29: _refuse_close_paren,  # )
    0x2F: _read_name,           # /
    0x3C: _read_angle,          # <
    0x3E: _read_dict_close,     # >
    0x5B: _read_array_open,     # [
    0x5D: _read_array_close,    # ]
    0x7B: _refuse_brace,        # {
    0x7D: _refuse_brace,        # }
}


def tokenize(data):
    """Every token of ``data`` (bytes), in order, comments included.

    Raises ``ValueError`` on an inline image and on anything malformed.
    """
    data = bytes(data)
    tokens = []
    stack = []
    pos = 0
    n = len(data)
    while pos < n:
        if data[pos] in _WHITESPACE:
            pos = _SPACE.match(data, pos).end()
            continue
        token, pos = _READERS.get(data[pos], _read_word)(data, pos, stack)
        tokens.append(token)
    if stack:
        raise ValueError(f"unclosed {stack[-1]!r}")
    return tokens


def iter_operations(data):
    """Yield ``(operator_token, operand_tokens)`` for each operation.

    An array or a dictionary counts as one operand; its first token stands
    for it in ``operand_tokens`` and the whole span runs from that token's
    start to the matching close. Raises ``ValueError`` where the stream
    cannot be trusted to hold whole operations: a quote operator short of
    its operands, or operands left at the end.
    """
    tokens = tokenize(data)
    operands = []
    depth = 0
    for tok in tokens:
        if tok.kind == "comment":
            continue
        if depth:
            if tok.kind in ("array_open", "dict_open"):
                depth += 1
            elif tok.kind in ("array_close", "dict_close"):
                depth -= 1
            continue
        if tok.kind in ("array_open", "dict_open"):
            depth = 1
            operands.append(tok)
            continue
        if tok.kind == "keyword" and tok.value not in _OPERAND_KEYWORDS:
            need = _ARITY.get(tok.value)
            if need is not None and len(operands) < need:
                raise ValueError(f"{tok.value.decode('latin-1')!r} without its "
                                 f"operands at {tok.start}")
            yield tok, operands
            operands = []
            continue
        operands.append(tok)
    if operands:
        raise ValueError("operands without an operator at the end")
