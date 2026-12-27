"""app.pdf_ops.metadata: the Info and the language of an output PDF.

The originals are written here byte by byte, so that a damaged one is
damaged exactly as the test says. Every result is saved with pypdf, as the
tools do, and read back with PyMuPDF.
"""

import base64
import contextlib
import logging
import struct
import subprocess
import sys
import threading
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO
from itertools import accumulate, groupby, product
from pathlib import Path

import pymupdf
import pypdf
import pytest
from pypdf import PdfReader, PdfWriter
from pypdf._codecs._codecs import LzwCodec
from pypdf.errors import LimitReachedError, PdfReadError
from pypdf.generic import DictionaryObject, NameObject

from app.pdf_ops import metadata as module
from app.pdf_ops.metadata import (
    SourceMetadata,
    merged_documents,
    part_of_document,
    read_metadata,
    read_metadata_file,
    whole_document,
    write_metadata,
)
from app.pdf_password import decrypt_pypdf

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 24, 15, 30, 5, tzinfo=timezone(timedelta(hours=1)))
SAVED = ("string", "D:20261224153005+01'00'")
CREATED = ("string", "D:20200102030405Z")
SECOND_PAGE = b"% only on the second page"
XMP = b"<x:xmpmeta xmlns:x='adobe:ns:meta/'>only in the xmp</x:xmpmeta>"

# Every field of an Info, and own keys of each simple type.
FULL = (b"/Title(Annual report)/Author(Ana)/Subject(Accounts)"
        b"/Keywords(a, b)/Creator(Writer)/Producer(LibreOffice)"
        b"/CreationDate(D:20200102030405Z)/ModDate(D:20210102030405Z)"
        b"/Trapped/False/Department(Finance)/Kind/Draft/Version 7"
        b"/Weight 1234567.891/Approved true/Archived false")
DESCRIPTION = {"Title": ("string", "Annual report"),
               "Author": ("string", "Ana"),
               "Subject": ("string", "Accounts"),
               "Keywords": ("string", "a, b")}


class Clock:
    """Processor time that goes by as a test says: ``step`` for each look."""
    now = step = 0

    def __call__(self):
        self.now += self.step
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """It stands still, so no test depends on how fast the computer is."""
    clock = Clock()
    monkeypatch.setattr(module.time, "thread_time", clock)
    return clock


# ── originals ────────────────────────────────────────────────────────────

INFO, FIRST_EXTRA = 7, 8
FLATE, LZW, ASCII85 = b"/FlateDecode", b"/LZWDecode", b"/ASCII85Decode"
RUN_LENGTH = b"/RunLengthDecode"


def _run_length(data):
    out = b""
    for byte, run in groupby(data):
        whole, rest = divmod(len(list(run)), 128)
        out += bytes([129, byte]) * whole
        if rest:
            out += bytes([257 - rest if rest > 1 else 0, byte])
    return out + b"\x80"


ENCODE = {FLATE: zlib.compress, LZW: lambda data: LzwCodec().encode(data),
          ASCII85: lambda data: base64.a85encode(data) + b"~>",
          RUN_LENGTH: _run_length}


def _pdf(info=None, *, info_ref=b"%d 0 R" % INFO, extra=(), catalog=b"",
         root_ref=b"1 0 R", packed=(), index=None, apart=False,
         filters=(FLATE,)):
    """A PDF of two pages. ``info`` is the inside of the Info dictionary, or
    a whole object if it does not start with ``/``; None for no Info at all.
    ``extra`` are the objects from number 8 on, and ``packed`` those after
    them, all in one object stream or, with ``apart``, each in its own.
    ``index`` are the numbers the stream says they have, if not their own,
    and ``filters`` those of the stream, the last one applied first."""
    if info is not None and (info.startswith(b"/") or not info):
        info = b"<<" + info + b">>"

    def content(data):
        return b"<</Length %d>>stream\n%s\nendstream" % (len(data), data)

    def page(number):
        return (b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]"
                b"/Contents %d 0 R>>" % number)

    objects = [b"<</Type/Catalog/Pages 2 0 R" + catalog + b">>",
               b"<</Type/Pages/Kids[3 0 R 5 0 R]/Count 2>>",
               page(4), content(b"% the first page"),
               page(6), content(SECOND_PAGE),
               info or b"null", *extra]
    out, offsets = b"%PDF-1.7\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    trailer = b"/Size %d/Root " % (len(objects) + 1) + root_ref
    if info is not None:
        trailer += b"/Info " + info_ref
    out += b"trailer<<" + trailer + b">>\nstartxref\n%d\n%%%%EOF\n" % start
    if not packed:
        return out

    # An update of the file, with the object streams after its objects.
    first, stream = len(objects) + 1, len(objects) + 1 + len(packed)
    groups = [[body] for body in packed] if apart else [packed]
    rows = [(2, stream + n, place) for n, group in enumerate(groups)
            for place in range(len(group))]
    numbers = iter(index or range(first, stream))
    for number, group in enumerate(groups, stream):
        places = accumulate((len(body) + 1 for body in group), initial=0)
        head = b"".join(b"%d %d " % (next(numbers), place)
                        for _body, place in zip(group, places))
        data = head + b"\n".join(group)
        for name in reversed(filters):
            data = ENCODE[name](data)
        rows.append((1, len(out), 0))
        out += (b"%d 0 obj\n<</Type/ObjStm/N %d/First %d/Filter[%s]"
                b"/Length %d>>stream\n%s\nendstream\nendobj\n"
                % (number, len(group), len(head), b"".join(filters),
                   len(data), data))
    last = stream + len(groups)
    rows.append((1, len(out), 0))
    return out + (
        b"%d 0 obj\n<</Type/XRef/Size %d/Index[%d %d]/W[1 4 2]/Root %s"
        b"/Info %s/Prev %d/Length %d>>stream\n%s\nendstream\nendobj\n"
        b"startxref\n%d\n%%%%EOF\n"
        % (last, last + 1, first, len(rows), root_ref, info_ref, start,
           7 * len(rows), b"".join(struct.pack(">BIH", *row) for row in rows),
           len(out)))


@pytest.fixture
def original(tmp_path):
    """Write a PDF of :func:`_pdf` to disk and open it with pypdf."""
    count = iter(range(100))

    def make(*args, **kwargs):
        path = tmp_path / f"original {next(count)}.pdf"
        path.write_bytes(_pdf(*args, **kwargs))
        return PdfReader(path)

    return make


# ── results ──────────────────────────────────────────────────────────────

@dataclass
class Result:
    info: dict
    lang: tuple
    catalog: set
    objects: int
    raw: bytes


def _read_back(path, password=""):
    """What PyMuPDF finds in the file at ``path``."""
    with pymupdf.open(path) as doc:
        assert bool(doc.needs_pass) == bool(password)
        if password:
            assert doc.authenticate(password)
        assert not doc.is_repaired
        assert doc.page_count
        kind, reference = doc.xref_get_key(-1, "Info")
        assert kind == "xref"
        info = int(reference.split()[0])
        catalog = doc.pdf_catalog()
        return Result(
            info={key: doc.xref_get_key(info, key)
                  for key in doc.xref_get_keys(info)},
            lang=doc.xref_get_key(catalog, "Lang"),
            catalog=set(doc.xref_get_keys(catalog)),
            objects=doc.xref_length(), raw=Path(path).read_bytes())


@pytest.fixture
def save(tmp_path):
    """Copy the first page of ``reader`` as the tools do, write ``output`` to
    the result, save it and read it back."""
    def run(reader, output):
        writer = PdfWriter()
        writer.add_page(reader.pages[0])
        write_metadata(writer, output)
        path = tmp_path / "result.pdf"
        writer.write(path)
        result = _read_back(path)
        assert b"pypdf" not in result.raw
        return result

    return run


