"""PDFApps – redaction: remove content under rectangles, and prove it.

:func:`redact_areas` is meant to be the one function behind every redaction
the app makes (the editor's Redact mode, the removal step of a text edit and
the page-number replace mode). It takes rectangles in the TextPage space
(see ``app.page_geometry``), removes what is under them, optionally paints
the app's own box, and then checks the page before and after. Anything that
does not add up raises :class:`RedactionVerificationError` (or
:class:`RedactionOverAnnotations`), so the caller saves nothing: there is no
"save anyway". :func:`verify_saved` repeats the comparison on the written
file, before it replaces the destination.

What is compared (``V1`` to ``V7`` in the exceptions' ``checks``):

* each glyph of the page content before the redaction is classed by the
  redaction rectangles: its centre inside one, it must go; its box touching
  one, it may go (MuPDF removes partly covered glyphs, and keeps some); else
  it must stay. Glyphs are compared by character and baseline origin, within
  ``POSITION_TOLERANCE``, never by font name.
* V1: a glyph that must go is still there, in place. V2: a glyph appears
  that was not there before (a redaction adds no text; PyMuPDF 1.28.2's
  #5152 moves the target instead of removing it, and only V2 and V3 see
  it: :func:`redact_areas` first rewrites the ``'`` and ``"`` operators
  that trigger it, see ``app.quote_rewrite``, and these checks refuse
  what that rewrite leaves alone). V3: a glyph that must stay moved or
  vanished. V4 (``strict``): a glyph that may go vanished.
* V5: rendered in grey at zoom 1 without annotations, a pixel outside the
  rectangles and the boxes of the glyphs that may or must go (plus
  ``RENDER_MASK_MARGIN`` pixels) changed by more than
  ``RENDER_DIFF_THRESHOLD`` levels. The threshold is not calibrated on real
  PDFs yet.
* V6: a run of at least ``MIN_HIDDEN_RUN`` removed characters (no spaces)
  is still readable in an ``/ActualText``, ``/Alt`` or ``/E`` string of the
  page's content streams, of its Form XObjects (recursively), or of a
  ``/Properties`` entry of their resources.
* V7: an annotation with ``/Contents`` or with text in its appearance (an
  appearance that cannot be read counts as text), or a widget with a value,
  survives over a rectangle (compared in the visible space through
  ``page.rotation_matrix``).

The glyph snapshots run the page CONTENT only, with an infinite clip: text
pushed off the page by #5152 is seen, and annotation appearances are not
glyphs of the page (a FreeText under the area is removed with it; V7 deals
with annotations). They are taken in the visible space and never toggle the
page's rotation.

Known blind spots (what passes the checks yet may still hold removed
content; documented, not promised): text drawn as vector paths, text inside
images (``images=2`` blanks the pixels under the area, unchecked), content of
optional content groups that are off (not extracted before or after), text
inside tiling patterns, content MuPDF does not interpret (the same engine
redacts and checks), the position and width of the glyphs that remain
(a ``TJ`` shift tells the width of what was removed), ``/ActualText``
shorter than ``MIN_HIDDEN_RUN`` or in an encoding not read here
(PDFDocEncoding is read as Latin-1), the structure tree, metadata,
bookmarks, attachments, JavaScript and page labels. ``/Thumb`` and
``/PieceInfo`` of a redacted page are deleted. A Form XObject the page stops
drawing after the redaction is emptied when nothing but the structure tree
points to it (review I-3); one that another page or an annotation still
draws keeps its content, on show there.

Known false refusals (the checks fail closed): an image under the area
whose pixels are larger than ``RENDER_MASK_MARGIN`` (``images=2`` blanks
every image pixel the area touches, so the change spills outside: V5), and
an ``/ActualText`` that spans removed and kept glyphs (MuPDF maps its
characters onto the glyphs left: V2).

Pure: no Qt, no ``app.utils``; ``pymupdf`` is imported inside functions.
The removed text lives only in :attr:`RedactionRecord.removed`, which is
kept out of every ``repr`` and every message: never log it.
"""

import math
import re
from array import array
from bisect import bisect_left
from dataclasses import dataclass, field

