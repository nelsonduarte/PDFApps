"""PDFApps – page_write: write onto a PDF page in VISIBLE coordinates.

The visible space is the one of ``page.rect`` (see ``app.page_geometry``).
PyMuPDF's writing APIs fall in three groups: annotations take TextPage
coordinates and need nothing more than the conversion; ``insert_text``
needs the conversion and ``rotate=`` the page's rotation, and ignores
``/UserUnit``; and the ``Shape`` drawing methods, ``insert_image``,
``insert_htmlbox`` and ``show_pdf_page`` land beside their target on a
rotated page with a shifted CropBox unless the page's rotation is set to 0
around the call, with ``rotate=`` the saved rotation. Measured on PyMuPDF
1.28.2 (``tests/test_page_write_visible.py``, ``tests/test_redact_areas.py``):
``insert_text`` and ``insert_htmlbox`` land in place and upright in the 8
combinations of rotation and CropBox with ``/UserUnit`` 1 (with another
``/UserUnit`` these functions refuse), ``insert_image`` and
``Shape.draw_quad`` in all 16 with ``/UserUnit`` 1 or 2, and all three on a
MediaBox that does not start at the origin. ``show_pdf_page`` was not
measured.

**Never use** :func:`rotation_zero` **on the viewer's shared document
handle.** Between the two ``set_rotation`` calls every reader of that handle
sees the page at 0 degrees, and ``set_rotation`` makes an inherited
``/Rotate`` explicit (the handle becomes dirty). Only on a Document private
to a save path, which no other thread uses.

Pure: no Qt, no other ``app`` module than ``app.page_geometry``, no I/O.
"""

import contextlib

from app.page_geometry import UnsupportedPageGeometry

__all__ = ["insert_htmlbox_visible", "insert_image_visible",
           "insert_text_visible", "preserve_rotate_keys", "rotation_zero"]


@contextlib.contextmanager
def rotation_zero(page):
    """Set the page's rotation to 0 for the block; yield the saved rotation.

    The rotation is restored in ``finally``, so an exception inside the
    block does not leave the page at 0 degrees. Pair it with
    :func:`preserve_rotate_keys`: ``set_rotation`` writes an explicit
    ``/Rotate`` where the page inherited one.
    """
    saved = page.rotation
    if saved:
        page.set_rotation(0)
    try:
        yield saved
    finally:
        if page.rotation != saved:
            page.set_rotation(saved)


def _own_rotate(doc, xref):
    """The page's own ``/Rotate`` as ``(kind, value)``, None if it has none.

    ``xref_get_key`` answers ``null`` both for a key that is absent and for
    one written as ``null``: only ``xref_get_keys`` tells them apart.
    """
    if "Rotate" not in doc.xref_get_keys(xref):
        return None
    return doc.xref_get_key(xref, "Rotate")


def _delete_key(doc, xref, key):
    """Take ``key`` out of the dictionary of object ``xref``.

    PyMuPDF has no call for this: ``xref_set_key`` with ``null`` writes the
    ``null``, and the file keeps it. So it is asked of MuPDF itself, through
    PyMuPDF's bindings.
    """
    doc.this.pdf_specifics().pdf_load_object(xref).pdf_dict_dels(key)


@contextlib.contextmanager
def preserve_rotate_keys(doc, page_indices):
    """Restore each page's raw ``/Rotate`` entry when the block ends.

    ``get_text`` and ``set_rotation`` turn an inherited ``/Rotate`` into an
    explicit one on the page. Restoring the raw value, or no key at all where
    there was none, gives the inheritance back: the page follows its
    ``/Pages`` node again. A ``null`` in place of the absent key would do for
    MuPDF only: PDFium and pypdf read it as 0 degrees. One that the page
    came with is a raw value like any other, and stays. Every page is
    restored even if one fails; the first failure is raised afterwards.
    """
    saved = []
    for index in dict.fromkeys(page_indices):
        xref = doc.page_xref(index)
        saved.append((xref, _own_rotate(doc, xref)))
    try:
        yield
    finally:
        first_error = None
        for xref, own in saved:
            try:
                if _own_rotate(doc, xref) != own:
                    if own is None:
                        _delete_key(doc, xref, "Rotate")
                    else:
                        doc.xref_set_key(xref, "Rotate", own[1])
            except Exception as exc:  # noqa: BLE001 - restore the others, then re-raise
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error


def _check(page, geom, kwargs):
    if "rotate" in kwargs:
        raise TypeError("rotate is set from the page's rotation")
    rect = page.rect
    size = ((geom.height, geom.width) if geom.rotation in (90, 270)
            else (geom.width, geom.height))
    if (page.rotation != geom.rotation
            or abs(rect.width - size[0]) > 0.01
            or abs(rect.height - size[1]) > 0.01):
        raise UnsupportedPageGeometry(page.number, "stale page geometry")


def insert_text_visible(page, geom, point, text, **kwargs):
    """``page.insert_text`` at a visible baseline point, upright on screen.

    No rotation toggle: ``insert_text`` lands right without it, so the
    page's ``/Rotate`` is not touched. Raises
    :class:`app.page_geometry.UserUnitUnsupported` where ``/UserUnit`` is
    not 1.
    """
    geom.require_unit_scale(page.number)
    _check(page, geom, kwargs)
    point_tp = geom.point_to_textpage(point)
    return page.insert_text(point_tp, text, rotate=geom.rotation, **kwargs)


def insert_image_visible(page, geom, rect, **kwargs):
    """``page.insert_image`` into a visible rectangle, upright on screen.

    Accepted with any ``/UserUnit`` (in place in all 16 combinations).
    """
    _check(page, geom, kwargs)
    rect_tp = geom.rect_to_textpage(rect)
    with rotation_zero(page) as rotation:
        return page.insert_image(rect_tp, rotate=rotation, **kwargs)


def insert_htmlbox_visible(page, geom, rect, html, **kwargs):
    """``page.insert_htmlbox`` into a visible rectangle, upright on screen.

    Refused where ``/UserUnit`` is not 1 (user decision 4 of 2026-12-03:
    no text on such pages in 1.15.3).
    """
    geom.require_unit_scale(page.number)
    _check(page, geom, kwargs)
    rect_tp = geom.rect_to_textpage(rect)
    with rotation_zero(page) as rotation:
        return page.insert_htmlbox(rect_tp, html, rotate=rotation, **kwargs)
