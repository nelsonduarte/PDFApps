"""In-memory PDFs for the redaction tests (library only, nothing on disk).

The #5152 constructions are raw content streams for PyMuPDF 1.28.2: the
quote operators ``'`` and ``"`` after a ``Td`` make ``apply_redactions``
move the target, or other text, instead of only removing the target.
``QUOTE_AFFECTED`` lists those where the plain library recipe (redact
"SECRET" with ``fill=False``, ``apply_redactions(images=2, graphics=1,
text=0)``) leaves text displaced or still in the file; ``QUOTE_CLEAN``
those where it does not. Measured on 1.28.2, Windows, 2026-12-05.
PyMuPDF 2.x fixed #5152 and #5180, so the pages of both redact cleanly
there: ``QUOTES_MOVE`` says which of the two the installed one is.

``app.quote_rewrite`` rewrites the quote operators before the redaction,
so the ``QUOTE_AFFECTED`` pages now pass through ``redact_areas`` on
either; the checks alone refuse them on 1.28.2 with ``normalize=False``.

``QUOTE_UNSURE`` is a page the rewrite leaves alone (an inline image is a
doubt of its tokenizer) and the library then redacts wrongly on both, for
different reasons (#5152 on 1.28.2, #5201 on 2.x). ``REFUSED`` is refused
by one of the app's own checks, whatever the library does: the source of a
refusal for the tests of what a refusal does.
"""

import io
import logging
import math
from contextlib import contextmanager

import pymupdf
from pypdf import PdfReader
from pypdf.generic import ContentStream, StreamObject

HEAD = b"BT /helv 12 Tf "

# True on PyMuPDF 1.28.2, which Python 3.10 keeps (requirements.txt): the
# redaction moves the text of #5152 and #5180. Fixed in 2.x.
QUOTES_MOVE = pymupdf.pymupdf_version_tuple < (2,)

QUOTE_AFFECTED = {
    # the issue's recipe: SECRET drawn by ' after TL and Td, moved by 20 pt
    "quote_last": HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td (SECRET) ' ET",
    "quote_tail": HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td (SECRET) ' (Tail) ' ET",
    "dquote_tail": HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td 0 0 (SECRET) \" (Tail) ' ET",
    "dquote_spacing": HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td 3 1 (SECRET) \" (Tail) ' ET",
    "quote_big_td": HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -100 Td (SECRET) ' (Tail) ' ET",
    # SECRET pushed above the page: seen only with an infinite clip
    "quote_up_off_page": HEAD + b"72 400 Td 20 TL (Line1) Tj 0 250 Td (SECRET) ' ET",
    "quote_tm": HEAD + b"20 TL 1 0 0 1 72 700 Tm (Line1) Tj 1 0 0 1 72 660 Tm (SECRET) ' (Tail) ' ET",
    "quote_before_target": HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td (Line2) ' T* (SECRET) Tj ET",
    "target_tj_then_quote": HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td (SECRET) Tj (Line2) ' ET",
    "quote_other_bt": (b"BT /helv 12 Tf 72 700 Td (SECRET) Tj ET "
                       b"BT /helv 12 Tf 72 600 Td 20 TL (Line2) Tj 0 -40 Td (Line3) ' ET"),
}

QUOTE_CLEAN = {
    "tj": HEAD + b"72 700 Td (Line1) Tj 0 -40 Td (SECRET) Tj 0 -20 Td (Tail) Tj ET",
    "tj_array": HEAD + b"72 700 Td (Line1) Tj 0 -40 Td [(SEC) -20 (RET)] TJ 0 -20 Td (Tail) Tj ET",
    "t_star": HEAD + b"72 700 Td 20 TL (Line1) Tj T* T* (SECRET) Tj T* (Tail) Tj ET",
    "quote_after_td_upper": HEAD + b"72 700 Td (Line1) Tj 0 -20 TD (SECRET) ' (Tail) ' ET",
    "dquote_after_td_upper": HEAD + b"72 700 Td (Line1) Tj 0 -20 TD 0 0 (SECRET) \" (Tail) ' ET",
    "dquote_spacing_td_upper": HEAD + b"72 700 Td (Line1) Tj 0 -20 TD 2 1 (SECRET) \" (Tail) ' ET",
    "quote_td_upper_tail_tj": HEAD + b"72 700 Td (Line1) Tj 0 -20 TD (SECRET) ' T* (Tail) Tj ET",
}