from app._content_tokens import read_string
from app.form_xobjects import (
    _REF,
    _empty_orphan_forms,
    _form_xrefs,
    _resolve_source,
    _resource_owners,
    _resources_key,
)
from app.page_geometry import PageGeometry, PdfSafetyError, annot_rect_to_visible
from app.page_write import preserve_rotate_keys, rotation_zero
from app.quote_rewrite import CUT_FROM_MUPDF, normalize_quote_operators

__all__ = [
    "MAY_GO",
    "MUST_GO",
    "MUST_STAY",
    "CharSnapshot",
    "RedactionOverAnnotations",
    "RedactionRecord",
    "RedactionVerificationError",
    "RenderSnapshot",
    "annotations_over",
    "check_chars",
    "classify",
    "hidden_text_leaks",
    "hidden_texts",
    "page_view",
    "redact_areas",
    "removed_runs",
    "render_changes_outside",
    "snapshot_chars",
    "snapshot_render",
    "take_final_snapshots",
    "tight_text_band",
    "verify_saved",
]

POSITION_TOLERANCE = 0.5
RENDER_DIFF_THRESHOLD = 48
RENDER_MASK_MARGIN = 2
MIN_HIDDEN_RUN = 3

MUST_GO, MAY_GO, MUST_STAY = 0, 1, 2

_WS = b"\x00\t\n\x0c\r "
_HIDDEN_KEY = re.compile(
    rb"/(?:ActualText|Alt|E)(?=[\x00\t\n\x0c\r ()<>\[\]{}/%]|\Z)")
_INDIRECT_AT = re.compile(rb"(\d+)\s+(\d+)\s+R(?![^\x00\t\n\x0c\r ()<>\[\]{}/%])")


class RedactionVerificationError(PdfSafetyError):
    """The redaction of a page could not be proven; nothing may be saved.

    ``checks`` names every check that failed (``V1`` to ``V7``, or
    ``saved``, ``password``, ``final``, ``private`` for :func:`verify_saved`,
    or ``error`` when the redaction or a check raised something else: the
    document may be half changed, so that is a refusal too); ``check`` is
    the first.
    """

    message_key = "tool.err.redaction_unverified"

    def __init__(self, page_index, checks, reason=""):
        self.checks = tuple(checks)
        self.check = self.checks[0] if self.checks else ""
        super().__init__(page_index, reason or
                         f"redaction not verified ({', '.join(self.checks)})")


class RedactionOverAnnotations(RedactionVerificationError):
    """V7: a comment with text or a filled form field is over the area.

    The app cannot remove a form field, so on a filled one this is a
    refusal with no remedy inside the app until 1.15.4: the message must
    not tell the user to remove them first.
    """

    message_key = "tool.err.redaction_annotations"


def _refusal(index, check, exc):
    # The class name only: a library message may quote the page's text,
    # and nothing removed may reach a message or the log (D10).
    return RedactionVerificationError(
        index, (check,), f"{type(exc).__name__} while checking the page")


class CharSnapshot:
    """The glyphs of a page, compactly: one character each (whitespace
    left out), six 32-bit floats each (origin x, y, then the box), and a
    flag where a space or a new line came before the glyph."""

    __slots__ = ("breaks", "chars", "coords")

    def __init__(self, chars, coords, breaks):
        self.chars = tuple(chars)
        self.coords = coords if isinstance(coords, array) else array("f", coords)
        self.breaks = bytes(breaks)
        if (len(self.coords) != 6 * len(self.chars)
                or len(self.breaks) != len(self.chars)):
            raise ValueError("inconsistent snapshot")

    @classmethod
    def from_glyphs(cls, glyphs):
        """From ``(char, origin, bbox[, break_before])`` tuples."""
        chars, coords, breaks = [], array("f"), bytearray()
        for g in glyphs:
            chars.append(g[0])
            coords.extend((g[1][0], g[1][1], *g[2]))
            breaks.append(1 if (g[3] if len(g) > 3 else True) else 0)
        return cls(chars, coords, breaks)

    def __len__(self):
        return len(self.chars)

    def __repr__(self):
        return f"CharSnapshot({len(self.chars)} glyphs)"

    def origin(self, i):
        return self.coords[6 * i], self.coords[6 * i + 1]

    def bbox(self, i):
        o = 6 * i + 2
        return tuple(self.coords[o:o + 4])


