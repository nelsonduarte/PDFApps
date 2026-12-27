"""PDFApps – pdf_ops.metadata: what an output PDF says about itself.

Pure: no Qt and no translation. A tool that copies pages into an empty
``PdfWriter`` loses the title, the author, the dates and the language of
the original, and the result says it was produced by "pypdf". This module
reads them from the original, decides which ones the result keeps, and
writes them::

    source = read_metadata(reader)
    write_metadata(writer, part_of_document(source))

A result that PyMuPDF saves is written with :func:`write_metadata_pymupdf`,
which rounds the reals to single precision and leaves out a number that
MuPDF would save as another one.

There is one decision for each kind of result:

=================  ==================  ==================  ================
in the result      whole_document      part_of_document    merged_documents
=================  ==================  ==================  ================
title, author,     the original's      the original's      where equal in
subject, keywords,                                         every original
``/Lang``
producer           the original's      the original's      "PDFApps"
creator            the original's      left out            left out
creation date      the original's      now                 now
modification date  now                 now                 now
other keys         if a text, name,    left out            left out
                   number or boolean
=================  ==================  ==================  ================

What the original lacks, its producer included, the result lacks too,
but for the dates marked "now". A PDF/X mark in the Info is never kept: the
app does not check that the result still conforms. XMP and
``/OutputIntents`` are not copied: ``append`` and ``add_page`` leave them
behind, and nothing here adds them. Own keys, and names as their values, are
also left out where pypdf may have read them wrong: those in Chinese,
Japanese, Greek or Cyrillic, most of those with accents in an encoding older
than UTF-8 and, in UTF-8, a few, such as "Città". One accent alone can still
be a wrong one: "Σ total", in the Greek of Windows, is kept as "Ó total".

Of one original, 15 000 bytes are kept at most, names included. What does not
fit is left out whole, and what comes after it and fits is kept. The language
takes room first, then the fields that ISO 32000-1 defines as texts, from the
title on, and the own keys last.

Metadata never prevents a save. Reading takes what pypdf can read and
leaves the rest out, so :func:`read_metadata` and
:func:`read_metadata_file` do not raise, whatever the file holds. The log
gets the class of the error and never a value. A damaged value that the Info
points to does not take the others with it. One written in the Info itself
does: pypdf then gives only the entries before it, or none.

Reading also stops short of work that a small file can make endless. After 2
seconds of processor time on one original, the value being read and those not
read yet are left out, the Info and the language included. So is whatever is
in a stream of more than 250 000 bytes. Two things are not in the 2 seconds:
opening the file, as :func:`read_metadata_file` does, and the end of a step
of pypdf that began in time, for nothing interrupts it. The limit on a stream
keeps a step in one to a fraction of a second. Outside of one, where an object
can have any size, a step takes a second or two for each megabyte.
"""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from typing import TYPE_CHECKING, Any

import pypdf
from pypdf import PdfReader, PdfWriter
from pypdf.errors import LimitReachedError
from pypdf.generic import (
    BooleanObject,
    ByteStringObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NullObject,
    NumberObject,
    PdfObject,
    StreamObject,
    TextStringObject,
    create_string_object,
)

from app.pdf_password import decrypt_pypdf

if TYPE_CHECKING:
    import pymupdf

__all__ = ["PRODUCER", "OutputMetadata", "SourceMetadata",
           "merged_documents", "part_of_document", "read_metadata",
           "read_metadata_file", "whole_document", "write_metadata",
           "write_metadata_pymupdf"]

_log = logging.getLogger(__name__)

#: The producer of a PDF the app makes out of several.
PRODUCER = "PDFApps"

_DESCRIPTION = ("/Title", "/Author", "/Subject", "/Keywords")
# The entries ISO 32000-1 table 317 defines as strings: one of any other
# type is damage. /Trapped, a name, is copied like the keys of others. The
# order is that in which they take room.
_STRING_KEYS = (*_DESCRIPTION, "/CreationDate", "/ModDate", "/Creator",
                "/Producer")
# The second is a text in an encoding that pypdf does not know.
_TEXTS = (TextStringObject, ByteStringObject)
# As in /GTS_PDFXVersion, the mark of PDF/X.
_PDFX_PREFIX = "/GTS_PDFX"
# For one original, in all. Many keys can share one text, and every part that
# Split makes has a copy for each. In bytes, for a character can have four of
# them: pypdf writes each as four at most. The time this takes comes on top
# of _READING_SECONDS, and in Split the window waits for both; after 5 s,
# Windows says that it does not respond. An original made to use up the two
# comes close to that when split in 300 parts, so there is no room for a
# larger limit. In 32 PDFs of many programs there were 325 bytes at most.
_BYTES_LIMIT = 15_000
# For one original, and of processor time: metadata is not lost because the
# computer is busy with something else. In 270 PDFs of many programs it took
# 0.04 s at most.
_READING_SECONDS = 2
# Bytes of one stream, declared or decoded: the time does not interrupt pypdf
# while it decodes one, or reads an object of it. With this much, the slowest
# found take around half a second. In 32 PDFs of many programs, none of those
# read for the metadata had more than 3044.
_STREAM_LIMIT = 250_000