# A one-pixel inline image away from the text: the tokenizer of
# app._content_tokens refuses inline images, and the rewrite with it.
INLINE_IMAGE = b"q 10 0 0 10 300 300 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \x80 EI Q "
# SECRET is the middle of a string, for #5201, and a quote operator after a
# Td follows, for #5152.
QUOTE_SPLIT = HEAD + b"72 700 Td 20 TL (Line1) Tj 0 -40 Td [(A SECRET b)] TJ (Tail) ' ET"
QUOTE_UNSURE = INLINE_IMAGE + QUOTE_SPLIT

# The /Alt of other text still says SECRET once it is removed (V6).
REFUSED = (b"/Figure <</Alt (SECRET)>> BDC " + HEAD + b"72 600 Td (Tail) Tj ET EMC "
           + HEAD + b"72 700 Td (SECRET) Tj ET")

# #5180: text placed only by the CTM moves when an earlier BT is redacted.
CTM_ONLY = (b"BT /helv 12 Tf 72 700 Td (SECRET) Tj ET "
            b"q 1 0 0 1 20 170 cm BT /helv 12 Tf (Next) Tj ET Q")

# (rotation, shifted CropBox, UserUnit): the 16 geometries.
GEOMETRIES = [(rot, crop, unit) for rot in (0, 90, 180, 270)
              for crop in (False, True) for unit in (1, 2)]


def geometry_id(geometry):
    rot, crop, unit = geometry
    return f"rot{rot}-{'crop' if crop else 'full'}-uu{unit}"


def set_resource(doc, page, key, value):
    """Set ``/Resources/<key>`` whether the page's resources are direct or
    an indirect object."""
    kind, val = doc.xref_get_key(page.xref, "Resources")
    if kind == "xref":
        doc.xref_set_key(int(val.split()[0]), key, value)
    else:
        doc.xref_set_key(page.xref, "Resources/" + key, value)


def stream_doc(content, *, width=612, height=792, prepare=None):
    """One page whose only content stream is ``content`` (helv as /helv);
    ``prepare(doc, page)`` then adds resources or annotations."""
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    page.insert_font(fontname="helv")
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, content)
    doc.xref_set_key(page.xref, "Contents", f"{xref} 0 R")
    if prepare is not None:
        prepare(doc, doc[0])
    return doc


def split_stream_doc(first, second):
    """One page with ``/Contents`` as an array of two streams."""
    doc = stream_doc(first)
    page = doc[0]
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, second)
    doc.xref_set_key(page.xref, "Contents",
                     f"[{page.get_contents()[0]} 0 R {xref} 0 R]")
    return doc


def geometry_doc(rotation, crop, unit, words=(("SECRET", (150, 300)),
                                             ("Other", (330, 560)))):
    """A 600 x 800 page with ``words`` written before the CropBox
    [100 100 500 700], the ``/UserUnit`` and the rotation are set."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    for text, point in words:
        page.insert_text(point, text, fontsize=14)
    if crop:
        page.set_cropbox(pymupdf.Rect(100, 100, 500, 700))
    if unit != 1:
        doc.xref_set_key(page.xref, "UserUnit", str(unit))
    if rotation:
        page.set_rotation(rotation)
    return doc


def media_offset_doc(rotation, words=(("SECRET", (150, 300)),)):
    """A 600 x 800 page whose MediaBox is [50 50 650 850], rotated."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    doc.xref_set_key(page.xref, "MediaBox", "[50 50 650 850]")
    page = doc[0]
    for text, point in words:
        page.insert_text(point, text, fontsize=14)
    if rotation:
        page.set_rotation(rotation)
    return doc


def own_rotate(doc, index=0):
    """Whether the page's own dictionary has ``/Rotate``, a written ``null``
    included: ``xref_get_key`` cannot tell that one from an absent key."""
    return "Rotate" in doc.xref_get_keys(doc.page_xref(index))


