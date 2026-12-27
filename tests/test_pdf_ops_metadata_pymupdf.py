"""write_metadata_pymupdf: the Info and the language of a PDF that PyMuPDF
saves.

The originals are those of ``test_pdf_ops_metadata``. Every result is saved
as the tools do, by ``atomic_pdf_write`` with ``garbage`` 4, and read back
twice: with pypdf, which did not write it and tells the bytes and the digits,
and with PyMuPDF, which must not have to repair it.
"""

import pymupdf
import pytest
import test_pdf_ops_metadata as with_pypdf
from pypdf import PdfReader
from pypdf.generic import (
    BooleanObject,
    ByteStringObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
    is_null_or_none,
)
from test_pdf_ops_metadata import (
    FULL,
    NOW,
    SAVED,
    _hex,
    _pdf,
    _read_back,
    each_name,
    kept_of,
    named,
)

from app.pdf_io import atomic_pdf_write
from app.pdf_ops.metadata import (
    part_of_document,
    read_metadata,
    whole_document,
    write_metadata_pymupdf,
)

original = with_pypdf.original
SAVED_BYTES = SAVED[1].encode()
# In every file MuPDF saves, before the first object.
HEADER = b"% Written by MuPDF"


def _exactly(value):
    """The type of ``value`` and what the file says, undecoded."""
    if isinstance(value, (TextStringObject, ByteStringObject)):
        return "text", value.original_bytes
    if isinstance(value, NameObject):
        return "name", str(value)
    if isinstance(value, BooleanObject):
        return "boolean", value.value
    return {NumberObject: "integer", FloatObject: "real"}[type(value)], value


def _save(doc, output, path):
    """Write ``output`` to ``doc``, save it, and give the Info and the
    language pypdf finds, and what PyMuPDF does."""
    write_metadata_pymupdf(doc, output)
    atomic_pdf_write(doc, str(path),
                     save_opts={"garbage": 4, "deflate": True})
    result = _read_back(path)
    assert result.raw.count(b"MuPDF") == result.raw.count(HEADER) == 1
    with PdfReader(path, strict=True) as reader:
        info = reader.trailer["/Info"]
        lang = reader.root_object.get("/Lang")
        return ({key: _exactly(info[key]) for key in info},
                None if is_null_or_none(lang) else _exactly(lang), result)


@pytest.fixture
def save(tmp_path):
    """Write the metadata of ``reader`` to a new document, as N-up does."""
    def run(reader):
        with pymupdf.open() as doc:
            doc.new_page()
            return _save(doc, whole_document(read_metadata(reader), now=NOW),
                         tmp_path / "resultado ç.pdf")

    return run


# ── every kind of value ──────────────────────────────────────────────────

def test_every_value_keeps_its_type_and_what_it_says(original, save):
    info, lang, result = save(original(FULL, catalog=b"/Lang(pt-PT)"))
    assert info == {
        "/Title": ("text", b"Annual report"), "/Author": ("text", b"Ana"),
        "/Subject": ("text", b"Accounts"), "/Keywords": ("text", b"a, b"),
        "/Creator": ("text", b"Writer"), "/Producer": ("text", b"LibreOffice"),
        "/CreationDate": ("text", b"D:20200102030405Z"),
        "/ModDate": ("text", SAVED_BYTES),
        "/Trapped": ("name", "/False"), "/Department": ("text", b"Finance"),
        "/Kind": ("name", "/Draft"), "/Version": ("integer", 7),
        "/Weight": ("real", 1234567.9),
        "/Approved": ("boolean", True), "/Archived": ("boolean", False),
    }
    assert lang == ("text", b"pt-PT")
    assert result.info["Title"] == ("string", "Annual report")
    assert result.lang == ("string", "pt-PT")


@pytest.fixture
def save_number(original, save):
    """Save an Info with ``digits`` between two texts, and give what became
    of them: None if they are not there."""
    def run(digits):
        info, _lang, _result = save(original(
            b"/First(1)/Number " + digits + b"/Last(2)"))
        number = info.pop("/Number", None)
        assert info == {"/First": ("text", b"1"), "/Last": ("text", b"2"),
                        "/ModDate": ("text", SAVED_BYTES)}
        return number

    return run