@dataclass(frozen=True)
class SourceMetadata:
    """What could be read from an original. The values belong to no
    document, so they outlive the reader."""

    info: dict[str, PdfObject]
    lang: PdfObject | None = None


@dataclass(frozen=True)
class OutputMetadata:
    """All a result will say: :func:`write_metadata` adds nothing."""

    info: dict[str, PdfObject]
    lang: PdfObject | None = None


# ── reading ──────────────────────────────────────────────────────────────

# The loggers of pypdf, each named after its module: all that can warn, also
# those that seem to have no part in reading metadata. The app's log file
# records every warning. One about a damaged object quotes it ("Expecting a
# NameObject for key but found '<the author>'"), and thousands of them push
# everything else out of the file. A test compares the list with the pypdf
# installed. It is not worked out here: pypdf loads its filters halfway
# through a reading, and the packaged app has no source files to search. A
# name loads no module, and one that some pypdf lacks does no harm.
_PYPDF_LOGGERS = (
    "pypdf._cmap", "pypdf._codecs._codecs", "pypdf._codecs._predictors",
    "pypdf._crypt_providers._cryptography",
    "pypdf._crypt_providers._pycryptodome", "pypdf._doc_common",
    "pypdf._encryption", "pypdf._page", "pypdf._page_labels", "pypdf._reader",
    "pypdf._text_extraction._layout_mode._fixed_width_page", "pypdf._utils",
    "pypdf._writer", "pypdf.actions._actions",
    "pypdf.annotations._non_markup_annotations", "pypdf.filters",
    "pypdf.generic._appearance_stream", "pypdf.generic._base",
    "pypdf.generic._data_structures", "pypdf.generic._files",
    "pypdf.generic._font", "pypdf.generic._image_inline",
    "pypdf.generic._image_xobject", "pypdf.generic._link",
    "pypdf.generic._utils")
# Per thread: a tool reading pages in another one keeps its warnings.
_silence = threading.local()


def _let_silence_reach(logger: logging.Logger) -> None:
    """Have ``logger`` ask ``_silence`` before it makes a record.

    Not a filter, which gets the record once made: a small file can have
    hundreds of thousands, and making them took two thirds of the reading.
    Nor a level, which holds for every thread.
    """
    enabled = logger.isEnabledFor

    def enabled_here(level: int) -> bool:
        return not getattr(_silence, "on", False) and enabled(level)

    logger.isEnabledFor = enabled_here  # type: ignore[method-assign]


for _name in _PYPDF_LOGGERS:
    _let_silence_reach(logging.getLogger(_name))


@contextlib.contextmanager
def _pypdf_silenced() -> Iterator[None]:
    before = getattr(_silence, "on", False)
    _silence.on = True
    try:
        yield
    finally:
        _silence.on = before


def _attempt(read: Callable[..., Any], *args: Any) -> Any:
    """What ``read`` returns; None if there is no such entry or pypdf cannot
    read it.

    Any ``Exception``: on damaged files pypdf raises PdfReadError,
    LimitReachedError (not a PdfReadError), AttributeError and others, and
    none of them is worth losing the user's save.
    """
    try:
        return read(*args)
    except KeyError:
        return None
    except Exception as exc:
        _log.warning("metadata left out, unreadable: %s", type(exc).__name__)
        return None