def inherit_rotate(doc, value):
    """``doc`` with ``value`` as the ``/Rotate`` of its ``/Pages`` node and
    no such key on its first page, not even a ``null``; reopened from bytes
    so nothing is cached. Returns ``(doc, pages_xref)``."""
    xref = doc.page_xref(0)
    entry = "/Rotate " + doc.xref_get_key(xref, "Rotate")[1]
    source = doc.xref_object(xref, compressed=True)
    assert source.count(entry) == 1
    doc.update_object(xref, source.replace(entry, ""))
    pages = int(doc.xref_get_key(xref, "Parent")[1].split()[0])
    doc.xref_set_key(pages, "Rotate", value)
    doc = pymupdf.open("pdf", doc.tobytes())
    assert not own_rotate(doc)
    return doc, pages


def first_page_as_read(data):
    """The first page of ``data`` for two readers that take a ``null`` on
    the page for 0 degrees: whether its own dictionary has ``/Rotate`` and
    its rotation (pypdf), and its size as shown (PDFium)."""
    from pypdf import PdfReader
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtPdf import QPdfDocument
    reader = PdfReader(io.BytesIO(data))
    # before .pages, which copies onto each page what it inherits
    page = reader.trailer["/Root"]["/Pages"]["/Kids"][0].get_object()
    own = "/Rotate" in page
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    pdfium = QPdfDocument()
    pdfium.load(buffer)
    assert pdfium.status() == QPdfDocument.Status.Ready, pdfium.error()
    size = pdfium.pagePointSize(0)
    pdfium.close()
    return own, reader.pages[0].rotation, (size.width(), size.height())


def inherited_rotate_doc(value, *, words=(("SECRET", (100, 100)),
                                          ("Other", (300, 400))),
                         content=None):
    """A page without its own ``/Rotate`` whose ``/Pages`` node has
    ``value`` (its text: ``words``, or the stream ``content``); reopened
    from bytes so nothing is cached. Returns ``(doc, pages_xref)``."""
    if content is None:
        doc = pymupdf.open()
        page = doc.new_page(width=600, height=800)
        for text, point in words:
            page.insert_text(point, text, fontsize=12)
    else:
        doc = stream_doc(content, width=600, height=800)
    return inherit_rotate(doc, value)