@pytest.mark.parametrize("digits", [
    b"0", b"-3", b"2147483648", b"9007199254740993",
    b"9223372036854775807", b"-9223372036854775808"])
def test_an_integer_of_64_bits_stays_the_same(save_number, digits):
    assert save_number(digits) == ("integer", int(digits))


@pytest.mark.parametrize("digits", [
    b"0.0", b"7.0", b"-0.5", b"3.14159265358979", b"16777217.25",
    b"0.000000001234", b"4294967295.5", b"-4294967295.5",
    b"0." + b"0" * 37 + b"12", b"-0." + b"0" * 37 + b"12"])
def test_a_real_is_rounded_to_single_precision(save_number, digits):
    _kind, number = save_number(digits)         # 7.0 is saved as 7
    assert number == pytest.approx(float(digits), rel=2e-7, abs=0)


@pytest.mark.parametrize("digits", [
    b"9223372036854775808", b"-9223372036854775809", b"1" * 40,
    b"4294967296.0", b"-4294967296.0", b"99999999999999.5",
    b"1" + b"0" * 40 + b".0",
    b"0." + b"0" * 37 + b"11", b"-0." + b"0" * 37 + b"11",
    b"." + b"0" * 45 + b"1"])
def test_a_number_out_of_the_range_of_mupdf_is_left_out(save_number, digits):
    assert save_number(digits) is None


# ── texts and names of an untrusted original ─────────────────────────────

@pytest.mark.parametrize("data", [
    b")/Evil(x)", b"x)>>endobj 1 0 obj<</Evil(x)", b"(", b")", b"((x)",
    b"\\", b"x\\", b"\\)/Evil(x)", b"\\051/Evil(x)", b">>", b"<</Evil 1>>",
    b"%", b"a\rb\nc\r\nd", b"\x00", b"\t\b\f\x7f", b" ", b"null", b"none",
    b"/Evil", b"7", b"1 0 R", b"stream\nendstream", b"fitz: replace me!",
], ids=repr)
def test_a_hostile_text_is_only_a_text(original, save, data):
    info, lang, _result = save(original(
        b"/Title" + _hex(data) + b"/Own" + _hex(data),
        catalog=b"/Lang" + _hex(data)))
    assert info == {"/Title": ("text", data), "/Own": ("text", data),
                    "/ModDate": ("text", SAVED_BYTES)}
    assert lang == ("text", data)


@pytest.mark.parametrize("value, exactly", [
    (b"(text)", ("text", b"text")), (b"/Name", ("name", "/Name")),
    (b" 1234567.891", ("real", 1234567.9)), (b" true", ("boolean", True))],
    ids=["text", "name", "number", "boolean"])
@pytest.mark.parametrize("written, name", [
    (b"/My#20key", "/My key"), (b"/A#2FB", "/A/B"),
    (b"/#28x#29", "/(x)"), (b"/#3E#3E", "/>>"), (b"/#5B#5D#7B#7D#25", "/[]{}%"),
    (b"/Vers#C3#A3o#E2#82#AC", "/Versão€"),
    (b"/#25own#25", "/%own%"), (b"/a.b-c_d", "/a.b-c_d"),
    (b"/" + b"x" * 120, "/" + "x" * 120)],
    ids=["space", "slash", "parentheses", "angle brackets", "brackets",
         "beyond ASCII", "percent", "regular", "long"])
def test_an_unusual_key_stays_the_same_with_any_value(
        original, save, written, name, value, exactly):
    info, _lang, _result = save(original(
        b"/First(1)" + written + value + b"/Last(2)"))
    assert info == {"/First": ("text", b"1"), name: exactly,
                    "/Last": ("text", b"2"), "/ModDate": ("text", SAVED_BYTES)}


def test_an_unusual_name_stays_the_same_as_a_value(original, save):
    info, _lang, _result = save(original(
        b"/Own/#29#3E#3E#2FEvil#20#C3#A9/Last(2)"))
    assert info["/Own"] == ("name", "/)>>/Evil é")
    assert info["/Last"] == ("text", b"2")


