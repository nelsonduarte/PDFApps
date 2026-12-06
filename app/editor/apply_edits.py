"""PDFApps – pure edit-application dispatcher for the PDF editor.

This module holds the pure PDF/``pymupdf`` logic that applies a list of pending
edits to an already-open (and, if encrypted, already-authenticated)
``pymupdf.Document``. It performs NO file I/O (it does not open, save or reload
the document) and touches NO Qt / UI state (no ``QMessageBox``, no ``self``,
no ``self._status`` and no password prompts), so it can be unit-tested
headless. See ``TabEditar._run`` for the surrounding orchestration.

Extracted verbatim from ``TabEditar._run`` (R1 refactor). The per-edit branch
logic is a faithful copy of the original ``for e in self._pending:`` loop; the
only adaptations are:

* ``self._pending`` became the ``pending`` parameter;
* ``text_fit_warnings.append`` became result accumulation (plus an optional
  ``warn_fn`` callback that preserves the previous semantics);
* ``import pymupdf`` is done locally, mirroring how ``_run`` imported it.

``subset_fonts()`` stays here (not in ``_run``): the original ran it
unconditionally after the loop, gated on ``embedded_font``, operating solely
on ``doc`` with no Qt involvement — so it belongs to the pure edit-application
step. The order of operations therefore remains identical: apply edits ->
``subset_fonts`` -> (back in ``_run``) atomic write -> save -> reload.

Redactions go through :func:`app.redaction.redact_areas`, which removes and
then verifies; each returns a record, and every record gets its "final"
glyph snapshot once all the edits are applied (before ``subset_fonts``, so
the check of the written file covers what ``subset_fonts`` does too). The
caller passes the records to :func:`app.redaction.verify_saved` through the
``verify`` hook of the atomic write. Edits carry visible coordinates (the
canvas's space); ``redact`` is converted to the TextPage space here, the
other types are written as they come (their rotated-page conversion is for
1.15.4), and ``text_edit`` already carries TextPage coordinates: its old
text leaves through a strict redaction too, and a text edit on a rotated
page or with a ``/UserUnit`` other than 1 is refused.
"""

import logging
from dataclasses import dataclass, field

from app.editor.text_reinsert import _reinsert_edited_text
from app.page_geometry import (
    PageGeometry,
    UnsupportedPageGeometry,
    UserUnitUnsupported,
)
from app.page_write import preserve_rotate_keys
from app.redaction import redact_areas, take_final_snapshots


_log = logging.getLogger(__name__)


class EditPageGeometryUnsupported(UnsupportedPageGeometry):
    """:class:`UnsupportedPageGeometry` met by an edit: the editor's text
    adds that the edits are still pending and that removing that edit
    saves the others (review D12). The page numbers keep the tool's."""

    message_key = "edit.err.page_geometry_unsupported"


class EditUserUnitUnsupported(UserUnitUnsupported):
    """:class:`UserUnitUnsupported` met by an edit (review D12)."""

    message_key = "edit.err.user_unit_unsupported"


_FOR_THE_EDITOR = ((UserUnitUnsupported, EditUserUnitUnsupported),
                   (UnsupportedPageGeometry, EditPageGeometryUnsupported))


@dataclass
class ApplyResult:
    """Outcome of :func:`apply_pending_edits`.

    ``text_fit_warnings``: the edit dicts whose reinserted text could not keep
    its original size and had to be scaled below the legibility floor (S1). A
    non-empty list lets the caller raise a non-blocking heads-up after saving.

    ``embedded_font``: whether any ``text_edit`` re-embedded the original span
    font (i.e. whether ``subset_fonts`` was run). Exposed mainly for testing;
    the caller no longer needs it because subsetting already happened here.

    ``redaction_records``: one :class:`app.redaction.RedactionRecord` per
    removal (a ``redact`` edit, or the old text of a ``text_edit``), each
    with its final snapshot taken. When it is not empty, the caller must
    check the written file with :func:`app.redaction.verify_saved` before
    it replaces the destination. The records hold removed text in memory:
    never log them.
    """

    text_fit_warnings: list = field(default_factory=list)
    embedded_font: bool = False
    redaction_records: list = field(default_factory=list)