def raw_rotate_doc(value):
    """A 600 x 800 page whose own ``/Rotate`` is the raw ``value``."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((100, 100), "SECRET", fontsize=12)
    doc.xref_set_key(page.xref, "Rotate", value)
    return doc


def indirect_value_doc(key, value):
    """A 600 x 800 page whose ``key`` points to an object holding ``value``."""
    doc = pymupdf.open()
    page = doc.new_page(width=600, height=800)
    page.insert_text((100, 100), "SECRET", fontsize=12)
    xref = doc.get_new_xref()
    doc.update_object(xref, value)
    doc.xref_set_key(page.xref, key, f"{xref} 0 R")
    return doc


def form_doc(content, *, depth=1):
    """A page drawn entirely by a Form XObject (``show_pdf_page`` of a page
    of another document with ``content``), nested ``depth`` times."""
    doc = stream_doc(content)
    for _ in range(depth):
        outer = pymupdf.open()
        page = outer.new_page(width=612, height=792)
        page.show_pdf_page(page.rect, doc, 0)
        doc = outer
    return doc


def actualtext_inline_doc():
    return stream_doc(b"/Span <</ActualText (SECRET)>> BDC " + HEAD
                      + b"72 700 Td (SECRET) Tj ET EMC "
                      + HEAD + b"72 600 Td (Other) Tj ET")


def actualtext_utf16_doc():
    return stream_doc(b"/Span <</ActualText <FEFF00530045004300520045005400>>> BDC "
                      + HEAD + b"72 700 Td (SECRET) Tj ET EMC "
                      + HEAD + b"72 600 Td (Other) Tj ET")


def actualtext_properties_doc(*, indirect=False):
    """``/Span /P0 BDC`` with ``/P0`` in ``/Resources /Properties``; with
    ``indirect`` the ActualText string is an object of its own."""
    def prepare(doc, page):
        if indirect:
            text = doc.get_new_xref()
            doc.update_object(text, "(SECRET)")
            prop = doc.get_new_xref()
            doc.update_object(prop, f"<</ActualText {text} 0 R>>")
            set_resource(doc, page, "Properties", f"<</P0 {prop} 0 R>>")
        else:
            set_resource(doc, page, "Properties",
                         "<</P0 <</ActualText (SECRET)>>>>")
    return stream_doc(b"/Span /P0 BDC " + HEAD + b"72 700 Td (SECRET) Tj ET EMC "
                      + HEAD + b"72 600 Td (Other) Tj ET", prepare=prepare)


def unrelated_actualtext_doc():
    """``/ActualText (banana)`` on one line, a lone "a" on another."""
    return stream_doc(b"/Span <</ActualText (banana)>> BDC " + HEAD
                      + b"72 700 Td (banana) Tj ET EMC "
                      + HEAD + b"72 600 Td (a) Tj ET")


PLAIN = HEAD + b"72 700 Td (SECRET) Tj ET " + HEAD + b"72 600 Td (Other) Tj ET"


def annotated_doc(kind):
    """``PLAIN`` with one annotation or widget, over SECRET (visible
    y 80 to 96 at x 72 to 121) unless the kind ends in ``_far``."""
    def prepare(doc, page):
        if kind == "note":
            page.add_text_annot((80, 82), "a comment")
        elif kind == "note_far":
            page.add_text_annot((400, 400), "a comment")
        elif kind == "freetext":
            page.add_freetext_annot(pymupdf.Rect(60, 80, 300, 110),
                                    "Free words", fontsize=11)
        elif kind in ("highlight", "highlight_comment"):
            annot = page.add_highlight_annot(pymupdf.Rect(72, 88, 120, 104))
            if kind == "highlight_comment":
                annot.set_info(content="a comment")
                annot.update()
        elif kind == "stamp_without_contents":
            # the appearance still reads APPROVED
            annot = page.add_stamp_annot(pymupdf.Rect(60, 70, 200, 110), stamp=0)
            doc.xref_set_key(annot.xref, "Contents", "null")
        elif kind in ("widget", "widget_empty"):
            widget = pymupdf.Widget()
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            widget.field_name = "field"
            widget.rect = pymupdf.Rect(70, 85, 200, 105)
            widget.field_value = "" if kind == "widget_empty" else "VALUE"
            page.add_widget(widget)
        else:
            raise ValueError(kind)
    return stream_doc(PLAIN, prepare=prepare)


def ocg_doc(*, under):
    """SECRET visible, and "HIDDENTXT" in an optional content group that is
    off: under the area when ``under``, elsewhere if not."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    off = doc.add_ocg("Off", on=False)
    page.insert_text((72, 92), "SECRET", fontsize=12)
    page.insert_text((72, 92) if under else (72, 300), "HIDDENTXT",
                     fontsize=12, oc=off)
    page.insert_text((72, 400), "Other", fontsize=12)
    return doc


