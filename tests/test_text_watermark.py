"""Text watermark export: every page flattened, watermark baked in."""

from PySide6.QtGui import QFont
import pymupdf

from app.text_watermark_core import WatermarkSpec, flatten


def _red_pixels(page) -> int:
    pix = page.get_pixmap(alpha=False)
    s = pix.samples
    return sum(1 for i in range(0, len(s), pix.n)
               if s[i] > 200 and s[i + 1] < 80 and s[i + 2] < 80)


def test_flatten_bakes_watermark_and_leaves_no_text(qapp):
    src = pymupdf.open()
    for _ in range(2):
        src.new_page(width=300, height=200).insert_text((20, 100), "SECRET body")
    src[1].set_rotation(90)
    spec = WatermarkSpec("DRAFT\nCOPY", QFont().family(), 40, (1.0, 0.0, 0.0), 1.0, 20)

    done = []
    out = flatten(src, spec, 72, report=done.append)

    assert done == [1, 2]
    assert out.page_count == 2
    # The rotated page keeps the size it is shown at.
    assert [p.rect for p in out] == [p.rect for p in src]
    for page in out:
        assert page.get_text().strip() == ""   # the old text is gone
        assert len(page.get_images()) == 1     # one image, nothing else
        assert _red_pixels(page) > 100         # the watermark is in it
    assert _red_pixels(src[0]) == 0            # the source is untouched


def test_flatten_stops_when_cancelled(qapp):
    src = pymupdf.open()
    src.new_page()
    spec = WatermarkSpec("X", QFont().family(), 40, (0, 0, 0), 0.5, 20)
    assert flatten(src, spec, 72, should_cancel=lambda: True) is None
