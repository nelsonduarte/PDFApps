"""PDFApps – text watermark: drawing and flattening, no widgets.

The viewer's preview (``_SelectCanvas.paintEvent``) and the export
(:func:`flatten`) both draw with :func:`paint_watermark`, in PDF points,
so the exported pages look as the preview did.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter

from app.page_image import render_page_image

_ANGLE = -45.0     # degrees: the text rises from left to right
_JPEG_QUALITY = 90


@dataclass(frozen=True)
class WatermarkSpec:
    text: str
    family: str
    size: int        # points
    color: tuple     # (r, g, b), 0.0-1.0 (ColorPickerButton's format)
    opacity: float   # 0.0-1.0
    gap: int         # points between copies, along and across the rows


def paint_watermark(p: QPainter, w: float, h: float,
                    spec: WatermarkSpec) -> None:
    """Tile ``spec.text`` diagonally over a ``w`` x ``h`` page.

    The painter's units must be PDF points: the caller scales it to the
    page. The font is sized in pixels of those units, not in points, so
    the layout does not depend on the DPI of the device painted on.
    """
    font = QFont(spec.family)
    font.setPixelSize(max(1, int(spec.size)))
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    block = QFontMetricsF(font).size(0, spec.text)
    bw, bh = block.width(), block.height()
    step_x, step_y = bw + spec.gap, bh + spec.gap
    # Rotated about the page centre, the tiles must still reach the corners.
    radius = math.hypot(w, h) / 2
    rows = math.ceil(radius / step_y)
    cols = math.ceil(radius / step_x) + 1

    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setOpacity(spec.opacity)
    p.setPen(QColor.fromRgbF(*spec.color))
    p.setFont(font)
    p.translate(w / 2, h / 2)
    p.rotate(_ANGLE)
    for row in range(-rows, rows + 1):
        shift = (row % 2) * step_x / 2   # brick pattern
        y = row * step_y - bh / 2
        for col in range(-cols, cols + 1):
            x = col * step_x + shift - bw / 2
            p.drawText(QRectF(x, y, bw, bh), Qt.AlignmentFlag.AlignCenter,
                       spec.text)
    p.restore()


def flatten(doc, spec: WatermarkSpec, dpi: int, report=None,
            should_cancel=None):
    """A new ``pymupdf.Document``: each page of ``doc`` as one image, at
    ``dpi``, with the watermark painted into it.

    Nothing of the original page survives as text, vector or annotation,
    so the watermark cannot be lifted off it. Returns None once
    ``should_cancel()`` is true. ``report(done)`` after each page.
    """
    import pymupdf

    out = pymupdf.open()
    try:
        for i, page in enumerate(doc):
            if should_cancel is not None and should_cancel():
                out.close()
                return None
            w, h = page.rect.width, page.rect.height
            # annots=True: highlights, stamps and form fields are baked in
            # too, as the page shows them.
            img = render_page_image(page, dpi / 72, 1.0, annots=True)
            img = img.convertToFormat(QImage.Format.Format_RGB32)
            p = QPainter(img)
            p.scale(img.width() / w, img.height() / h)
            paint_watermark(p, w, h, spec)
            p.end()
            data = QByteArray()
            buf = QBuffer(data)
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            # quality by keyword: tests/test_redaction_guards.py reads a
            # third positional argument of any .save() as PyMuPDF's clean.
            img.save(buf, "JPEG", quality=_JPEG_QUALITY)
            buf.close()
            new = out.new_page(width=w, height=h)
            new.insert_image(new.rect, stream=bytes(data))
            if report is not None:
                report(i + 1)
    except BaseException:
        out.close()
        raise
    return out
