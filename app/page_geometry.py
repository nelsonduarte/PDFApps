"""PDFApps – page_geometry: the visible page space and the TextPage space.

Pure arithmetic over a PyMuPDF page: it reads ``page.rect``,
``page.rotation``, the page boxes and a few raw dictionary keys, and imports
neither Qt, nor ``pymupdf``, nor any other ``app`` module, so it sits at the
bottom of the dependency graph next to ``app.pdf_io``.

Two spaces:

* **visible**: the space of ``page.rect``, already rotated, origin at the top
  left of the page as shown, scaled by ``/UserUnit``. The editor canvas works
  here: ``_rect_to_pdf`` only divides by the zoom and clips to ``page.rect``.
  If the canvas ever moves to another box, the canvas and this module
  diverge.
* **TextPage**: not rotated, origin at the CropBox corner, scaled by
  ``/UserUnit``. The space of ``get_text``, ``search_for`` and every
  ``add_*_annot``.

The matrix R (TextPage to visible) is built from ``page.rect`` and
``page.rotation``. The CropBox offset and ``/UserUnit`` do not enter it: both
spaces already have the origin at the CropBox corner and the scale.

Do NOT use ``page.rotation_matrix`` or ``page.derotation_matrix`` for
TextPage boxes: they ignore ``/UserUnit`` (with ``/UserUnit 2`` and
``/Rotate 90`` a box multiplied by ``rotation_matrix`` covers 0 of the 1600
pixels of its glyphs, and 1600 with R). For an annotation's ``annot.rect``
read back, the right matrix IS ``page.rotation_matrix``, because
``annot.rect`` applies ``derotation_matrix`` and the two UserUnit errors
cancel: that is :func:`annot_rect_to_visible`. Two inputs, two matrices; do
not mix them.

``page.rotation`` and the raw ``/Rotate`` are two readings of the same data
on purpose: PyMuPDF 1.28.2 reports ``rotation`` 0 for ``/Rotate 45`` while
``page.rect`` comes out rotated, so :meth:`PageGeometry.from_page` and
:func:`right_angle_rotation` read the raw key too and refuse any page where
they disagree.
"""

import math
import re
from dataclasses import dataclass

__all__ = ["PageGeometry", "PdfSafetyError", "UnsupportedPageGeometry",
           "UserUnitUnsupported", "annot_rect_to_visible",
           "right_angle_rotation"]

# Size check between page.rect and the boxes, in points.
_ABS_TOL = 0.01
# MuPDF keeps boxes as 32-bit floats: on a very large page (big /UserUnit)
# the absolute error of a product grows with its size.
_REL_TOL = 1e-5
_INDIRECT = re.compile(r"\s*(\d+)\s+(\d+)\s+R\s*$")
_NUMBER = re.compile(r"\s*[+-]?(\d+\.?\d*|\.\d+)\s*$")
# A /Parent chain or an indirect value deeper than this is malformed.
_MAX_DEPTH = 64


class PdfSafetyError(Exception):
    """The app refuses to write a page, because it could not trust the result.

    Deliberately NOT a ``ValueError``: ``show_error`` routes by type, and
    compress's ``except ValueError`` would report it as a harmless outcome
    (the same rule as ``WrongPasswordError``). ``page_index`` is 0-based;
    the message names ``page_index + 1``. Messages never carry page text.

    ``message_key`` is the translation key ``show_error`` shows, with
    ``page`` (1-based) as its only placeholder; each subclass names its
    own, and every one is checked against ``app/translations.json`` by
    ``tests/test_i18n_safety_keys.py``.
    """

    message_key = "tool.err.redaction_unverified"

    def __init__(self, page_index, reason=""):
        self.page_index = page_index
        self.reason = reason
        text = f"page {page_index + 1}"
        if reason:
            text += ": " + reason
        super().__init__(text)


class UnsupportedPageGeometry(PdfSafetyError):
    """``/Rotate`` not a multiple of 90, or boxes PyMuPDF reads incoherently."""

    message_key = "tool.err.page_geometry_unsupported"


class UserUnitUnsupported(PdfSafetyError):
    """Text cannot be written where ``/UserUnit`` is not 1: ``insert_text``
    and ``insert_htmlbox`` ignore it."""

    message_key = "tool.err.user_unit_unsupported"