@contextlib.contextmanager
def _limited(reader: PdfReader) -> Iterator[None]:
    """Until it ends, ``reader`` raises for an object it has not read before,
    or that the file lacks, once ``_READING_SECONDS`` have passed.

    The time is checked where pypdf passes again and again when it takes
    long. Before it reads an object it looks for it among those it has read,
    also for each one of an object stream, all of which it reads for the sake
    of one. And for each stream with a wrong length, it goes through the table
    that says where each object is.
    """
    try:
        known, table = reader.resolved_objects, reader.xref
        find, reading = reader.cache_get_indirect_object, reader._known_objects
        # The size of a stream, and what each filter can make of it. Two
        # filters, for the object streams that Ghostscript writes in ASCII.
        decoding = pypdf.apply_configuration(
            pypdf.get_configuration().with_overwrites(
                maximum_declared_stream_length=_STREAM_LIMIT,
                zlib_maximum_output_length=_STREAM_LIMIT,
                lzw_maximum_output_length=_STREAM_LIMIT,
                run_length_maximum_output_length=_STREAM_LIMIT,
                ascii85_maximum_output_length=_STREAM_LIMIT,
                stream_filters_maximum_length=2))
    except (AttributeError, TypeError):
        # A pypdf without one of them: better no limit than no metadata.
        yield
        return
    before = set(reading)
    end = time.thread_time() + _READING_SECONDS

    def check_time() -> None:
        if time.thread_time() >= end:
            raise LimitReachedError("no more is read for the metadata")

    class Table(dict[int, dict[int, int]]):
        def __iter__(self) -> Iterator[int]:
            # Not in find_in_time alone: one object can hold many streams.
            check_time()
            return super().__iter__()

    def find_in_time(generation: int, idnum: int) -> PdfObject | None:
        # pypdf keeps None for an object that the file lacks, and still reads
        # every one that an object stream gives that number.
        if known.get((generation, idnum)) is None:
            check_time()
        return find(generation, idnum)

    # A repaired place still goes to the reader's own table: it shares the
    # inner dictionaries.
    reader.xref = Table(table)
    reader.cache_get_indirect_object = (  # type: ignore[method-assign]
        find_in_time)
    try:
        with decoding:
            yield
    finally:
        del reader.cache_get_indirect_object
        reader.xref = table
        # Or the tool could not read an object that was left halfway: pypdf
        # takes one it was reading when it failed for a loop.
        reading.intersection_update(before)


# pypdf reads a name as UTF-8 or, failing that, as GBK or, failing that, as
# Latin-1, and does not say which. /Raz#E3o, "Razão" in Latin-1, becomes
# "Raz鉶", and would be written as that.
_NOT_LATIN = re.compile("[^ -~À-ÖØ-öø-ɏ]")
_NOT_ASCII = re.compile("[^ -~]+")
# The letters with the same byte in every encoding of a Latin alphabet, of
# Windows or of ISO 8859 (but for "ó" in the disused part 4). Others are not:
# the byte of an "õ" may be a Hungarian "ő". In those of other alphabets, of
# Mac and of DOS the same byte is another letter.
_SAME_IN_ALL_LATIN = frozenset("ÄÉÓÖÜßäéóöü")


def _surely_read_right(name: str) -> bool:
    """Whether the original says what pypdf read, as far as can be told: a
    single accent is taken for that of a Latin alphabet. By the text alone,
    so a name in UTF-8 is refused too if it could be a wrong reading."""
    # Valid, but MuPDF saves "/ 7" as "/7", and then cannot read the Info.
    if name == "/":
        return False
    # A null ends a name, but not to pypdf, which takes "#7" for "#07" and
    # keeps the "#" of other bad escapes.
    if "#" in name or not name.isprintable():
        return False
    # Of the two bytes GBK reads as a Latin letter, the first is always 0xA8,
    # in Latin-1 a lone "¨". Anything else it has may be a wrong reading.
    if _NOT_LATIN.search(name.encode("gbk", "ignore").decode("gbk")):
        return False
    try:
        name.encode("latin-1").decode("gbk")
    except UnicodeEncodeError:
        return True
    except UnicodeDecodeError:
        # Latin-1 may be what was left. Two accents in a row would then be a
        # word in Cyrillic, Greek, Arabic or Hebrew.
        return _SAME_IN_ALL_LATIN.issuperset(_NOT_ASCII.findall(name))
    return True


class _ExactFloat(FloatObject):
    """pypdf writes a real with about eight significant decimals, and
    1234567.891 becomes 1234567.89."""

    def myrepr(self) -> str:
        # PDF has no exponents, hence not repr() alone.
        return format(Decimal(float.__repr__(self)), "f")


def _simple_value(value: Any) -> PdfObject | None:
    """A copy of ``value`` tied to no document if it is a text, a number, a
    boolean or a name that was surely read right; None if it is anything else,
    such as a page, which would bring its whole tree into the result."""
    if isinstance(value, _TEXTS):
        # From its bytes, which is what pypdf then writes: a date or a
        # text in an unknown encoding stays exactly as it was.
        return create_string_object(value.original_bytes)
    if isinstance(value, NameObject):
        return NameObject(value) if _surely_read_right(value) else None
    if isinstance(value, NumberObject):
        return NumberObject(value)
    if isinstance(value, FloatObject):
        return _ExactFloat(value)
    if isinstance(value, BooleanObject):
        return BooleanObject(value.value)
    return None