def apply_pending_edits(doc, pending, *, warn_fn=None) -> ApplyResult:
    """Apply ``pending`` edits to the already-open ``doc`` (pure; no I/O, no UI).

    ``doc``: an open ``pymupdf.Document`` (already authenticated if it was
    encrypted). This function mutates it in place and does NOT save or close it.

    ``pending``: the list of edit dicts (``TabEditar._pending``). Each carries a
    ``type`` and ``page`` plus type-specific keys, in the visible space of
    the page (the canvas's), except ``text_edit``, whose bbox and origin come
    from the TextPage. The dicts are read, never changed: on a refusal they
    stay pending as they were.

    ``warn_fn`` (optional): called with the offending edit dict when reinserted
    text had to be shrunk below the legibility floor. This preserves the
    previous ``warn_fn=text_fit_warnings.append`` behaviour for callers that
    want a live callback; the same edits are always accumulated into the
    returned :class:`ApplyResult` regardless.

    Returns an :class:`ApplyResult` with the accumulated text-fit warnings,
    the ``embedded_font`` flag and the redaction records.

    Raises :class:`app.page_geometry.PdfSafetyError` (a subclass) when a
    removal cannot be proven or a page cannot be handled safely: ``doc`` is
    then changed and must not be saved. A page it cannot handle is
    :class:`EditPageGeometryUnsupported` or :class:`EditUserUnitUnsupported`,
    whose texts say the edits are still pending. The raw ``/Rotate`` of
    every page touched is restored either way (an inherited rotation stays
    inherited).
    """
    import pymupdf

    result = ApplyResult()

    # Collector passed to ``_reinsert_edited_text``: always records into the
    # result (so the caller can read result.text_fit_warnings) AND forwards to
    # the caller's optional live callback, matching the old append semantics.
    def _collect_warning(edit):
        result.text_fit_warnings.append(edit)
        if warn_fn is not None:
            warn_fn(edit)

    edits = []
    for e in pending:
        if e.get("_existing") and e.get("type") != "delete_annot":
            continue  # already saved in the PDF
        edits.append(e)
    records = result.redaction_records
    try:
        with preserve_rotate_keys(doc, [e["page"] for e in edits]):
            result.embedded_font = _apply_each(pymupdf, doc, edits, records,
                                               _collect_warning)
            # Before subset_fonts: the check of the written file then
            # covers what subsetting does to the redacted pages.
            take_final_snapshots(doc, records)
            if result.embedded_font:
                # Subset the freshly embedded fonts to keep the file small.
                # Best-effort: never let optimisation abort a valid save.
                try:
                    doc.subset_fonts()
                except Exception:
                    _log.exception("subset_fonts after text edit failed")
    except (UserUnitUnsupported, UnsupportedPageGeometry) as exc:
        for base, editor_cls in _FOR_THE_EDITOR:
            if isinstance(exc, base) and not isinstance(exc, editor_cls):
                raise editor_cls(exc.page_index, exc.reason) from exc
        raise
    return result


def _apply_each(pymupdf, doc, edits, records, collect_warning):
    """The per-edit branches of :func:`apply_pending_edits`; returns
    whether a ``text_edit`` re-embedded its font."""
    geoms = {}
    embedded_font = False  # any text_edit that re-embedded its font
    for e in edits:
        pg = doc[e["page"]]
        if e["type"] == "redact":
            geom = geoms.get(e["page"])
            if geom is None:
                geom = geoms[e["page"]] = PageGeometry.from_page(pg)
            records.append(redact_areas(
                pg, [geom.rect_to_textpage(e["rect"])],
                fill=e.get("fill") or None))
        elif e["type"] == "text":
            fname = (e.get("font", "") or "").lower()
            if "times" in fname or "serif" in fname or "roman" in fname:
                fontname = "tiro"
            elif "mono" in fname or "courier" in fname or "consol" in fname:
                fontname = "cour"
            else:
                fontname = "helv"
            pg.insert_text(e["point"], e["text"], fontsize=e["size"],
                           color=e["color"], fontname=fontname)
        elif e["type"] in ("image", "signature"):
            pg.insert_image(e["rect"], filename=e["path"])
        elif e["type"] == "highlight":
            a = pg.add_highlight_annot(e["rect"]); a.set_colors(stroke=e["color"]); a.update()
        elif e["type"] == "note":
            pg.add_text_annot(e["point"], e["text"])
        elif e["type"] == "draw":
            # PyMuPDF's add_ink_annot expects a list of strokes, where
            # each stroke is a list of (x, y) float pairs — NOT a list
            # of pymupdf.Point. Passing Points raises
            # `ValueError: arg must be seq of seq of float pairs`.
            stroke = [(float(x), float(y))
                      for x, y in e.get("points", [])]
            if len(stroke) >= 2:
                annot = pg.add_ink_annot([stroke])
                annot.set_colors(stroke=e.get("color", (1, 0, 0)))
                annot.set_border(width=max(1, int(e.get("width", 2))))
                annot.update()
        elif e["type"] == "delete_annot":
            # Match by annot type + bbox (xref isn't stable across
            # the canvas-release / pymupdf.open round-trip used here).
            target_type = e.get("annot_type")
            target_bbox = e.get("bbox")
            if target_bbox is not None:
                target_rect = pymupdf.Rect(target_bbox)
                for annot in list(pg.annots() or []):
                    if (annot.type[0] == target_type
                            and abs(annot.rect.x0 - target_rect.x0) < 1
                            and abs(annot.rect.y0 - target_rect.y0) < 1):
                        pg.delete_annot(annot)
                        break
        elif e["type"] == "text_edit":
            # High-fidelity reinsertion: transparent redaction (no white
            # box) + insert_htmlbox preserving the original size, weight,
            # colour and — when the source font is embeddable — the exact
            # typeface, with a defensive base-14 fallback. See #147. The
            # removal is verified and recorded like a redaction.
            if _reinsert_edited_text(pymupdf, doc, pg, e,
                                     warn_fn=collect_warning, records=records):
                embedded_font = True
    return embedded_font