@dataclass(frozen=True)
class RenderSnapshot:
    width: int
    height: int
    stride: int
    samples: bytes = field(repr=False)


@dataclass
class RedactionRecord:
    """What :func:`redact_areas` did on one page.

    ``rects`` are the TextPage rectangles. ``removed`` holds the runs of
    removed characters V6 looks for again in the saved file: memory only.
    ``final`` is the glyph snapshot the saved page must match; set it with
    :func:`take_final_snapshots` once every edit of the save is applied.
    """

    page_index: int
    rects: tuple
    removed: tuple = field(default=(), repr=False)
    final: "CharSnapshot | None" = field(default=None, repr=False)


# ── snapshots ────────────────────────────────────────────────────────────

def snapshot_chars(page):
    """The page content's glyphs in the visible space.

    Runs only the content stream (no annotations) into a text device whose
    page is infinite: ``Page.get_text`` would run the annotations too, and
    a text page the size of the page drops what lies outside it.
    """
    import pymupdf
    mupdf = pymupdf.mupdf
    flags = (pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES
             & ~pymupdf.TEXT_MEDIABOX_CLIP)
    fz_page = page.this
    if isinstance(fz_page, mupdf.PdfPage):
        fz_page = fz_page.super()
    inf = pymupdf.INFINITE_RECT()
    stext = mupdf.FzStextPage(mupdf.FzRect(inf.x0, inf.y0, inf.x1, inf.y1))
    device = mupdf.fz_new_stext_device(stext, mupdf.FzStextOptions(flags))
    try:
        mupdf.fz_run_page_contents(fz_page, device, mupdf.FzMatrix(),
                                   mupdf.FzCookie())
    finally:
        mupdf.fz_close_device(device)
    raw = pymupdf.TextPage(stext).extractRAWDICT()
    chars, coords, breaks = [], array("f"), bytearray()
    for block in raw.get("blocks", ()):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", ()):
            pending = True
            for span in line.get("spans", ()):
                for ch in span.get("chars", ()):
                    c = ch.get("c", "")
                    if not c or c.isspace():
                        pending = True
                        continue
                    chars.append(c)
                    coords.extend((*ch["origin"], *ch["bbox"]))
                    breaks.append(1 if pending else 0)
                    pending = False
    return CharSnapshot(chars, coords, breaks)


def snapshot_render(page):
    """Grey render at zoom 1, annotations left out (the visible space)."""
    import pymupdf
    pix = page.get_pixmap(matrix=pymupdf.Identity, colorspace=pymupdf.csGRAY,
                          alpha=False, annots=False)
    return RenderSnapshot(pix.width, pix.height, pix.stride, bytes(pix.samples))


def page_view(page, chars=None, render=None):
    """What the page shows, comparable with ``==``: every glyph (character,
    origin, box, break) and every grey pixel. ``chars`` and ``render`` are
    snapshots of the page already taken, if any."""
    chars = snapshot_chars(page) if chars is None else chars
    render = snapshot_render(page) if render is None else render
    return chars.chars, chars.coords.tobytes(), chars.breaks, render


# ── V1 to V4 ─────────────────────────────────────────────────────────────

def classify(snapshot, rects):
    """MUST_GO, MAY_GO or MUST_STAY for each glyph against visible ``rects``."""
    out = bytearray(len(snapshot))
    co = snapshot.coords
    for i in range(len(snapshot)):
        x0, y0, x1, y1 = co[6 * i + 2], co[6 * i + 3], co[6 * i + 4], co[6 * i + 5]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        cls = MUST_STAY
        for rx0, ry0, rx1, ry1 in rects:
            if rx0 <= cx <= rx1 and ry0 <= cy <= ry1:
                cls = MUST_GO
                break
            if x0 < rx1 and x1 > rx0 and y0 < ry1 and y1 > ry0:
                cls = MAY_GO
        out[i] = cls
    return bytes(out)