class _Unreadable(Exception):
    pass


def _value_kind(text):
    text = text.strip()
    if text == "null" or not text:
        return "null", "null"
    if _INDIRECT.match(text):
        return "xref", text
    if _NUMBER.match(text):
        return "number", text
    return "other", text


def _raw_number(doc, xref, key):
    """The number stored under ``key`` in object ``xref``, following indirect
    references; None when the key is absent. Raises _Unreadable for anything
    that is not a number (a name, a string, a broken reference)."""
    kind, value = doc.xref_get_key(xref, key)
    for _ in range(_MAX_DEPTH):
        if kind != "xref":
            break
        match = _INDIRECT.match(value)
        if match is None:
            raise _Unreadable(f"{key} {value}")
        kind, value = _value_kind(doc.xref_object(int(match.group(1)),
                                                  compressed=True))
    else:
        raise _Unreadable(f"{key}: reference chain too deep")
    if kind == "null":
        return None
    if kind in ("int", "float", "number"):
        try:
            return float(value)
        except ValueError:
            raise _Unreadable(f"{key} {value}") from None
    raise _Unreadable(f"{key} {value}")


def _effective_rotate(doc, page_xref):
    """The raw ``/Rotate`` of the page, or the one it inherits through the
    ``/Parent`` chain (0 when no node has one)."""
    xref = page_xref
    for _ in range(_MAX_DEPTH):
        value = _raw_number(doc, xref, "Rotate")
        if value is not None:
            return value
        kind, parent = doc.xref_get_key(xref, "Parent")
        match = _INDIRECT.match(parent) if kind == "xref" else None
        if match is None:
            return 0.0
        xref = int(match.group(1))
    raise _Unreadable("Rotate: /Parent chain too deep")


def _checked_rotation(page, raw_rotate):
    """``raw_rotate`` (read by :func:`_effective_rotate`) as 0, 90, 180 or
    270, or :class:`UnsupportedPageGeometry`."""
    index = page.number
    if not (math.isfinite(raw_rotate) and raw_rotate == int(raw_rotate)
            and int(raw_rotate) % 90 == 0):
        raise UnsupportedPageGeometry(index, f"/Rotate {raw_rotate:g}")
    rotation = int(raw_rotate) % 360
    if rotation != page.rotation:
        raise UnsupportedPageGeometry(
            index, f"/Rotate {raw_rotate:g} read as {page.rotation!r}")
    return rotation


def right_angle_rotation(page):
    """The page's rotation, 0, 90, 180 or 270: its own ``/Rotate`` or the
    one it inherits, read raw and checked against ``page.rotation``.

    Raises :class:`UnsupportedPageGeometry`, with the reasons
    :meth:`PageGeometry.from_page` gives, for a ``/Rotate`` that cannot be
    read, is not a multiple of 90, or disagrees with ``page.rotation``.
    Unlike ``from_page`` it looks at nothing else (``/UserUnit``, boxes):
    a rotation does not depend on them.
    """
    try:
        raw_rotate = _effective_rotate(page.parent, page.xref)
    except _Unreadable as exc:
        raise UnsupportedPageGeometry(page.number,
                                      f"unreadable {exc}") from None
    return _checked_rotation(page, raw_rotate)


def _close(a, b):
    return abs(a - b) <= max(_ABS_TOL, _REL_TOL * max(abs(a), abs(b)))


def _apply(m, x, y):
    a, b, c, d, e, f = m
    return (x * a + y * c + e, x * b + y * d + f)


def _apply_rect(m, rect):
    x0, y0, x1, y1 = (float(v) for v in rect)
    pts = [_apply(m, x, y) for x in (x0, x1) for y in (y0, y1)]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _invert(m):
    a, b, c, d, e, f = m
    det = a * d - b * c
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(e * ia + f * ic), -(e * ib + f * id_))