# ── the three decisions ──────────────────────────────────────────────────

def test_whole_document_keeps_the_info_with_the_types_of_its_values(
        original, save):
    reader = original(FULL, catalog=b"/Lang(pt-PT)")
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {
        **DESCRIPTION,
        "Creator": ("string", "Writer"),
        "Producer": ("string", "LibreOffice"),
        "CreationDate": CREATED,
        "ModDate": SAVED,
        "Trapped": ("name", "/False"),
        "Department": ("string", "Finance"),
        "Kind": ("name", "/Draft"),
        "Version": ("int", "7"),
        # MuPDF reads a real in single precision: the digits are below.
        "Weight": ("float", "1234567.9"),
        "Approved": ("bool", "true"),
        "Archived": ("bool", "false"),
    }
    assert b"/Weight 1234567.891\n" in result.raw
    assert result.lang == ("string", "pt-PT")


def test_part_of_document_keeps_only_the_description_and_the_producer(
        original, save):
    reader = original(FULL, catalog=b"/Lang(pt-PT)")
    result = save(reader, part_of_document(read_metadata(reader), now=NOW))
    assert result.info == {
        **DESCRIPTION,
        "Producer": ("string", "LibreOffice"),
        "CreationDate": SAVED,
        "ModDate": SAVED,
    }
    assert result.lang == ("string", "pt-PT")


def test_merged_documents_keep_what_they_share_and_are_produced_by_the_app(
        original, save):
    reader = original(FULL, catalog=b"/Lang(pt-PT)")
    other = original(FULL.replace(b"(Accounts)", b"(Taxes)"),
                     catalog=b"/Lang(pt-PT)")
    result = save(reader, merged_documents(
        [read_metadata(reader), read_metadata(other)], now=NOW))
    shared = dict(DESCRIPTION)
    del shared["Subject"]
    assert result.info == {
        **shared,
        "Producer": ("string", "PDFApps"),
        "CreationDate": SAVED,
        "ModDate": SAVED,
    }
    assert result.lang == ("string", "pt-PT")


def _merge_alone(source, **kwargs):
    return merged_documents([source], **kwargs)


@pytest.mark.parametrize("decide, dates", [
    (whole_document, {"ModDate": SAVED}),
    (part_of_document, {"CreationDate": SAVED, "ModDate": SAVED}),
    (_merge_alone, {"CreationDate": SAVED, "ModDate": SAVED,
                    "Producer": ("string", "PDFApps")}),
])
@pytest.mark.parametrize("info", [None, b"", b"null"],
                         ids=["no Info", "empty Info", "null Info"])
def test_an_original_without_info_gives_only_what_the_app_knows(
        original, save, info, decide, dates):
    reader = original(info)
    result = save(reader, decide(read_metadata(reader), now=NOW))
    assert result.info == dates
    assert "Lang" not in result.catalog


@pytest.mark.parametrize("decide", [whole_document, part_of_document])
def test_a_missing_producer_stays_missing_and_empty_fields_stay_empty(
        original, save, decide):
    reader = original(b"/Title()/Author(Ana)", catalog=b"/Lang()")
    result = save(reader, decide(read_metadata(reader), now=NOW))
    del result.info["ModDate"]
    result.info.pop("CreationDate", None)
    assert result.info == {"Title": ("string", ""),
                           "Author": ("string", "Ana")}
    assert result.lang == ("string", "")


def test_a_pdfx_mark_is_left_out(original, save):
    reader = original(b"/GTS_PDFXVersion(PDF/X-3:2002)"
                      b"/GTS_PDFXConformance(PDF/X-1a:2001)"
                      b"/GTS_Other(kept)/Title(t)")
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {"GTS_Other": ("string", "kept"),
                           "Title": ("string", "t"), "ModDate": SAVED}
    assert b"PDFX" not in result.raw


@pytest.mark.parametrize("copy", [
    lambda writer, reader: writer.add_page(reader.pages[0]),
    lambda writer, reader: writer.append(reader),
], ids=["add_page", "append"])
def test_xmp_and_output_intents_do_not_reach_the_result(
        original, tmp_path, copy):
    reader = original(
        FULL, catalog=b"/Lang(en)/Metadata 8 0 R/OutputIntents[9 0 R]",
        extra=[b"<</Type/Metadata/Subtype/XML/Length %d>>stream\n%s\nendstream"
               % (len(XMP), XMP),
               (b"<</Type/OutputIntent/S/GTS_PDFA1"
                b"/OutputConditionIdentifier(only in the intent)>>")])
    assert XMP in Path(tmp_path / "original 0.pdf").read_bytes()
    writer = PdfWriter()
    copy(writer, reader)
    write_metadata(writer, whole_document(read_metadata(reader), now=NOW))
    writer.write(tmp_path / "result.pdf")
    result = _read_back(tmp_path / "result.pdf")
    assert not {"Metadata", "OutputIntents"} & result.catalog
    assert b"only in the" not in result.raw
    assert result.info["Title"] == ("string", "Annual report")


# ── own keys that are not simple ─────────────────────────────────────────

@pytest.mark.parametrize("value", [
    b"5 0 R", b"[5 0 R]", b"<</Page 5 0 R>>", b"6 0 R", b"null"],
    ids=["page", "array", "dictionary", "stream", "null"])
def test_an_own_key_that_is_not_simple_is_left_out_with_what_it_points_to(
        original, save, value):
    plain = original(b"/Title(t)")
    expected = save(plain, whole_document(read_metadata(plain), now=NOW))
    reader = original(b"/Title(t)/Extra " + value)
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == expected.info
    assert result.objects == expected.objects
    assert SECOND_PAGE not in result.raw


def test_a_simple_value_behind_a_reference_is_copied(original, save):
    reader = original(b"/Title 8 0 R/Version 9 0 R",
                      extra=[b"(Annual report)", b"7", b"(pt-PT)"],
                      catalog=b"/Lang 10 0 R")
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {"Title": ("string", "Annual report"),
                           "Version": ("int", "7"), "ModDate": SAVED}
    assert result.lang == ("string", "pt-PT")


# ── text encodings ───────────────────────────────────────────────────────

def _hex(data):
    return b"<" + data.hex().encode() + b">"


@pytest.mark.parametrize("data, text", [
    ("Relatório".encode("latin-1"), "Relatório"),
    (b"\xfe\xff" + "Relatório €".encode("utf-16-be"), "Relatório €"),
    (b"\xfe\xff" + "Отчёт 報告 😀".encode("utf-16-be"), "Отчёт 報告 😀"),
    (b"\xef\xbb\xbf" + "Relatório".encode(), "Relatório"),
], ids=["PDFDocEncoding", "UTF-16", "UTF-16 beyond Latin", "UTF-8"])
def test_a_text_is_read_back_the_same_in_any_encoding(
        original, save, data, text):
    reader = original(b"/Title" + _hex(data) + b"/Own" + _hex(data))
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info["Title"] == result.info["Own"] == ("string", text)


@pytest.mark.parametrize("data", [
    b"\x7f\x81\x9f",                    # no meaning in PDFDocEncoding
    b"\xfe\xff\x00A\xd8",               # UTF-16 cut in half
], ids=["unassigned bytes", "broken UTF-16"])
def test_a_text_pypdf_cannot_decode_keeps_its_bytes(original, save, data):
    reader = original(b"/Title" + _hex(data) + b"/Own" + _hex(data))
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.raw.count(_hex(data)) == 2