def _match(before, after, tol=POSITION_TOLERANCE):
    """Pair each glyph of ``after`` with an unused glyph of ``before`` of the
    same character whose origin is within ``tol``. Returns two flag arrays:
    ``kept`` (per ``before`` glyph) and ``known`` (per ``after`` glyph)."""
    groups = {}
    for i, c in enumerate(before.chars):
        groups.setdefault(c, []).append(i)
    bco = before.coords
    xs = {}
    for c, idx in groups.items():
        idx.sort(key=lambda i: bco[6 * i])
        xs[c] = [bco[6 * i] for i in idx]
    kept = bytearray(len(before))
    known = bytearray(len(after))
    aco = after.coords
    for j, c in enumerate(after.chars):
        idx = groups.get(c)
        if not idx:
            continue
        ax, ay = aco[6 * j], aco[6 * j + 1]
        keys = xs[c]
        k = bisect_left(keys, ax - tol)
        while k < len(idx) and keys[k] <= ax + tol:
            i = idx[k]
            if not kept[i] and abs(bco[6 * i + 1] - ay) <= tol:
                kept[i] = 1
                known[j] = 1
                break
            k += 1
    return bytes(kept), bytes(known)


def check_chars(before, after, rects, *, strict=False):
    """V1 to V4. Returns ``(failed_checks, classes, kept)``."""
    classes = classify(before, rects)
    kept, known = _match(before, after)
    failed = []
    if any(cls == MUST_GO and k for cls, k in zip(classes, kept)):
        failed.append("V1")
    if not all(known):
        failed.append("V2")
    if any(cls == MUST_STAY and not k for cls, k in zip(classes, kept)):
        failed.append("V3")
    if strict and any(cls == MAY_GO and not k for cls, k in zip(classes, kept)):
        failed.append("V4")
    return failed, classes, kept


def removed_runs(before, kept):
    """Runs of removed characters, cut at every space, line break and kept
    glyph; only those of at least ``MIN_HIDDEN_RUN`` characters."""
    runs, current = [], []
    for i, c in enumerate(before.chars):
        if kept[i] or (before.breaks[i] and current):
            if len(current) >= MIN_HIDDEN_RUN:
                runs.append("".join(current))
            current = []
        if not kept[i]:
            current.append(c)
    if len(current) >= MIN_HIDDEN_RUN:
        runs.append("".join(current))
    return tuple(runs)


# ── V5 ───────────────────────────────────────────────────────────────────

def _mask_boxes(rects, before, classes, width, height):
    boxes = []
    sources = list(rects) + [before.bbox(i) for i, cls in enumerate(classes)
                             if cls != MUST_STAY]
    m = RENDER_MASK_MARGIN
    for x0, y0, x1, y1 in sources:
        if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
            continue
        bx0 = max(0, math.floor(x0) - m)
        by0 = max(0, math.floor(y0) - m)
        bx1 = min(width, math.ceil(x1) + m)
        by1 = min(height, math.ceil(y1) + m)
        if bx1 > bx0 and by1 > by0:
            boxes.append((bx0, by0, bx1, by1))
    return boxes


def render_changes_outside(before, after, boxes):
    """How many pixels changed by more than ``RENDER_DIFF_THRESHOLD``
    outside ``boxes`` (pixel rectangles, end exclusive)."""
    if (before.width, before.height) != (after.width, after.height):
        return before.width * before.height or 1
    w, limit = before.width, RENDER_DIFF_THRESHOLD
    sb, sa = before.samples, after.samples
    count = 0
    for y in range(before.height):
        ob, oa = y * before.stride, y * after.stride
        if sb[ob:ob + w] == sa[oa:oa + w]:
            continue
        spans = sorted((x0, x1) for x0, y0, x1, y1 in boxes if y0 <= y < y1)
        start = 0
        for x0, x1 in spans + [(w, w)]:
            if x0 > start:
                rb, ra = sb[ob + start:ob + x0], sa[oa + start:oa + x0]
                if rb != ra:
                    count += sum(1 for p, q in zip(rb, ra) if abs(p - q) > limit)
            start = max(start, x1)
    return count


# ── V6 ───────────────────────────────────────────────────────────────────

def _decode_text(value):
    if value.startswith(b"\xfe\xff"):
        return value[2:].decode("utf-16-be", "replace")
    if value.startswith(b"\xff\xfe"):
        return value[2:].decode("utf-16-le", "replace")
    if value.startswith(b"\xef\xbb\xbf"):
        return value[3:].decode("utf-8", "replace")
    return value.decode("latin-1")