@dataclass(frozen=True)
class PageGeometry:
    """The geometry of one page, enough to map between the two spaces.

    ``width`` and ``height`` are the page's size in the TextPage space (not
    rotated); ``page.rect`` has them swapped at 90 and 270 degrees.
    """

    rotation: int
    width: float
    height: float
    user_unit: float

    @classmethod
    def from_page(cls, page):
        """Read and validate; raises :class:`UnsupportedPageGeometry`.

        Refused: a ``/Rotate`` (own or inherited, read raw) that is not a
        number multiple of 90 or that disagrees with ``page.rotation``; a
        ``/UserUnit`` that is not a positive number; and a ``page.rect`` that
        is not the visible CropBox (cut by the MediaBox) times the UserUnit,
        with the sides swapped at 90 and 270 degrees.
        """
        index = page.number
        doc = page.parent
        # Both keys are read before either is checked, as before
        # right_angle_rotation existed: an unreadable /UserUnit is still
        # the reason given on a page whose /Rotate is also wrong.
        try:
            raw_rotate = _effective_rotate(doc, page.xref)
            raw_unit = _raw_number(doc, page.xref, "UserUnit")
        except _Unreadable as exc:
            raise UnsupportedPageGeometry(index, f"unreadable {exc}") from None
        rotation = _checked_rotation(page, raw_rotate)
        unit = 1.0 if raw_unit is None else raw_unit
        if not (math.isfinite(unit) and unit > 0):
            raise UnsupportedPageGeometry(index, f"/UserUnit {unit:g}")

        vr = page.rect
        if not (_close(vr.x0, 0.0) and _close(vr.y0, 0.0)):
            raise UnsupportedPageGeometry(index, "page.rect origin")
        if rotation in (90, 270):
            width, height = vr.height, vr.width
        else:
            width, height = vr.width, vr.height
        if not (width > 0 and height > 0
                and math.isfinite(width) and math.isfinite(height)):
            raise UnsupportedPageGeometry(index, "empty page.rect")

        # page.cropbox: x as stored, y flipped about the MediaBox top;
        # page.mediabox: as stored. Measured with a MediaBox at (50, 50).
        crop, media = page.cropbox, page.mediabox
        box_w = min(crop.x1, media.x1) - max(crop.x0, media.x0)
        box_h = min(crop.y1, media.y1 - media.y0) - max(crop.y0, 0.0)
        if not (box_w > 0 and box_h > 0):
            raise UnsupportedPageGeometry(index, "empty CropBox")
        if not (_close(width, box_w * unit) and _close(height, box_h * unit)):
            raise UnsupportedPageGeometry(index, "page.rect against the boxes")
        return cls(rotation, float(width), float(height), float(unit))

    def to_visible(self):
        """R as six numbers (a, b, c, d, e, f): TextPage to visible."""
        w, h = self.width, self.height
        if self.rotation == 90:
            return (0.0, 1.0, -1.0, 0.0, h, 0.0)
        if self.rotation == 180:
            return (-1.0, 0.0, 0.0, -1.0, w, h)
        if self.rotation == 270:
            return (0.0, -1.0, 1.0, 0.0, 0.0, w)
        return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

    def to_textpage(self):
        """~R: visible to TextPage."""
        return _invert(self.to_visible())

    def point_to_textpage(self, point):
        return _apply(self.to_textpage(), float(point[0]), float(point[1]))

    def point_to_visible(self, point):
        return _apply(self.to_visible(), float(point[0]), float(point[1]))

    def rect_to_textpage(self, rect):
        """Normalized (x0, y0, x1, y1)."""
        return _apply_rect(self.to_textpage(), rect)

    def rect_to_visible(self, rect):
        return _apply_rect(self.to_visible(), rect)

    def dir_to_visible(self, direction):
        """A direction (``line["dir"]``) through the linear part of R only."""
        a, b, c, d, _e, _f = self.to_visible()
        dx, dy = float(direction[0]), float(direction[1])
        return (dx * a + dy * c, dx * b + dy * d)

    def require_unit_scale(self, page_index):
        """Raise :class:`UserUnitUnsupported` unless ``/UserUnit`` is 1."""
        if self.user_unit != 1.0:
            raise UserUnitUnsupported(page_index,
                                      f"/UserUnit {self.user_unit:g}")


def annot_rect_to_visible(page, rect):
    """``annot.rect`` (or a widget's ``rect``) read back, in visible space.

    Uses ``page.rotation_matrix``, not R: see the module docstring.
    """
    return _apply_rect(tuple(page.rotation_matrix), rect)