def _size(value: Any) -> int:
    """The bytes of a key or of a simple value, without going through a text;
    0 for any other value, whose text might be that of a whole page tree."""
    if isinstance(value, _TEXTS):
        return len(value.original_bytes)
    if isinstance(value, (str, NumberObject, FloatObject, BooleanObject)):
        return len(str(value).encode())
    return 0


class _Room:
    """What is left of ``_BYTES_LIMIT`` for one original."""

    def __init__(self) -> None:
        self._left = _BYTES_LIMIT

    def copy(self, key: str, value: Any) -> PdfObject | None:
        """What :func:`_simple_value` gives; None, too, if ``key`` and
        ``value`` do not fit."""
        # Before the value is copied, or a name checked: both go through all
        # of it, once for each key that shares it. So a name that is then
        # refused takes room too.
        size = _size(key) + _size(value)
        if size > self._left:
            return None
        self._left -= size
        return _simple_value(value)


def _values(info: DictionaryObject) -> Iterator[tuple[str, Any]]:
    """The entries of ``info`` that could be kept, in the order in which they
    take room: not those that pypdf cannot read, or may have read wrong, nor
    a field that should be a text and is not."""
    fields = [key for key in _STRING_KEYS if key in info]
    own = [key for key in info if key not in _STRING_KEYS]
    unreadable: Counter[str] = Counter()
    for key in filter(_surely_read_right, fields + own):
        try:
            value = info[key]
        except Exception as exc:
            # As in _attempt, but many keys give one line in the log.
            unreadable[type(exc).__name__] += 1
            continue
        if key not in _STRING_KEYS or isinstance(value, _TEXTS):
            yield str(key), value
    if unreadable:
        _log.warning("metadata left out, unreadable: %s", dict(unreadable))


def read_metadata(reader: PdfReader) -> SourceMetadata:
    """The Info entries and the ``/Lang`` of ``reader`` that can be read.

    ``reader`` is open and already decrypted; one that is closed or still
    locked gives no metadata. Never raises.
    """
    with _pypdf_silenced(), _limited(reader):
        info = _attempt(reader.trailer.__getitem__, "/Info")
        lang = _attempt(lambda: reader.root_object["/Lang"])
        room = _Room()
        lang = room.copy("/Lang", lang) if isinstance(lang, _TEXTS) else None
        if info is None or isinstance(info, NullObject):
            return SourceMetadata({}, lang)
        # A stream is a dictionary to pypdf, but an Info never is one: the
        # reference points to the wrong object.
        if (not isinstance(info, DictionaryObject)
                or isinstance(info, StreamObject)):
            _log.warning("metadata left out: the Info is a %s",
                         type(info).__name__)
            return SourceMetadata({}, lang)
        entries = {}
        for key, value in _values(info):
            copy = room.copy(key, value)
            if copy is not None:
                entries[key] = copy
        return SourceMetadata(entries, lang)


def read_metadata_file(path: str, password: str = "") -> SourceMetadata:
    """:func:`read_metadata` for a caller that has the original open with
    PyMuPDF only. ``password`` opens a locked file and is ignored otherwise.
    Never raises: a file pypdf cannot open gives no metadata."""
    with _pypdf_silenced():
        reader = _attempt(PdfReader, path)
        if reader is None:
            return SourceMetadata({})
        with reader:
            if reader.is_encrypted:
                decrypt_pypdf(reader, password)
            return read_metadata(reader)


# ── deciding ─────────────────────────────────────────────────────────────

def _now() -> datetime:
    """The clock, in one place for the tests of the tools to replace."""
    return datetime.now().astimezone()


def _pdf_date(moment: datetime) -> PdfObject:
    """``moment`` as in ISO 32000-1 7.9.4, with its offset from UTC if it
    has one."""
    zone = moment.strftime("%z")
    return TextStringObject(moment.strftime("D:%Y%m%d%H%M%S")
                            + (f"{zone[:3]}'{zone[3:5]}'" if zone else ""))


def _both_dates(now: datetime | None) -> dict[str, PdfObject]:
    date = _pdf_date(now or _now())
    return {"/CreationDate": date, "/ModDate": date}


def whole_document(source: SourceMetadata, *,
                   now: datetime | None = None) -> OutputMetadata:
    """For a result that is still the same document: every page, perhaps in
    another order, stamped, filled in or with other protection.

    ``now`` is the time of the save, the current one by default.
    """
    info = {key: value for key, value in source.info.items()
            if not key.startswith(_PDFX_PREFIX)}
    info["/ModDate"] = _pdf_date(now or _now())
    return OutputMetadata(info, source.lang)