def _strings_after_hidden_keys(data, resolve=None):
    """Decoded strings after ``/ActualText``, ``/Alt`` and ``/E`` in raw
    bytes (a stream or an object's source); None for one that cannot be
    read. A byte scan, not the tokenizer: inline images do not stop it.
    ``resolve(xref)`` returns an indirect value's source, for dictionaries
    outside content streams (``/ActualText 5 0 R``)."""
    out = []
    for match in _HIDDEN_KEY.finditer(data):
        pos = match.end()
        while pos < len(data) and data[pos] in _WS:
            pos += 1
        ref = _INDIRECT_AT.match(data, pos)
        if ref is not None:
            if resolve is None:
                out.append(None)
                continue
            target = resolve(int(ref.group(1))).strip()
            if target[:1] not in b"(<" or target[:2] == b"<<":
                out.append(None)
                continue
            data_at, at = target, 0
        else:
            head = data[pos:pos + 2]
            if not head or head[:1] not in b"(<" or head == b"<<":
                continue
            data_at, at = data, pos
        try:
            value, _end = read_string(data_at, at)
        except ValueError:
            out.append(None)
            continue
        out.append(_decode_text(value))
    return out


def _hidden_sources(doc, page):
    """Raw bytes V6 reads: the page's content streams, every Form XObject it
    reaches through ``/Resources /XObject`` (nested, direct or indirect),
    and the ``/Properties`` entries of those resources."""
    sources = [doc.xref_stream(x) or b"" for x in page.get_contents()]
    for owner, inherit in _resource_owners(doc, page):
        if owner != page.xref:
            sources.append(doc.xref_stream(owner) or b"")
        text = _resolve_source(doc, *_resources_key(doc, owner, "Properties",
                                                    inherit))
        if text:
            raw = text.encode("latin-1", "replace")
            sources.append(raw)
            for _name, ref in _REF.findall(raw):
                sources.append(doc.xref_object(int(ref), compressed=True)
                               .encode("latin-1", "replace"))
    return sources


def hidden_texts(doc, page):
    """Every ``/ActualText``, ``/Alt`` and ``/E`` string V6 can see, decoded;
    None stands for one that could not be read."""
    def resolve(xref):
        return doc.xref_object(xref, compressed=True).encode("latin-1",
                                                            "replace")

    out = []
    for data in _hidden_sources(doc, page):
        out.extend(_strings_after_hidden_keys(data, resolve))
    return out


def _fold(text):
    return "".join(text.split()).casefold()


def hidden_text_leaks(texts, runs):
    """V6: does a removed run appear in a hidden string (or a hidden string
    of ``MIN_HIDDEN_RUN`` characters or more inside a removed run)? An
    unreadable hidden string counts as a leak when anything was removed."""
    folded_runs = [_fold(r) for r in runs if len(_fold(r)) >= MIN_HIDDEN_RUN]
    if not folded_runs:
        return False
    for text in texts:
        if text is None:
            return True
        t = _fold(text)
        for r in folded_runs:
            if r in t or (len(t) >= MIN_HIDDEN_RUN and t in r):
                return True
    return False


# ── V7 ───────────────────────────────────────────────────────────────────

def _overlaps(a, b):
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


def annotations_over(page, rects):
    """V7: annotations with text, or widgets with a value, whose visible
    rectangle overlaps one of the visible ``rects``. Returns how many."""
    hits = 0
    for annot in page.annots() or ():
        content = ((annot.info or {}).get("content") or "").strip()
        if not content:
            try:
                content = (annot.get_text() or "").strip()
            except Exception:  # noqa: BLE001 - unreadable: assume it shows text
                content = "?"
        if not content:
            continue
        vr = annot_rect_to_visible(page, annot.rect)
        if any(_overlaps(vr, r) for r in rects):
            hits += 1
    for widget in page.widgets() or ():
        value = widget.field_value
        if value in (None, "", False, "Off"):
            continue
        vr = annot_rect_to_visible(page, widget.rect)
        if any(_overlaps(vr, r) for r in rects):
            hits += 1
    return hits


# ── the redaction ────────────────────────────────────────────────────────

def _valid_rect(rect):
    x0, y0, x1, y1 = (float(v) for v in rect)
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        raise ValueError("redaction rectangle is not finite")
    if x1 <= x0 or y1 <= y0:
        raise ValueError("redaction rectangle is empty")
    return (x0, y0, x1, y1)