def image_doc(pixels_per_point=1):
    """A full-page image under SECRET and "Other"."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    size = pymupdf.IRect(0, 0, round(612 * pixels_per_point),
                         round(792 * pixels_per_point))
    pix = pymupdf.Pixmap(pymupdf.csRGB, size, False)
    pix.set_rect(pix.irect, (90, 140, 200))
    page.insert_image(page.rect, pixmap=pix)
    page.insert_text((72, 92), "SECRET", fontsize=12)
    page.insert_text((72, 300), "Other", fontsize=12)
    return doc


def private_data_doc():
    """``PLAIN`` with a ``/Thumb`` image and a ``/PieceInfo`` dictionary."""
    def prepare(doc, page):
        thumb = doc.get_new_xref()
        doc.update_object(thumb, "<</Width 1/Height 1/ColorSpace/DeviceGray"
                                 "/BitsPerComponent 8>>")
        doc.update_stream(thumb, b"\x00")
        doc.xref_set_key(page.xref, "Thumb", f"{thumb} 0 R")
        doc.xref_set_key(page.xref, "PieceInfo",
                         "<</App <</Private (SECRET)>>>>")
    return stream_doc(PLAIN, prepare=prepare)


class _Raise(logging.Handler):
    def emit(self, record):
        raise ValueError(f"pypdf did not read it all: {record.getMessage()}")


@contextmanager
def _whole_or_error():
    """pypdf gives what it can read of a damaged stream and only logs that
    there was more; a search in that would miss text and say nothing."""
    log, handler = logging.getLogger("pypdf"), _Raise(logging.WARNING)
    log.addHandler(handler)
    try:
        yield
    finally:
        log.removeHandler(handler)


def _may_draw(stream):
    """A page's content stream has no entry to know it by, so any stream
    that does not say it is something else counts (``/N``: a colour
    profile)."""
    return (stream.get("/Type", "/XObject") in ("/XObject", "/Pattern")
            and stream.get("/Subtype", "/Form") == "/Form"
            and "/N" not in stream)


def _shown_strings(stream, reader):
    """The strings the text operators of ``stream`` show, end to end."""
    shown = []
    for operands, operator in ContentStream(stream, reader, "bytes").operations:
        if operator == b"TJ":
            shown += [item for item in operands[-1] if isinstance(item, bytes)]
        elif operator in (b"Tj", b"'", b'"'):
            shown.append(operands[-1])
    return b"".join(shown)


def searchable_bytes(data):
    """All that the file ``data`` holds where a word can be looked for: its
    own bytes, every object as pypdf reads it, every stream decoded, and the
    strings each stream shows, joined in order.

    The last is for a word written in pieces, one string or one operator per
    letter: it is in the file and on the page, and in no stream in one piece,
    so a search in the streams alone finds nothing whether it was removed or
    not. It holds character codes, which are the letters in the one-byte fonts
    of these documents. pypdf reads it, and not ``app``, whose redaction is
    what the tests check. A stream that cannot be read raises.
    """
    reader = PdfReader(io.BytesIO(data))
    found = [data]
    for number in range(1, reader.trailer["/Size"]):
        obj = reader.get_object(number)
        found.append(repr(obj).encode())
        if isinstance(obj, StreamObject):
            with _whole_or_error():
                found.append(obj.get_data())
                if _may_draw(obj):
                    found.append(_shown_strings(obj, reader))
    return b"\n".join(found)


def gray_render(page):
    """Grey render at zoom 1 without annotations, as the module renders."""
    return page.get_pixmap(matrix=pymupdf.Identity, colorspace=pymupdf.csGRAY,
                           alpha=False, annots=False)


def pixels(pix):
    """Rows of grey values of a one-channel pixmap."""
    data = pix.samples
    return [data[y * pix.stride:y * pix.stride + pix.width]
            for y in range(pix.height)]


def count_dark(rows, box=None, *, level=128):
    """Pixels darker than ``level``, inside ``box`` (x0, y0, x1, y1, ends
    exclusive, clamped) or on the whole page."""
    height = len(rows)
    width = len(rows[0]) if rows else 0
    if box is None:
        x0, y0, x1, y1 = 0, 0, width, height
    else:
        x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
        x1, y1 = min(width, int(box[2])), min(height, int(box[3]))
    return sum(1 for y in range(y0, y1) for v in rows[y][x0:x1] if v < level)


def changed_outside(before, after, box, *, limit=48):
    """Pixels that changed by more than ``limit`` outside ``box``."""
    x0, y0, x1, y1 = (int(v) for v in box)
    count = 0
    for y, (rb, ra) in enumerate(zip(before, after)):
        if rb == ra:
            continue
        for x, (p, q) in enumerate(zip(rb, ra)):
            if abs(p - q) > limit and not (x0 <= x < x1 and y0 <= y < y1):
                count += 1
    return count


def grow(box, margin):
    """A float box grown by ``margin`` and rounded outwards to pixels."""
    return (math.floor(box[0]) - margin, math.floor(box[1]) - margin,
            math.ceil(box[2]) + margin, math.ceil(box[3]) + margin)