@pytest.mark.parametrize("date", [
    "D:20200102030405Z", "D:2020", "2020-01-02", "yesterday",
    "D:20209999999999+99'99'"])
def test_the_date_of_the_original_is_copied_as_it_is(original, save, date):
    reader = original(b"/CreationDate(" + date.encode() + b")")
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info["CreationDate"] == ("string", date)


# ── names pypdf may read wrong ───────────────────────────────────────────

# Names as an original has them, after the "/", and what each says in the
# result: None if it is left out, because pypdf may have read another text.
NAMES = {
    "ASCII": (b"Social#20name", "Social name"),
    "empty": (b"", None),
    "UTF-8": (b"Raz#C3#A3o#20Social", "Razão Social"),
    "UTF-8, two accents in a row": (b"Edi#C3#A7#C3#A3o", "Edição"),
    "UTF-8, an accent GBK has": (b"N#C3#BAmero", "Número"),
    "UTF-8, an accent at the end": (b"Jos#C3#A9", "José"),
    "UTF-8, Arabic": ("العنوان".encode(), "العنوان"),
    "UTF-8, Korean": ("제목".encode(), "제목"),
    "UTF-8, Chinese": ("项目".encode(), None),
    "UTF-8, Greek": ("Τίτλος".encode(), None),
    "UTF-8, not printable": (b"Zero#E2#80#8Bwidth", None),
    "Latin-1, read right": (b"Caf#E9", "Café"),
    "Latin-1, read as GBK": (b"Raz#E3o#20Social", None),
    "Latin-1 without escapes": (b"Situa\xe7\xe3o", None),
    "GBK": (b"#CF#EE#C4#BF", None),
    # GBK reads its first two letters as a wide "s".
    "Polish, read as GBK": ("Łódka".encode("cp1250"), None),
    "Hungarian, read as Latin-1": ("Idő".encode("cp1250"), None),
    "Russian, read as Latin-1": ("Отдел".encode("cp1251"), None),
    # Each of its bytes is an accent every Latin alphabet agrees on.
    "Arabic, read as Latin-1": ("سنة".encode("cp1256"), None),
    "Windows, no letter in Latin-1": (b"#80uro", None),
    "number sign": (b"Order#23", None),
    "escape cut short": (b"Ref#7", None),
    "null character": (b"Draft#00", None),
    "line end": (b"A#0D#0AB", None),
}
each_name = pytest.mark.parametrize("name, text", NAMES.values(), ids=NAMES)


def named(*names):
    """The inside of an Info with each name as a key and as a value."""
    return b"".join(b"/%s %d/Value%d/%s" % (name, n, n, name)
                    for n, name in enumerate(names))


def kept_of(*texts):
    """What :func:`_read_back` finds of the names of :func:`named`."""
    return {key: value for n, text in enumerate(texts) if text is not None
            for key, value in ((text, ("int", str(n))),
                               (f"Value{n}", ("name", "/" + text)))}


# Not the empty one: the tests of the tools save these with MuPDF, which joins
# it to what follows.
ALL_NAMES = named(*(name for name, _text in NAMES.values() if name))
KEPT_OF_ALL = kept_of(*(text for name, text in NAMES.values() if name))


@each_name
@pytest.mark.parametrize("password", ["", "user"], ids=["plain", "locked"])
def test_a_name_comes_out_with_its_own_text_or_not_at_all(
        original, tmp_path, name, text, password):
    reader = original(named(name) + b"/Kind 8 0 R", extra=[b"/" + name])
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    write_metadata(writer, whole_document(read_metadata(reader), now=NOW))
    if password:
        writer.encrypt(password, algorithm="AES-256")
    writer.write(tmp_path / "result.pdf")
    result = _read_back(tmp_path / "result.pdf", password)
    kind = {} if text is None else {"Kind": ("name", "/" + text)}
    assert result.info == {**kept_of(text), **kind, "ModDate": SAVED}


def test_a_name_that_a_null_character_ends_is_left_out(original, save):
    """To pypdf the null character is part of it."""
    reader = original(b"/Title\0(t)/Author(Ana)/Kind/Draft\0/Last(2)")
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {"Author": ("string", "Ana"),
                           "Last": ("string", "2"), "ModDate": SAVED}


def test_of_what_pypdf_reads_as_gbk_only_a_lone_diaeresis_could_come_out():
    first_bytes = set()
    for pair in map(bytes, product(range(0x81, 0xFF), range(0x40, 0xFF))):
        name = NameObject.read_from_stream(BytesIO(b"/Own" + pair), None)
        if (name[4:].encode("gbk", "ignore") == pair
                and module._surely_read_right(name)):
            first_bytes.add(pair[:1].decode("latin-1"))
    assert first_bytes == {"¨"}


def test_the_accents_that_are_trusted_mean_the_same_in_any_latin_alphabet():
    alphabets = [f"cp{n}" for n in (1250, 1252, 1254, 1257, 1258)] + [
        f"iso8859-{n}" for n in (1, 2, 3, 9, 10, 13, 14, 15, 16)]
    assert module._SAME_IN_ALL_LATIN == {
        letter for letter in map(chr, range(0xA0, 0x100))
        if letter.isalpha() and all(
            letter.encode("latin-1").decode(alphabet, "ignore") == letter
            for alphabet in alphabets)}


class Counted(BytesIO):
    """A file that counts what pypdf reads from it: a text, byte by byte."""
    reads = 0

    def read(self, *args):
        self.reads += 1
        return super().read(*args)


def test_a_name_that_many_keys_share_is_read_from_the_file_once():
    def reads(keys):
        file = Counted(_pdf(b"".join(b"/K%d 8 0 R" % n for n in range(keys)),
                            extra=[b" " * 1000 + b"/Caf#E9"]))
        reader = PdfReader(file)
        assert len(reader.trailer["/Info"]) == keys
        before = file.reads
        assert read_metadata(reader).info == {
            f"/K{n}": "/Café" for n in range(keys)}
        return file.reads - before

    assert reads(100) == reads(1)


# ── how much is kept ─────────────────────────────────────────────────────

LIMIT = 15_000          # bytes, in the names and the values together
FIELDS = ["/Title", "/Author", "/Subject", "/Keywords", "/CreationDate",
          "/ModDate", "/Creator", "/Producer"]
EMOJI = "😀".encode("utf-16-be")        # one character, four bytes


def sharing(count, value, title=b"(t)"):
    """The arguments of :func:`_pdf` for ``count`` keys that point to the
    same ``value``, and a small one after them."""
    return {"info": b"".join(b"/K%d 8 0 R" % n for n in range(count))
            + b"/Title 9 0 R/Last(2)", "extra": [value, title]}