def tight_text_band(bbox, origin, size, ascender, descender):
    """The band to redact to remove one line of text and not its neighbours.

    A span's ``bbox`` is inflated by the font's ascender and descender
    (often about 1.35 times the point size), so at normal leading it
    reaches into the lines above and below. The band is rebuilt from the
    baseline instead, one point size tall::

        y1 = origin.y - size * descender / (ascender - descender)
        y0 = y1 - size

    It covers the body of every glyph of the line, so MuPDF removes them
    all; MuPDF does not remove a glyph the band merely touches (measured
    on 1.28.2: a glyph with 0.72 pt of its 14.4 pt width, or 2 % of the
    line height, under the rectangle stays; with 30 % of its width or 10 %
    of the line height it goes; the thresholds in between were not
    measured). Missing or degenerate metrics, or a band that would leave
    the bbox, give the bbox itself. Plain arithmetic on a line whose
    direction is (1, 0) in the space of the numbers given; returns
    ``(x0, y0, x1, y1)``.
    """
    x0, y0, x1, y1 = (float(v) for v in bbox)
    if not origin:
        origin = (x0, y1)
    asc = float(ascender or 0)
    desc = float(descender or 0)
    span = asc - desc
    if size > 0 and asc > 0 and desc < 0 and span > 1e-3:
        b1 = float(origin[1]) - size * desc / span
        b0 = b1 - size
        # only inside the inflated bbox (with a hair of slack): the band
        # never grows the area removed
        if b0 >= y0 - 0.5 and b1 <= y1 + 0.5:
            return (x0, b0, x1, b1)
    return (x0, y0, x1, y1)


def _drop_private_data(doc, xref):
    # /Thumb is a raster of the page before the redaction; /PieceInfo is
    # another program's private copy of the page. Both survive
    # apply_redactions and garbage collection.
    for key in ("Thumb", "PieceInfo"):
        if doc.xref_get_key(xref, key)[0] != "null":
            doc.xref_set_key(xref, key, "null")


def _has_private_data(doc, xref):
    return any(doc.xref_get_key(xref, key)[0] != "null"
               for key in ("Thumb", "PieceInfo"))


def redact_areas(page, tp_rects, *, fill=None, images=2, graphics=1,
                 strict=False, normalize=True):
    """Remove what lies under ``tp_rects`` (TextPage space) and verify it.

    ``fill``: ``None`` paints no box; a colour paints the app's own box over
    each rectangle (``Shape.draw_quad``, with the page's rotation at 0, so it
    lands on the target in every geometry, which MuPDF's box does not).
    ``images`` and ``graphics`` go to ``apply_redactions`` as given (2 and 1
    are its defaults; the text edit passes 0 and 0); ``text`` is always 0,
    remove. ``strict`` also refuses a partly covered glyph that vanished.
    ``normalize`` first rewrites the ``'`` and ``"`` operators the page
    draws, so PyMuPDF 1.28.2's #5152 does not move text instead of
    removing it (:func:`app.quote_rewrite.normalize_quote_operators`,
    kept only if the page shows exactly the same), and on the MuPDF versions
    that need it cuts the strings shown, for the same reason (#5201); every
    caller leaves it on, the tests turn it off to see the checks alone.

    Raises :class:`app.page_geometry.UnsupportedPageGeometry` before touching
    the page, and :class:`RedactionVerificationError` after it: the document
    is then changed and must not be saved. Anything else that goes wrong
    (a bad rectangle, a library error) is a
    :class:`RedactionVerificationError` too, with ``checks == ("error",)``
    and the original exception as its ``__cause__``: the page may be half
    redacted, so the caller must refuse the save. The page's raw
    ``/Rotate`` entry is restored either way.

    A Form XObject the page stops drawing is emptied when nothing else uses
    it (see :func:`_empty_orphan_forms`).
    """
    index = page.number
    try:
        return _redact_areas(page, tp_rects, fill=fill, images=images,
                             graphics=graphics, strict=strict,
                             normalize=normalize)
    except PdfSafetyError:
        raise
    except Exception as exc:
        raise _refusal(index, "error", exc) from exc


