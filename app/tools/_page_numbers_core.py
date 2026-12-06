"""PDFApps – page numbers without the widget: find, replace and write them.

Pure: no Qt, no ``app.utils``, no ``app.i18n`` and no ``pymupdf`` import;
the functions take an open, authenticated PyMuPDF document or page. The
tool's tab (``app.tools.page_numbers``) gathers the options, asks the
questions and runs :func:`number_pages` in its worker.

Everything is placed in the visible space, the page as shown: the band
searched for old numbers and the new number sit at the visible edge
chosen, upright, on a rotated page too (PyMuPDF's ``get_text`` and
``insert_text`` work in the unrotated TextPage space, so both go through
``app.page_geometry``). An old number is removed with the tight band of
its line (:func:`app.redaction.tight_text_band`), strictly and verified,
under the app's white box: the line above it stays. Pages whose
``/UserUnit`` is not 1 are refused (``insert_text`` ignores it), as are
geometries ``PageGeometry`` refuses.
"""

import re

from app.page_geometry import PageGeometry
from app.page_write import insert_text_visible, preserve_rotate_keys
from app.redaction import (
    RedactionVerificationError,
    redact_areas,
    take_final_snapshots,
    tight_text_band,
    verify_saved,
)

__all__ = ["NUMBER_RE", "PageNumberReplaceUnverified", "band_height",
           "find_numbers", "label_point", "number_pages", "replace_numbers",
           "search_rect", "verify_numbers", "write_label"]

# What an existing page number looks like: "7", "7 / 12", "Page 7 of 12"
# in the languages of the tool's templates.
NUMBER_RE = re.compile(
    r"^\s*(?:\d+\s*(?:/\s*\d+)?|"
    r"(?:page|página|pagina|seite|stránka)\s+\d+(?:\s+(?:of|de|sur|von|di|van)\s+\d+)?)\s*$",
    re.IGNORECASE,
)
_WHITE = (1, 1, 1)


class PageNumberReplaceUnverified(RedactionVerificationError):
    """Replacing an old page number could not be proven: nothing is saved,
    and the message tells the user they can number again and keep the old
    numbers (answer No to the replace question)."""

    message_key = "tool.page_numbers.err.replace_unverified"


def band_height(font_size):
    """Height of the band searched for old numbers, in points."""
    return max(50, font_size * 4)


def _visible_size(geom):
    if geom.rotation in (90, 270):
        return geom.height, geom.width
    return geom.width, geom.height


def _horizontal(direction):
    return abs(direction[0] - 1.0) <= 1e-3 and abs(direction[1]) <= 1e-3


def search_rect(geom, top, band_h):
    """The band at the visible top (or bottom) edge, in the TextPage space
    where ``get_text`` takes its clip."""
    width, height = _visible_size(geom)
    visible = (0, 0, width, band_h) if top else (0, height - band_h,
                                                  width, height)
    return geom.rect_to_textpage(visible)


def _span_band(geom, span):
    """The tight band of a span, from its metrics in the visible space,
    returned in the TextPage space."""
    origin = span.get("origin")
    band = tight_text_band(
        geom.rect_to_visible(span["bbox"]),
        geom.point_to_visible(origin) if origin else None,
        float(span.get("size") or 0), span.get("ascender"),
        span.get("descender"))
    return geom.rect_to_textpage(band)


def find_numbers(page, *, top, band_h):
    """The old page numbers at the chosen visible edge of ``page``.

    Returns the tight band (TextPage space, a tuple) of each span that
    reads as a page number, on lines whose visible direction is (1, 0):
    text running another way is not a page number this tool wrote, and
    its band would not fit it. Raises
    :class:`app.page_geometry.UserUnitUnsupported` where ``/UserUnit`` is
    not 1 and :class:`app.page_geometry.UnsupportedPageGeometry` where the
    geometry is refused: the page could not be numbered either.
    """
    geom = PageGeometry.from_page(page)
    geom.require_unit_scale(page.number)
    bands = []
    for block in page.get_text("dict", clip=search_rect(geom, top, band_h)
                               ).get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            if not _horizontal(geom.dir_to_visible(line.get("dir", (1, 0)))):
                continue
            for span in line.get("spans", []):
                text = span.get("text", "").strip()
                if text and NUMBER_RE.match(text):
                    bands.append(_span_band(geom, span))
    return bands


def replace_numbers(page, bands):
    """Remove the old numbers under ``bands`` (TextPage space) and paint
    the app's white box over them; returns the redaction record.

    Strict: a glyph the band only touched must stay. A removal that cannot
    be proven is a :class:`PageNumberReplaceUnverified`; the page may be
    half changed and must not be saved.
    """
    try:
        return redact_areas(page, bands, fill=_WHITE, strict=True)
    except RedactionVerificationError as exc:
        raise PageNumberReplaceUnverified(exc.page_index, exc.checks) from exc


def label_point(geom, label, font_size, pos_code):
    """The visible baseline point of ``label`` at ``pos_code`` (``"bc"``:
    bottom centre, ``"tl"``: top left...). The width is estimated at half
    the font size per character."""
    width, height = _visible_size(geom)
    margin = max(18, font_size + 8)
    text_width = len(label) * font_size * 0.5
    y = margin if pos_code[0] == "t" else height - margin + font_size * 0.3
    if pos_code[1] == "l":
        x = margin
    elif pos_code[1] == "c":
        x = (width - text_width) / 2
    else:
        x = width - margin - text_width
    return (x, y)


def write_label(page, label, font_size, pos_code):
    """Write ``label`` at ``pos_code``, upright as the page is shown."""
    geom = PageGeometry.from_page(page)
    insert_text_visible(page, geom, label_point(geom, label, font_size,
                                                pos_code),
                        label, fontsize=font_size, fontname="helv",
                        color=(0, 0, 0))


def number_pages(doc, *, pages, labels, font_size, pos_code, replace=(),
                 report=None, should_cancel=None):
    """Replace the old numbers, then write the new ones; ``doc`` changes.

    ``replace``: ``(page_index, bands)`` pairs from :func:`find_numbers`.
    ``pages`` and ``labels``: the pages to number, in order, and the text
    of each. ``report(done, label)`` is called after each page written
    (``label`` is None: the caller words the progress); ``should_cancel()``
    is asked before each page. Returns the redaction records, each with
    its "final" snapshot taken after every number is written, or None when
    cancelled. The raw ``/Rotate`` of every page touched is restored.
    """
    replace = list(replace)
    records = []
    touched = [index for index, _bands in replace] + list(pages)
    with preserve_rotate_keys(doc, touched):
        for index, bands in replace:
            if should_cancel is not None and should_cancel():
                return None
            records.append(replace_numbers(doc[index], bands))
        for done, (index, label) in enumerate(zip(pages, labels), start=1):
            if should_cancel is not None and should_cancel():
                return None
            write_label(doc[index], label, font_size, pos_code)
            if report is not None:
                report(done, None)
        # After the numbers (review M-5): the written file must match the
        # page as saved, new number included.
        try:
            take_final_snapshots(doc, records)
        except RedactionVerificationError as exc:
            raise PageNumberReplaceUnverified(exc.page_index,
                                              exc.checks) from exc
    return records


def verify_numbers(path, records, *, password=None):
    """:func:`app.redaction.verify_saved` for the page numbers' file, with
    the tool's own refusal."""
    try:
        verify_saved(path, records, password=password)
    except RedactionVerificationError as exc:
        raise PageNumberReplaceUnverified(exc.page_index, exc.checks) from exc