# With their names, ten of these texts are over the limit. The title is, alone.
MANY_KEYS_OF_ONE_TEXT = sharing(100, b"(" + b"A" * (LIMIT // 10) + b")",
                                title=b"(" + b"T" * (LIMIT + 1) + b")")
KEPT_OF_THEM = {**{f"K{n}": ("string", "A" * (LIMIT // 10))
                   for n in range(9)},
                "Last": ("string", "2")}


@pytest.mark.parametrize("room, kept", [
    (6, ["/Long", "/Last"]), (5, ["/Long"]), (0, ["/Long"]), (-1, ["/Last"]),
], ids=["room for both", "no room for the last", "exactly the limit",
        "one over the limit"])
def test_own_keys_are_kept_up_to_the_limit(original, room, kept):
    """``room`` is what the long text leaves; /Last and its value have 6."""
    small = b"/Kind/Draft/Version 7/Ratio 0.5/Approved true"
    used = len(small.replace(b" ", b"") + b"/Long")
    reader = original(small + b"/Long(" + b"x" * (LIMIT - used - room)
                      + b")/Last(2)")
    assert list(read_metadata(reader).info) == [
        "/Kind", "/Version", "/Ratio", "/Approved", *kept]


@pytest.mark.parametrize("over, kept", [
    (0, ["/Title"]), (1, ["/Author", "/Department", "/Version"]),
], ids=["exactly the limit", "one over the limit"])
def test_a_title_that_does_not_fit_is_left_out_whole_and_the_rest_stays(
        original, over, kept):
    title = "T" * (LIMIT - len("/Lang" "pt-PT" "/Title") + over)
    source = read_metadata(original(
        b"/Title(" + title.encode() + b")/Author(Ana)/Department(Finance)"
        b"/Version 7", catalog=b"/Lang(pt-PT)"))
    assert list(source.info) == kept
    assert source.info.get("/Title", title) == title
    assert source.lang == "pt-PT"


def test_own_keys_do_not_take_the_room_of_the_fields_of_every_pdf(original):
    """Not even one that is before them in the file and would fit first."""
    reader = original(
        b"/Long(" + b"x" * (LIMIT - len("/Lang" "pt" "/Long")) + b")"
        + b"".join(key.encode() + b"(t)" for key in FIELDS) + b"/Last(2)",
        catalog=b"/Lang(pt)")
    assert read_metadata(reader) == SourceMetadata(
        {**dict.fromkeys(FIELDS, "t"), "/Last": "2"}, "pt")


@pytest.mark.parametrize("text", [
    b"(" + b"A" * 3754 + b")", _hex(b"\x7f" * 3754),
    _hex(b"\xfe\xff" + EMOJI * 938),
], ids=["text", "undecodable text", "four bytes for each character"])
def test_the_fields_that_share_a_text_have_one_limit_together(
        original, monkeypatch, text):
    """Three fit: those that matter most, wherever they are in the file. The
    others are not copied before they are left out: that alone took seconds."""
    copy, copied = module._simple_value, []
    monkeypatch.setattr(
        module, "_simple_value",
        lambda value: copied.append(len(value.original_bytes)) or copy(value))
    source = read_metadata(original(
        b"".join(key.encode() + b" 8 0 R" for key in reversed(FIELDS))
        + b"/Last(2)", extra=[text], catalog=b"/Lang 8 0 R"))
    assert list(source.info) == ["/Title", "/Author", "/Last"]
    assert source.lang == source.info["/Title"] == source.info["/Author"]
    assert copied == [3754, 3754, 3754, 1]


@pytest.mark.parametrize("value", [
    b"(" + b"*" * 3000 + b")", _hex(b"\x7f" * 3000),
    _hex(b"\xfe\xff" + EMOJI * 750), b"/" + "제".encode() * 1000,
], ids=["text", "undecodable text", "four bytes for each character", "name"])
def test_a_result_gets_at_most_four_times_the_limit(original, save, value):
    """What pypdf makes of a byte. The limit is in bytes for this."""
    plain, large = [
        len(save(reader, whole_document(read_metadata(reader), now=NOW)).raw)
        for reader in (original(b""), original(**sharing(1000, value)))]
    assert LIMIT < large - plain < 4 * LIMIT


@pytest.mark.parametrize("value, length, size, kept", [
    (b"(" + b"A" * 3000 + b")", 3000, 3000, True),
    (_hex(b"\x7f" * 3000), 3000, 3000, True),
    (b"/" + b"a" * 4000, 4001, 4001, True),
    (b"/" + "项".encode() * 1300, 1301, 3901, False),
], ids=["text", "undecodable text", "name", "name that is refused"])
def test_a_long_value_is_gone_through_only_for_the_keys_with_room_for_it(
        original, monkeypatch, value, length, size, kept):
    copy, lengths = module._simple_value, []
    monkeypatch.setattr(
        module, "_simple_value",
        lambda value: lengths.append(len(value or "")) or copy(value))
    keys = [f"/K{n}" for n in range(1000)]
    fit = sum(total <= LIMIT for total in accumulate(
        (len(key) + size for key in keys), initial=len("/Title" "t"))) - 1
    info = read_metadata(original(**sharing(len(keys), value))).info
    assert list(info) == ["/Title", *(keys[:fit] if kept else []), "/Last"]
    assert lengths.count(length) == fit


# ── damaged metadata ─────────────────────────────────────────────────────

# pypdf raises LimitReachedError, which is not a PdfReadError, for a stream
# whose /Length is the stream itself.
def _own_length(number, start=b""):
    return b"<<%s/Length %d 0 R>>stream\nx\nendstream" % (start, number)


@pytest.mark.parametrize("kwargs", [
    {"info": b"[1 2]"},
    {"info": b"(text)"},
    {"info": b"7 0 R"},
    {"info": b"8 0 R", "extra": [b"7 0 R"]},
    {"info": b"/Title(t)", "info_ref": b"99 0 R"},
    {"info": b"/Title(t)", "info_ref": b"12"},
    {"info": b"<</Title(t)/Kind/Draft/Length 1>>stream\nx\nendstream"},
    {"info": _own_length(INFO, b"/Title(t)")},
], ids=["array", "text", "itself", "loop", "missing object", "number",
        "stream", "over a pypdf limit"])
def test_an_info_that_cannot_be_used_does_not_prevent_the_save(
        original, save, kwargs):
    reader = original(catalog=b"/Lang(pt-PT)", **kwargs)
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {"ModDate": SAVED}
    assert result.lang == ("string", "pt-PT")


@pytest.mark.parametrize("value, extra", [
    (b" 99 0 R", []),
    (b" 8 0 R", [b"8 0 R"]),
    (b" 8 0 R", [b"9 0 R", b"8 0 R"]),
    (b" 8 0 R", [_own_length(FIRST_EXTRA)]),
    (b" 12", []), (b" true", []), (b"/Name", []), (b"[(text)]", []),
    (b"<</A(text)>>", []), (b" null", []),
], ids=["missing object", "itself", "loop", "over a pypdf limit", "number",
        "boolean", "name", "array", "dictionary", "null"])
@pytest.mark.parametrize("key", [
    "Title", "Author", "Subject", "Keywords", "Creator", "Producer",
    "CreationDate", "ModDate"])
def test_a_damaged_field_is_left_out_and_the_others_stay(
        original, save, key, value, extra):
    reader = original(b"/First(1)/" + key.encode() + value + b"/Last(2)",
                      extra=extra)
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {"First": ("string", "1"), "Last": ("string", "2"),
                           "ModDate": SAVED}


def test_the_damage_above_does_raise_other_errors_than_pdfreaderror(original):
    reader = original(b"/Title 8 0 R/Author 9 0 R",
                      extra=[_own_length(FIRST_EXTRA), b"9 0 R"])
    info = reader.trailer["/Info"]
    with pytest.raises(LimitReachedError):
        info["/Title"]
    with pytest.raises(AttributeError):
        info["/Author"]
    assert not issubclass(LimitReachedError, PdfReadError)


# pypdf cannot read this object, nor those after it in its object stream.
UNREADABLE = b"[(text) junk]"


@pytest.mark.parametrize("kwargs", [
    {"info": b"7 0 R"},
    {"info": b"8 0 R", "extra": [b"7 0 R"]},
    {"info": b"8 0 R", "extra": [b"9 0 R", b"<</Title(t)>>"]},
    {"info": b"/Title 8 0 R", "extra": [b"9 0 R", b"8 0 R"]},
    {"info": b"/Title 8 0 R", "extra": [b"9 0 R", b"(t)"]},
], ids=["itself", "loop", "chain", "loop in a field", "chain in a field"])
def test_a_reference_to_a_reference_gives_nothing_however_often_it_is_read(
        original, kwargs):
    """The first time pypdf fails; after that it gives the reference."""
    reader = original(catalog=b"/Lang(pt-PT)", **kwargs)
    for _time in range(3):
        assert read_metadata(reader) == SourceMetadata({}, "pt-PT")


def test_unreadable_objects_take_no_other_value_with_them(original, save):
    """Eleven keys point to ten of them, all before the good ones."""
    reader = original(
        b"".join(b"/K%d %d 0 R" % (n, 10 + n) for n in range(10))
        + b"/Producer 10 0 R/Title 8 0 R/Department 8 0 R/Version 9 0 R"
        b"/Author(Ana)/Kind/Draft", extra=[b"(Annual report)", b"7"],
        packed=[UNREADABLE] + [b"(text)"] * 9, catalog=b"/Lang 8 0 R")
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {
        "Title": ("string", "Annual report"),
        "Department": ("string", "Annual report"), "Version": ("int", "7"),
        "Author": ("string", "Ana"), "Kind": ("name", "/Draft"),
        "ModDate": SAVED}
    assert result.lang == ("string", "Annual report")


def test_a_dictionary_cut_short_gives_the_entries_before_the_cut(
        original, save):
    reader = original(b"<</Title(t)/Author(never closed")
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {"Title": ("string", "t"), "ModDate": SAVED}


@pytest.mark.parametrize("lang", [
    b" 99 0 R", b"/pt", b" 12", b"[(pt)]", b" null", b" 8 0 R"])
def test_a_damaged_language_is_left_out_and_the_info_stays(
        original, save, lang):
    reader = original(b"/Title(t)", catalog=b"/Lang" + lang,
                      extra=[_own_length(FIRST_EXTRA)])
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert "Lang" not in result.catalog
    assert result.info == {"Title": ("string", "t"), "ModDate": SAVED}


# ── how much pypdf reads ─────────────────────────────────────────────────

SECONDS = 2             # of processor time, for one original
STREAM = 250_000        # bytes, of one stream
TOO_MUCH = b"1" + b" " * STREAM
READS = 100_000         # from the files, in all that time: see `reads`
SIZE = READS // 10
LONG = b"(" + b"A" * SIZE + b")"
LONG_UNREADABLE = b"[" + LONG + b" junk]"


@pytest.fixture
def reads(monkeypatch):
    """Time that goes with what pypdf reads, from a file and from its object
    streams: a text, byte by byte."""
    class Reads:
        def __init__(self):
            self.files = []

        def open(self, data):
            self.files.append(Counted(data))
            return self.files[-1]

        def __call__(self):
            return sum(file.reads for file in self.files) * SECONDS / READS

    reads = Reads()
    monkeypatch.setattr(module.time, "thread_time", reads)
    monkeypatch.setattr(pypdf._reader, "BytesIO", reads.open)
    return reads


INFO_AND_LANGUAGE = {"info": b"/Title(t)/Author(Ana)", "catalog": b"/Lang(pt)"}


@pytest.mark.parametrize("kwargs, info, lang", [
    ({"info": b"/Title 8 0 R/Author(Ana)", "packed": [b"(t)", TOO_MUCH]},
     {"/Author": "Ana"}, "pt"),
    ({"info_ref": b"8 0 R", "packed": [b"<</Title(t)>>", TOO_MUCH]},
     {}, "pt"),
    ({"catalog": b"/Lang 8 0 R", "packed": [b"(pt)", TOO_MUCH]},
     {"/Title": "t", "/Author": "Ana"}, None),
    ({"root_ref": b"8 0 R", "packed": [
        b"<</Type/Catalog/Pages 2 0 R/Lang(pt)>>", TOO_MUCH]},
     {"/Title": "t", "/Author": "Ana"}, None),
    ({"info": b"/Title(t)/Own 8 0 R/Author(Ana)", "extra": [
        b"<</Length 9 0 R>>stream\nx\nendstream"], "packed": [b"1", TOO_MUCH]},
     {"/Title": "t", "/Author": "Ana"}, "pt"),
], ids=["a value", "the Info", "the language", "the catalog",
        "the length of a stream"])
def test_an_object_stream_over_the_limit_is_not_gone_through(
        original, reads, kwargs, info, lang):
    reader = original(**{**INFO_AND_LANGUAGE, **kwargs})
    opened = len(reads.files)
    assert read_metadata(reader) == SourceMetadata(info, lang)
    assert len(reads.files) == opened


def test_an_object_stream_that_ghostscript_wrote_in_ascii_is_read(
        original, save):
    """With -dASCII85EncodePages=true, it has these two filters."""
    reader = original(info_ref=b"8 0 R", catalog=b"/Lang 9 0 R",
                      packed=[b"<</Title(t)/Author(Ana)/Producer(GPL)>>",
                              b"(pt)"], filters=(ASCII85, FLATE))
    result = save(reader, whole_document(read_metadata(reader), now=NOW))
    assert result.info == {
        "Title": ("string", "t"), "Author": ("string", "Ana"),
        "Producer": ("string", "GPL"), "ModDate": SAVED}
    assert result.lang == ("string", "pt")


@pytest.mark.parametrize("body, filters", [
    (b"(t)" + b" " * STREAM, (FLATE,)),
    (b"(t)" + b" " * STREAM, (LZW,)),
    (b"(t)" + b" " * STREAM, (RUN_LENGTH,)),
    (b"(t)" + b"\0" * STREAM, (ASCII85,)),
    (b"(t)", (ASCII85, FLATE, FLATE)),
], ids=["Flate", "LZW", "run length", "ASCII85", "three filters"])
def test_a_stream_over_the_limit_is_refused_and_not_for_ever(
        original, clock, monkeypatch, body, filters):
    """Each try takes half of the time."""
    decode, tried = pypdf.filters.decode_stream_data, []

    def slow(stream):
        clock.now += SECONDS / 2
        tried.append(stream)
        return decode(stream)

    monkeypatch.setattr(pypdf.filters, "decode_stream_data", slow)
    reader = original(
        b"".join(b"/K%d %d 0 R" % (n, 8 + n) for n in range(5)),
        packed=[body] * 5, apart=True, filters=filters)
    assert read_metadata(reader).info == {}
    assert [stream.decoded_self for stream in tried] == [None, None]


@pytest.mark.parametrize("filters", [
    (FLATE,), (LZW,), (RUN_LENGTH,), (ASCII85,),
], ids=["Flate", "LZW", "run length", "ASCII85"])
def test_a_stream_just_within_the_limit_is_read(original, filters):
    # In ASCII85, four nulls are one byte: this is short as declared, too.
    reader = original(b"/Title 8 0 R", filters=filters,
                      packed=[b"(t)" + b"\0" * (STREAM - 100)])
    assert read_metadata(reader).info == {"/Title": "t"}


def test_a_stream_over_the_limit_takes_no_other_value_with_it(original):
    """Its data is not even read."""
    reader = original(b"/Own 8 0 R/Title 9 0 R", extra=[
        b"<</Length %d>>stream\n%s\nendstream" % (STREAM + 1, b"x" * (
            STREAM + 1)), b"(t)"])
    assert read_metadata(reader).info == {"/Title": "t"}


def test_a_lost_catalog_is_found():
    """pypdf then goes through all the objects, one by one."""
    raw = _pdf(b"/Title(t)", extra=[b"<</Type/Catalog/Pages 2 0 R/Lang(pt)>>"])
    reader = PdfReader(BytesIO(raw.replace(b"/Catalog", b"/Nothing", 1)))
    assert read_metadata(reader) == SourceMetadata({"/Title": "t"}, "pt")


def _forty(generation=0, **kwargs):
    """A PDF whose Info points to the forty objects of ``kwargs``."""
    return _pdf(b"/Title(t)" + b"".join(
        b"/K%d %d %d R" % (n, 8 + n, generation) for n in range(40))
        + b"/Last(2)", **kwargs)


def _nested(end, start=b"("):
    """Forty objects, each a text with the next ones in it."""
    return [start] * 39 + [start + b"A" * SIZE + end]


# Each takes pypdf four times as long as there is.
SLOW = {
    "one inside the other": _forty(extra=_nested(b")" * 40)),
    "one inside the other, unreadable": _forty(extra=_nested(b"")),
    "one inside the other, in an object stream": _forty(
        packed=_nested(b")" * 40)),
    # The table has none of this generation, and pypdf looks in the file.
    "one inside the other, not in the table": _forty(
        5, extra=_nested(b"")).replace(b" 0 obj\n(", b" 5 obj\n("),
    # Of each stream, the length is an object that cannot be read.
    "one inside the other, with a stream at the end": _forty(
        extra=_nested(b"".join(b")<</Length %d 0 R>>stream\n" % n
                               for n in range(48, 88)), start=b"[(")
        + [b"}"] * 40),
    "none is in its object stream": _forty(
        packed=[LONG] + [b"(t)"] * 39, index=range(900, 940)),
    "after an unreadable one in their object stream": _forty(
        packed=[LONG_UNREADABLE] + [b"(t)"] * 39),
    # The Info points to 900 first: pypdf knows already that it is missing.
    "one inside the other, with the number of a missing object": _pdf(
        b"/Title(t)/Missing 900 0 R/First 9 0 R/Zero 8 0 R/Last(2)",
        extra=[b"0"], packed=_nested(b")" * 40),
        index=[9] + [900] * 39),
    "each in its object stream": _forty(packed=[LONG] * 40, apart=True),
    "each in its object stream, unreadable": _forty(
        packed=[LONG_UNREADABLE] * 40, apart=True),
    "all of them, in search of a lost catalog": _pdf(
        b"/Title(t)/Last(2)", packed=[LONG_UNREADABLE] + [b"(t)"] * 39
    ).replace(b"/Type/Catalog", b"/Type/Nothing", 1),
}


@pytest.mark.parametrize("raw", SLOW.values(), ids=SLOW)
def test_the_reading_ends_when_its_time_is_up(reads, raw):
    """What the Info itself says is read all the same."""
    reader = PdfReader(reads.open(raw))
    before = reads()
    info = read_metadata(reader).info
    assert (info["/Title"], info["/Last"]) == ("t", "2")
    # The object pypdf was reading then is read to its end.
    assert SECONDS <= reads() - before < SECONDS * 1.3


def test_what_was_read_in_time_is_right_and_the_rest_can_still_be_read(
        reads, monkeypatch):
    # These texts are long, and all that is read in time has to be kept.
    monkeypatch.setattr(module, "_BYTES_LIMIT", 40 * 2 * SIZE)
    raw = SLOW["one inside the other, in an object stream"]
    reader, whole = PdfReader(reads.open(raw)), PdfReader(BytesIO(raw))
    info = read_metadata(reader).info
    numbers = range(8, 48)
    kept = [n for n in numbers if (0, n) in reader.resolved_objects]
    assert 5 < len(kept) < 40
    assert all(reader.resolved_objects[0, n] == whole.get_object(n)
               for n in kept)
    # But for the first: for that one pypdf was going through the stream.
    assert [info[f"/K{n - 8}"] for n in kept[1:]] == [
        whole.get_object(n) for n in kept[1:]]
    assert [reader.get_object(n) for n in numbers] == [
        whole.get_object(n) for n in numbers]


def test_a_missing_object_does_not_keep_its_object_stream_being_read(reads):
    """The value that needs the stream is left out; one that the tool has
    read already is not."""
    raw = SLOW["one inside the other, with the number of a missing object"]
    reader, whole = PdfReader(reads.open(raw)), PdfReader(BytesIO(raw))
    assert reader.get_object(8) == 0
    assert read_metadata(reader).info == {
        "/Title": "t", "/Zero": 0, "/Last": "2"}
    # The tool then gets what pypdf alone would give it.
    assert [reader.get_object(n) for n in (9, 10, 900)] == [
        whole.get_object(n) for n in (9, 10, 900)]


# Its real length is 1. The spaces take it beyond the place in the file of any
# object, where pypdf would think that a stream inside another one ends.
WRONG_LENGTH = b"<</Length 60>>stream\nx\nendstream "
MANY_WRONG_LENGTHS = b"[" + b" " * 9000 + WRONG_LENGTH * 300 + b"]"


@pytest.mark.parametrize("place, objects", [
    ("extra", [WRONG_LENGTH] * 300), ("extra", [MANY_WRONG_LENGTHS]),
    ("packed", [MANY_WRONG_LENGTHS]),
], ids=["each on its own", "all in an array",
        "all in an array of an object stream"])
@pytest.mark.parametrize("table", [
    {1: dict.fromkeys(range(100_000), 9)},
    {generation: {} for generation in range(1, 100_001)},
], ids=["many entries", "many empty generations"])
def test_a_large_table_is_not_gone_through_for_each_wrong_length(
        original, clock, monkeypatch, place, objects, table):
    """pypdf looks in all of it for the object after the stream: here, each
    time takes a quarter of what there is."""
    look, times = DictionaryObject._get_next_object_position, []

    def slow(*, pdf, generations, **kwargs):
        times.append(len(generations) + sum(map(len, pdf.xref.values())))
        clock.now += times[-1] * SECONDS / 400_000
        return look(pdf=pdf, generations=generations, **kwargs)

    monkeypatch.setattr(DictionaryObject, "_get_next_object_position", slow)
    reader = original(b"/Title(t)" + b"".join(
        b"/K%d %d 0 R" % (n, 8 + n) for n in range(len(objects)))
        + b"/Last(2)", **{place: objects})
    reader.xref.update(table)
    assert read_metadata(reader).info == {"/Title": "t", "/Last": "2"}
    assert len(times) == 4


def test_each_original_has_its_own_time(original, clock):
    """Reading the Info and the catalog takes most of it."""
    clock.step = SECONDS * 0.4
    for title in (b"/Title(one)", b"/Title(two)"):
        reader = original(title, catalog=b"/Lang(pt)")
        assert read_metadata(reader) == SourceMetadata(
            {"/Title": title[7:-1].decode()}, "pt")


def test_what_the_tool_has_read_already_is_there_when_the_time_is_up(
        original, clock):
    reader = original(b"/Title 8 0 R/Own 9 0 R/Last(2)",
                      extra=[b"(t)", b"(own)"], catalog=b"/Lang 8 0 R")
    assert reader.trailer["/Info"]["/Title"] == "t"
    assert reader.root_object["/Lang"] == "t"
    clock.step = SECONDS
    assert read_metadata(reader) == SourceMetadata(
        {"/Title": "t", "/Last": "2"}, "t")


@pytest.mark.parametrize("error", [None, KeyboardInterrupt])
def test_the_limit_ends_with_the_reading(original, clock, error):
    """Also for a stream that pypdf was reading when the limit stopped it."""
    reader = original(b"", extra=[
        b"<</Length 9 0 R>>stream\nx\nendstream", b"1", _own_length(10)])
    with pytest.raises(LimitReachedError):
        reader.get_object(10)
    left_by_the_tool = set(reader._known_objects)
    assert left_by_the_tool
    configuration, table = pypdf.get_configuration(), reader.xref
    clock.step = SECONDS * 0.6
    stopped = pytest.raises(error) if error else contextlib.nullcontext()
    with stopped, module._limited(reader):
        # If a new pypdf lacks what the limit looks at, there is none, and
        # this is the test that says so.
        assert "cache_get_indirect_object" in vars(reader)
        with pytest.raises(LimitReachedError, match="for the metadata"):
            reader.get_object(8)
        assert reader._known_objects > left_by_the_tool
        if error:
            raise error
    assert "cache_get_indirect_object" not in vars(reader)
    assert reader.xref is table
    assert pypdf.get_configuration() is configuration
    assert reader._known_objects == left_by_the_tool
    assert reader.get_object(8).get_data() == b"x"


@pytest.mark.parametrize("missing", [
    "resolved_objects", "xref", "cache_get_indirect_object",
    "_known_objects", "a limit"])
def test_in_another_pypdf_the_metadata_is_read_without_the_limit(
        original, clock, monkeypatch, missing):
    class Other:
        def __getattr__(self, name):
            if name == missing:
                raise AttributeError(name)
            return getattr(reader, name)

    def no_such_limit(self, **limits):
        raise TypeError(limits)

    if missing == "a limit":
        monkeypatch.setattr(pypdf.Configuration, "with_overwrites",
                            no_such_limit)
    reader = original(b"/Title 8 0 R/Author(Ana)", packed=[b"(t)", TOO_MUCH],
                      catalog=b"/Lang(pt)")
    clock.step = SECONDS
    assert read_metadata(Other()) == SourceMetadata(
        {"/Title": "t", "/Author": "Ana"}, "pt")


# ── the log ──────────────────────────────────────────────────────────────

DAMAGED_WITH_VALUES = [
    {"info": b"/Title(t)(SECRET)/Author(SECRET)"},
    {"info": b"/Title(SECRET)/Ratio 1.2.777"},
    {"info": b"/Title(SECRET)/Author 8 0 R",
     "extra": [_own_length(FIRST_EXTRA, b"/A(b)(SECRET)")]},
    {"info": b"[(SECRET) 777]"},
    {"info": b"/SECRET#E3 1/Kind/SECRET#E3"},
    # The error itself quotes this one, not only a warning.
    {"info": b"/Title 8 0 R", "extra": [b"SECRET"]},
]


@pytest.mark.parametrize("kwargs", DAMAGED_WITH_VALUES)
def test_no_value_reaches_the_log(original, caplog, tmp_path, kwargs):
    caplog.set_level(logging.DEBUG)
    read_metadata(original(catalog=b"/Lang 777", **kwargs))
    read_metadata_file(str(tmp_path / "original 0.pdf"))
    assert "SECRET" not in caplog.text
    assert "777" not in caplog.text


def test_many_unreadable_values_are_one_line_in_the_log(original, caplog):
    read_metadata(original(
        b"".join(b"/K%d 8 0 R" % n for n in range(1000)) + b"/L 9 0 R",
        extra=[_own_length(FIRST_EXTRA)], packed=[UNREADABLE]))
    line, = caplog.messages
    assert line == ("metadata left out, unreadable: "
                    "{'LimitReachedError': 1000, 'PdfReadError': 1}")


def test_pypdf_alone_would_log_a_value(original, caplog):
    """What the test above guards against: without the silence, it could
    only pass by accident. And the silence ends with the reading."""
    read_metadata(original(b"/Title(t)"))
    original(**DAMAGED_WITH_VALUES[0]).trailer["/Info"]
    original(**DAMAGED_WITH_VALUES[1]).trailer["/Info"]
    assert "SECRET" in caplog.text
    assert "777" in caplog.text
    with pytest.raises(PdfReadError, match="SECRET"):
        original(**DAMAGED_WITH_VALUES[-1]).trailer["/Info"]["/Title"]


def test_the_silence_is_only_for_the_thread_that_reads(caplog):
    logger = logging.getLogger("pypdf.generic._base")
    with module._pypdf_silenced():
        with module._pypdf_silenced():
            pass
        logger.warning("from the reading thread")
        other = threading.Thread(target=logger.warning, args=["from another"])
        other.start()
        other.join()
    assert caplog.messages == ["from another"]


@pytest.fixture
def made():
    """The logger of each record made, also of one that then goes nowhere."""
    names, make = [], logging.getLogRecordFactory()

    def noted(name, *args, **kwargs):
        names.append(name)
        return make(name, *args, **kwargs)

    logging.setLogRecordFactory(noted)
    yield names
    logging.setLogRecordFactory(make)


def test_no_warning_is_made_only_to_be_thrown_away(original, made, tmp_path):
    """A small file can have hundreds of thousands, and making them took two
    thirds of the time that reading it did."""
    damaged = b"/Title(t)/Own[" + b". - " * 100 + b"]"
    assert original(damaged).trailer["/Info"]["/Title"] == "t"
    assert made == ["pypdf.generic._base"] * 200
    made.clear()
    for source in (read_metadata(original(damaged)),
                   read_metadata_file(str(tmp_path / "original 0.pdf"))):
        assert source.info == {"/Title": "t"}
    assert made == []


def _lzw_never_cleared(data):
    """A code for each byte, and never the one that empties the table: once
    it is full, pypdf warns about every code."""
    bits = ""
    for n, code in enumerate([*data, LzwCodec.EOD_MARKER]):
        # From 9 to 12, as the table fills.
        width = 9 + sum(257 + n >= entries for entries in (511, 1023, 2047))
        bits += f"{code:0{width}b}"
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def _zlib_with_a_wrong_checksum(data):
    """And more after it than pypdf cuts off in search of a good end."""
    return zlib.compress(data)[:-4] + b"\0" * 20


@pytest.mark.parametrize("name, encode, logger", [
    (LZW, _lzw_never_cleared, "pypdf._codecs._codecs"),
    (FLATE, _zlib_with_a_wrong_checksum, "pypdf.filters"),
], ids=["LZW with a full table", "Flate with a wrong checksum"])
def test_a_value_in_a_stream_pypdf_warns_about_is_read_without_a_record(
        original, made, monkeypatch, name, encode, logger):
    monkeypatch.setitem(ENCODE, name, encode)
    kwargs = {"info": b"/Title 8 0 R", "filters": (name,),
              "packed": [b"(t)" + b" " * 5000]}
    assert original(**kwargs).trailer["/Info"]["/Title"] == "t"
    assert set(made) == {logger}
    made.clear()
    assert read_metadata(original(**kwargs)).info == {"/Title": "t"}
    assert made == []


def test_the_silence_reaches_every_module_of_pypdf_that_can_warn():
    """If this names one, a new pypdf has it: it goes in _PYPDF_LOGGERS. Any
    mention of logging in the source counts, whatever the way of warning."""
    package = Path(pypdf.__file__).parent
    names = {".".join(path.relative_to(package.parent).with_suffix("").parts)
             .removesuffix(".__init__") for path in package.rglob("*.py")
             if "logg" in path.read_text(encoding="utf-8")}
    assert LzwCodec.__module__ in names

    def heard():
        return {name for name in names
                if logging.getLogger(name).isEnabledFor(logging.CRITICAL)}

    assert heard() == names
    with module._pypdf_silenced():
        assert heard() == set()
    assert heard() == names


def test_the_level_of_the_logger_still_counts(made, caplog):
    logger = logging.getLogger("pypdf.generic._base")
    caplog.set_level(logging.ERROR, logger=logger.name)
    logger.warning("below it")
    assert made == []
    logger.error("at it")
    assert made == [logger.name]


# ── locked originals ─────────────────────────────────────────────────────

@pytest.fixture
def locked(tmp_path):
    path = tmp_path / "locked.pdf"
    with pymupdf.open(stream=_pdf(FULL, catalog=b"/Lang(pt-PT)")) as doc:
        doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                 user_pw="user", owner_pw="owner")
    return path


@pytest.mark.parametrize("encrypt_first", [False, True])
def test_a_locked_original_gives_a_locked_result_with_its_metadata(
        locked, tmp_path, encrypt_first):
    reader = PdfReader(locked)
    assert decrypt_pypdf(reader, "user") == "user"
    writer = PdfWriter()
    writer.append(reader)
    output = whole_document(read_metadata(reader), now=NOW)
    if not encrypt_first:
        write_metadata(writer, output)
    writer.encrypt("new", "new owner", algorithm="AES-256")
    if encrypt_first:
        write_metadata(writer, output)
    writer.write(tmp_path / "result.pdf")
    result = _read_back(tmp_path / "result.pdf", password="new")
    assert DESCRIPTION.items() <= result.info.items()
    assert result.info["CreationDate"] == CREATED
    assert result.info["ModDate"] == SAVED
    assert result.info["Version"] == ("int", "7")
    assert result.lang == ("string", "pt-PT")
    assert b"Annual" not in result.raw


def test_read_metadata_file_reads_what_read_metadata_does(
        locked, original, tmp_path):
    reader = PdfReader(locked)
    decrypt_pypdf(reader, "user")
    source = read_metadata_file(str(locked), "user")
    assert source.info["/Title"] == "Annual report"
    assert source == read_metadata(reader)
    unlocked = original(FULL, catalog=b"/Lang(pt-PT)")
    source = read_metadata_file(str(tmp_path / "original 0.pdf"), "not needed")
    assert source.info["/Title"] == "Annual report"
    assert source == read_metadata(unlocked)


def test_what_cannot_be_opened_gives_no_metadata(locked, tmp_path):
    nothing = SourceMetadata({})
    garbage = tmp_path / "garbage.pdf"
    garbage.write_bytes(b"not a PDF")
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    for path in (garbage, empty, tmp_path / "missing.pdf"):
        assert read_metadata_file(str(path)) == nothing
    assert read_metadata_file(str(locked)) == nothing
    assert read_metadata_file(str(locked), "wrong") == nothing
    assert read_metadata(PdfReader(locked)) == nothing


# ── merging, field by field ──────────────────────────────────────────────

UTF16_ANA = b"\xfe\xff" + "Ana".encode("utf-16-be")


@pytest.mark.parametrize("values, kept", [
    ([b"(Ana)", b"(Ana)"], "Ana"),
    ([b"(Ana)", b"(Ana)", b"(Ana)"], "Ana"),
    ([b"(Ana)", _hex(UTF16_ANA)], "Ana"),
    ([b"(Ana)", b"(Rui)"], None),
    ([b"(Ana)", b"(Ana)", b"(Rui)"], None),
    ([b"(Ana)", b"(ana)"], None),
    ([b"(Ana)", None], None),
    ([None, b"(Ana)"], None),
    ([None, None], None),
    ([b"(Ana)", b"()"], None),
    ([b"()", b"(Ana)"], None),
    ([b"()", b"()"], None),
    ([b"(Ana)", b" 99 0 R"], None),
    ([b"(Ana)"], "Ana"),
    ([b"()"], None),
], ids=["equal", "three equal", "equal in two encodings", "different",
        "third different", "case", "second missing", "first missing",
        "missing in both", "second empty", "first empty", "empty in both",
        "second damaged", "only one original", "only one, empty"])
@pytest.mark.parametrize("key", ["Title", "Author", "Subject", "Keywords",
                                 "Lang"])
def test_a_field_survives_a_merge_only_if_equal_everywhere(
        original, save, key, values, kept):
    readers = []
    for value in values:
        entry = b"" if value is None else b"/" + key.encode() + value
        readers.append(original(b"/Producer(LibreOffice)", catalog=entry)
                       if key == "Lang" else original(entry))
    result = save(readers[0], merged_documents(map(read_metadata, readers),
                                               now=NOW))
    found = {key: value for key, value in
             {**result.info, "Lang": result.lang}.items()
             if value != ("null", "null")}
    expected = {"Producer": ("string", "PDFApps"), "CreationDate": SAVED,
                "ModDate": SAVED}
    if kept is not None:
        expected[key] = ("string", kept)
    assert found == expected


def test_the_same_original_twice_and_no_original_at_all(original, save):
    reader = original(FULL, catalog=b"/Lang(pt-PT)")
    source = read_metadata(reader)
    twice = save(reader, merged_documents([source, source], now=NOW))
    assert DESCRIPTION.items() <= twice.info.items()
    assert twice.lang == ("string", "pt-PT")
    none = save(reader, merged_documents([], now=NOW))
    assert none.info == {"Producer": ("string", "PDFApps"),
                         "CreationDate": SAVED, "ModDate": SAVED}


# ── the time of the save ─────────────────────────────────────────────────

@pytest.mark.parametrize("zone, written", [
    (timezone.utc, "D:20261224153005+00'00'"),
    (timezone(timedelta(hours=5, minutes=30)), "D:20261224153005+05'30'"),
    (timezone(-timedelta(hours=3, minutes=30)), "D:20261224153005-03'30'"),
    (None, "D:20261224153005"),
])
def test_the_time_given_is_the_one_written(original, save, zone, written):
    reader = original(FULL)
    result = save(reader, part_of_document(read_metadata(reader),
                                           now=NOW.replace(tzinfo=zone)))
    assert result.info["CreationDate"] == ("string", written)
    assert result.info["ModDate"] == ("string", written)


@pytest.mark.parametrize("decide", [whole_document, part_of_document,
                                    _merge_alone])
def test_without_a_time_the_clock_of_the_module_is_used(
        original, save, monkeypatch, decide):
    monkeypatch.setattr(module, "_now", lambda: NOW)
    reader = original(FULL)
    result = save(reader, decide(read_metadata(reader)))
    assert result.info["ModDate"] == SAVED


def test_the_clock_of_the_module_knows_its_offset():
    assert module._now().utcoffset() is not None


# ── the writer ───────────────────────────────────────────────────────────

def test_nothing_the_writer_had_before_remains(original, tmp_path):
    first = original(FULL, catalog=b"/Lang(pt-PT)")
    second = original(b"/Title(Second)")
    writer = PdfWriter()
    writer.append(second)
    write_metadata(writer, whole_document(read_metadata(first), now=NOW))
    write_metadata(writer, part_of_document(read_metadata(second), now=NOW))
    writer.write(tmp_path / "result.pdf")
    result = _read_back(tmp_path / "result.pdf")
    assert result.info == {"Title": ("string", "Second"),
                           "CreationDate": SAVED, "ModDate": SAVED}
    assert "Lang" not in result.catalog


def test_the_result_does_not_need_the_reader(original, tmp_path):
    reader = original(FULL)
    source = read_metadata(reader)
    writer = PdfWriter()
    writer.append(reader)
    reader.close()
    write_metadata(writer, whole_document(source, now=NOW))
    writer.write(tmp_path / "result.pdf")
    assert DESCRIPTION.items() <= _read_back(
        tmp_path / "result.pdf").info.items()


def test_importing_the_module_loads_no_qt(tmp_path):
    script = tmp_path / "probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "import app.pdf_ops.metadata\n"
        "loaded = sorted(m for m in ('PySide6', 'shiboken6', 'qtawesome',\n"
        "                            'pymupdf', 'app.utils', 'app.i18n')\n"
        "                if m in sys.modules)\n"
        "assert loaded == [], loaded\n",
        encoding="utf-8")
    result = subprocess.run([sys.executable, "-I", "-B", str(script)],
                            check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