def _redact_areas(page, tp_rects, *, fill, images, graphics, strict,
                  normalize):
    import pymupdf
    index = page.number
    doc = page.parent
    geom = PageGeometry.from_page(page)
    rects_tp = [_valid_rect(r) for r in tp_rects]
    if not rects_tp:
        raise ValueError("no redaction rectangle")
    rects_vis = [geom.rect_to_visible(r) for r in rects_tp]
    with preserve_rotate_keys(doc, [index]):
        forms_before = _form_xrefs(doc, page)
        before = snapshot_chars(page)
        before_render = snapshot_render(page)
        if normalize:
            normalize_quote_operators(
                page, page_view, before=page_view(page, before, before_render),
                cut_strings=pymupdf.mupdf_version_tuple >= CUT_FROM_MUPDF)
        for r in rects_tp:
            page.add_redact_annot(pymupdf.Rect(r), fill=False, cross_out=False)
        with rotation_zero(page):
            page.apply_redactions(images=images, graphics=graphics, text=0)
            if fill is not None:
                shape = page.new_shape()
                for r in rects_tp:
                    shape.draw_quad(pymupdf.Rect(r).quad)
                shape.finish(fill=fill, color=fill)
                shape.commit()
        _drop_private_data(doc, page.xref)
        _empty_orphan_forms(doc, forms_before - _form_xrefs(doc, page))
        after = snapshot_chars(page)
        after_render = snapshot_render(page)
        failed, classes, kept = check_chars(before, after, rects_vis,
                                            strict=strict)
        runs = removed_runs(before, kept)
        boxes = _mask_boxes(rects_vis, before, classes, before_render.width,
                            before_render.height)
        if render_changes_outside(before_render, after_render, boxes):
            failed.append("V5")
        if hidden_text_leaks(hidden_texts(doc, page), runs):
            failed.append("V6")
        if annotations_over(page, rects_vis):
            failed.append("V7")
    if "V7" in failed:
        raise RedactionOverAnnotations(index, failed)
    if failed:
        raise RedactionVerificationError(index, failed)
    return RedactionRecord(index, tuple(rects_tp), runs)


def take_final_snapshots(doc, records):
    """Set ``final`` on every record: the page as it will be saved, taken
    after every other edit of the same save (one snapshot per page). A
    failure is a :class:`RedactionVerificationError` (``final``)."""
    finals = {}
    for record in records:
        snap = finals.get(record.page_index)
        if snap is None:
            try:
                snap = snapshot_chars(doc[record.page_index])
            except Exception as exc:
                raise _refusal(record.page_index, "final", exc) from exc
            finals[record.page_index] = snap
        record.final = snap


def _same_glyphs(a, b):
    if len(a) != len(b):
        return False
    kept, known = _match(a, b)
    return all(kept) and all(known)


def verify_saved(path, records, *, password=None):
    """Reopen the written file and check every redacted page again.

    Each page's glyphs must equal its ``final`` snapshot, V6 runs again on
    the saved streams, and ``/Thumb`` and ``/PieceInfo`` must be gone. A
    file that does not open with ``password`` is a
    :class:`RedactionVerificationError` too: the file is ours, and so is
    any other failure (``saved``, with the original exception as the
    ``__cause__``). The document is closed before returning or raising,
    so the caller can replace the destination on Windows.
    """
    pages = {}
    for record in records:
        if record.final is None:
            raise RedactionVerificationError(record.page_index, ("final",))
        pages.setdefault(record.page_index, []).append(record)
    if not pages:
        return
    try:
        _verify_saved(path, pages, password)
    except PdfSafetyError:
        raise
    except Exception as exc:
        raise _refusal(min(pages), "saved", exc) from exc


def _verify_saved(path, pages, password):
    import pymupdf
    first = min(pages)
    doc = pymupdf.open(path)
    try:
        if doc.needs_pass and not (password and doc.authenticate(password)):
            raise RedactionVerificationError(first, ("password",))
        for index in sorted(pages):
            page = doc[index]
            recs = pages[index]
            if not _same_glyphs(recs[0].final, snapshot_chars(page)):
                raise RedactionVerificationError(index, ("saved",))
            runs = tuple(run for rec in recs for run in rec.removed)
            if hidden_text_leaks(hidden_texts(doc, page), runs):
                raise RedactionVerificationError(index, ("V6",))
            if _has_private_data(doc, page.xref):
                raise RedactionVerificationError(index, ("private",))
    finally:
        doc.close()