def part_of_document(source: SourceMetadata, *,
                     now: datetime | None = None) -> OutputMetadata:
    """For a result with only some of the pages. It is often made to be sent
    to others, so it does not carry the creator, the dates or the private
    keys of the whole document."""
    info = {key: source.info[key] for key in (*_DESCRIPTION, "/Producer")
            if key in source.info}
    return OutputMetadata(info | _both_dates(now), source.lang)


def _shared(values: list[PdfObject | None]) -> PdfObject | None:
    """The first of ``values`` if all are equal, None otherwise. A missing or
    empty one equals nothing. Texts compare decoded, so the same title in
    PDFDocEncoding and in UTF-16 is one title."""
    first = values[0] if values else None
    if first and all(value == first for value in values):
        return first
    return None


def merged_documents(sources: Iterable[SourceMetadata], *,
                     now: datetime | None = None) -> OutputMetadata:
    """For a result made of several originals, which is a new document."""
    sources = list(sources)
    info: dict[str, PdfObject] = {}
    for key in _DESCRIPTION:
        value = _shared([source.info.get(key) for source in sources])
        if value is not None:
            info[key] = value
    info["/Producer"] = TextStringObject(PRODUCER)
    return OutputMetadata(info | _both_dates(now),
                          _shared([source.lang for source in sources]))


# ── writing ──────────────────────────────────────────────────────────────

def write_metadata(writer: PdfWriter, metadata: OutputMetadata) -> None:
    """Replace the Info and the ``/Lang`` of ``writer`` with ``metadata``.

    Any time before ``writer.write``, also after ``writer.encrypt``: pypdf
    encrypts on writing. ``writer`` started empty; the XMP of one that
    cloned a document is not removed here.
    """
    info = DictionaryObject()
    for key, value in metadata.info.items():
        info[NameObject(key)] = value
    # Not add_metadata, nor the public ``metadata`` setter that calls it:
    # they turn every value into a text, and the first also keeps the
    # "pypdf" a new writer has as its producer.
    writer._info = info
    root = writer.root_object
    root.pop("/Lang", None)
    if metadata.lang is not None:
        root[NameObject("/Lang")] = metadata.lang


def _source(value: PdfObject) -> str:
    """``value`` as a file spells it, in ASCII. pypdf escapes whatever could
    end a text or a name, so nothing an original says becomes more than the
    one value or key it was."""
    stream = BytesIO()
    value.write_to_stream(stream)
    return stream.getvalue().decode("ascii")


def _mupdf_keeps(value: PdfObject) -> bool:
    """False for a number MuPDF saves as another one, not as a rounded one.

    Measured with PyMuPDF 1.28.2: 2**63 becomes -2**63, 2**32 as a real
    becomes 0, and a real closer to 0 than single precision reaches becomes
    1. Below 2**-126 it loses more and more digits before that.
    """
    if isinstance(value, NumberObject):
        return -2**63 <= value < 2**63
    if isinstance(value, FloatObject):
        return value == 0 or 2**-126 <= abs(value) < 2**32
    return True


def write_metadata_pymupdf(
        doc: pymupdf.Document, metadata: OutputMetadata) -> None:
    """Replace the Info and the ``/Lang`` of ``doc`` with ``metadata``.

    A real is rounded to single precision, and a number that MuPDF would
    save as another one is left out.

    Save with ``garbage``, or an Info ``doc`` had before stays in the file
    with nothing pointing to it.
    """
    # Not set_metadata: it refuses the keys of others, drops an empty text
    # and changes control characters. Nor xref_set_key for each entry: to it
    # a "/" in a key is a path.
    info = doc.get_new_xref()
    doc.update_object(info, "<<" + "\n".join(
        f"{_source(NameObject(key))} {_source(value)}"
        for key, value in metadata.info.items() if _mupdf_keeps(value)) + ">>")
    doc.xref_set_key(-1, "Info", f"{info} 0 R")

    catalog = doc.pdf_catalog()
    present = doc.xref_get_keys(catalog)
    # PyMuPDF starts a document with an /Info in the catalog, where none
    # belongs, that names MuPDF as the producer. To a PDF, a null entry is a
    # missing one.
    if "Info" in present:
        doc.xref_set_key(catalog, "Info", "null")
    if metadata.lang is not None:
        doc.xref_set_key(catalog, "Lang", _source(metadata.lang))
    elif "Lang" in present:
        doc.xref_set_key(catalog, "Lang", "null")