@each_name
def test_a_name_comes_out_with_its_own_text_or_not_at_all(
        original, save, name, text):
    _info, _lang, result = save(original(named(name)))
    assert result.info == {**kept_of(text), "ModDate": SAVED}


@pytest.mark.parametrize("data", [
    "Relatório".encode("latin-1"),
    b"\xfe\xff" + "Relatório €, Отчёт 報告 😀".encode("utf-16-be"),
    b"\xff\xfe" + "Relatório €".encode("utf-16-le"),
    b"\xef\xbb\xbf" + "Relatório".encode(),
    b"\x7f\x81\x9f",
    b"\xfe\xff\x00A\xd8",
    bytes(range(256)),
    b"",
], ids=["PDFDocEncoding", "UTF-16", "UTF-16 little-endian", "UTF-8",
        "unassigned bytes", "broken UTF-16", "every byte", "empty"])
def test_a_text_keeps_its_bytes_in_any_encoding(original, save, data):
    info, lang, _result = save(original(
        b"/Title" + _hex(data) + b"/Own" + _hex(data),
        catalog=b"/Lang" + _hex(data)))
    assert info["/Title"] == info["/Own"] == lang == ("text", data)


def test_accents_and_other_scripts_read_the_same_in_pymupdf(original, save):
    text = "Relatório €, Отчёт 報告 😀"
    data = _hex(b"\xfe\xff" + text.encode("utf-16-be"))
    _info, _lang, result = save(original(b"/Title" + data + b"/Own" + data))
    assert result.info["Title"] == result.info["Own"] == ("string", text)


# ── nothing but what it is given ─────────────────────────────────────────

def test_pymupdf_does_name_itself_in_a_new_document(tmp_path):
    """What the tests here guard against: MuPDF in each result of theirs is
    only its header."""
    with pymupdf.open() as doc:
        doc.new_page()
        raw = doc.tobytes(garbage=4)
    assert raw.count(HEADER) == 1
    assert b"/Producer(MuPDF" in raw


@pytest.mark.parametrize("info", [None, b"", b"[1 2]"],
                         ids=["no Info", "empty Info", "damaged Info"])
def test_an_original_without_info_gives_only_the_date(original, save, info):
    found, lang, result = save(original(info))
    assert found == {"/ModDate": ("text", SAVED_BYTES)}
    assert lang is None
    assert "Lang" not in result.catalog


def _with_a_title(path):
    with pymupdf.open(path) as doc:
        return [xref for xref in range(1, doc.xref_length())
                if doc.xref_get_key(xref, "Title")[0] != "null"]


def test_the_info_and_the_language_the_document_had_are_replaced(
        original, tmp_path):
    """And there is one Info in the file, also when it is written twice."""
    path = tmp_path / "result.pdf"
    second = read_metadata(original(b"/Title(Second)/Version 2.50"))
    with pymupdf.open(stream=_pdf(FULL, catalog=b"/Lang(pt-PT)")) as doc:
        write_metadata_pymupdf(doc, whole_document(second, now=NOW))
        info, lang, result = _save(
            doc, part_of_document(second, now=NOW), path)
    assert info == {"/Title": ("text", b"Second"),
                    "/CreationDate": ("text", SAVED_BYTES),
                    "/ModDate": ("text", SAVED_BYTES)}
    assert lang is None
    assert result.lang == ("null", "null")
    assert len(_with_a_title(path)) == 1
    assert [text for text in (b"Annual", b"Finance", b"pt-PT", b"/Version")
            if text in result.raw] == []


def test_a_language_replaces_another(original, tmp_path):
    source = read_metadata(original(b"/Title(t)", catalog=b"/Lang(pt-PT)"))
    with pymupdf.open(stream=_pdf(catalog=b"/Lang(en)")) as doc:
        _info, lang, _result = _save(doc, whole_document(source),
                                     tmp_path / "result.pdf")
    assert lang == ("text", b"pt-PT")
