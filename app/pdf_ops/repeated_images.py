"""PDFApps – pdf_ops.repeated_images: an image that is drawn more than once
is shrunk once, for the largest of its places.

Pure: no Qt, no ``app.utils``, no translation and no ``pymupdf`` import.

``Document.rewrite_images`` shrinks an image again at each call of it, and
goes through a form again for each page or form that uses it. The image can
be left with too few pixels, and one of 1 bit in negative. So an image with
several calls, such as a logo on every page, is an empty form while the
images are rewritten. That form has the number of the image, which all that
uses the image goes on naming. A copy of it is drawn once in the whole
document, on a page that is there only for the rewrite::

    repeated = wrap_repeated_images(doc, placed, keep=())
    doc.rewrite_images(...)
    unwrap_repeated_images(doc, repeated)

An image with a single call is not one of these, not even in a form that the
PDF itself has on several pages, where MuPDF shrinks it again on each.

And an image keeps its pixels if an annotation draws it in an appearance that
is not in sight, such as that of a button that is pressed or of a box that is
ticked: no page draws it there, so its size there is not known.

Seen with PyMuPDF 1.28.2 and 2.3.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterator
from typing import TYPE_CHECKING, NamedTuple

from app.pdf_ops.image_checks import PlacedImage, placed_images
from app.pdf_ops.pdf_source import (
    StoredStream,
    called_names,
    entries,
    is_image,
    items,
    resolve,
    stream_data,
    stream_number,
)

if TYPE_CHECKING:
    import pymupdf

__all__ = ["RepeatedImage", "unwrap_repeated_images", "wrap_repeated_images"]


class RepeatedImage(NamedTuple):
    """An image that is an empty form for now: its object, that of a copy of
    it as it was, and that of the form that draws the copy."""

    xref: int
    copy: int
    drawing: int


class _Size(NamedTuple):
    """The sides of an image on a page, in points."""

    across: float
    down: float


# A side of fewer points could be written in the form as 0.
_LEAST_SIDE = 0.001

# The flags of an annotation that is not drawn: Invisible, Hidden and NoView.
_NOT_DRAWN = 1 | 2 | 32

# In the root that the page tree has for now: the one that it had.
_OWN_ROOT = "OwnRoot"


def wrap_repeated_images(doc: pymupdf.Document,
                         placed: dict[int, list[PlacedImage]],
                         keep: Collection[int]) -> list[RepeatedImage]:
    """Make an empty form of each image of *doc* with more than one call, and
    draw a copy of it on a page added at the end, for
    :func:`unwrap_repeated_images` to make an image of again.

    *placed* is what every page draws, from
    :func:`app.pdf_ops.image_checks.placed_images`. The copy is drawn as large
    as the largest image with as many pixels, there or in an annotation that
    is hidden, so that it is left with the dpi asked for in every place.

    The copy is not drawn, and the image then comes back as it was, for those
    in *keep* (numbers) and for one with a size that is not known: in a
    document with layers, which can be off, in an appearance that is not in
    sight, or with fewer places than calls.
    """
    repeated = {xref: calls for xref, calls in _calls(doc).items() if calls > 1}
    if not repeated:
        return []
    places = _places_by_pixels(
        {} if _has_layers(doc) else {**placed, **_with_all_annotations(doc)})
    as_they_were = {*keep, *_images_out_of_sight(doc)}
    wrapped = []
    for xref, calls in repeated.items():
        size = None if xref in as_they_were else _largest_size(
            places[_pixels(doc, xref)], calls)
        wrapped.append(_wrap(doc, xref, size))
    _give_masks_the_copies(doc, wrapped)
    _add_page(doc, [image.drawing for image in wrapped])
    return wrapped


def unwrap_repeated_images(doc: pymupdf.Document,
                           repeated: list[RepeatedImage]) -> None:
    """Make each of *repeated* the image that its copy has become, or the one
    it was if the copy was not drawn. The rest is dropped as *doc* is saved."""
    if repeated:
        _remove_page(doc)
    for image in repeated:
        drawn = _images_by_name(doc, doc.xref_get_key(image.drawing, "Resources")[1])
        source = next(iter(drawn.values()), image.copy)
        StoredStream.load(doc, source).store(doc, image.xref)


def _wrap(doc: pymupdf.Document, xref: int, size: _Size | None) -> RepeatedImage:
    copy = doc.get_new_xref()
    doc.update_object(copy, "<<>>")
    StoredStream.load(doc, xref).store(doc, copy)
    drawing = doc.get_new_xref()
    resources, content = "", b""
    if size is not None:
        resources = f"/XObject<</Im {copy} 0 R>>"
        content = b"q %f 0 0 %f 0 0 cm /Im Do Q" % size
    _make_form(doc, drawing, resources, content)
    _make_form(doc, xref, "", b"")
    return RepeatedImage(xref, copy, drawing)


def _make_form(doc: pymupdf.Document, xref: int, resources: str,
               content: bytes) -> None:
    doc.update_object(xref, "<</Type/XObject/Subtype/Form/BBox[0 0 1 1]"
                            f"/Resources<<{resources}>>>>")
    doc.update_stream(xref, content)


def _add_page(doc: pymupdf.Document, forms: list[int]) -> None:
    """Add a page to the end of *doc* that calls each of *forms* once.

    To the end, for MuPDF does not load a page again while one with its number
    is open. And under a new root, next to the one of the page tree, so that no
    page or node of *doc* is touched: ``Document.new_page`` and ``delete_page``
    also write the /Count of a node and /PageLabels again.
    """
    root, page, content = (doc.get_new_xref() for _ in range(3))
    doc.update_object(content, "<<>>")
    doc.update_stream(content, b" ".join(b"/Fm%d Do" % form for form in forms))
    names = "".join(f"/Fm{form} {form} 0 R" for form in forms)
    doc.update_object(page, f"<</Type/Page/Parent {root} 0 R/MediaBox[0 0 1 1]"
                            f"/Resources<</XObject<<{names}>>>>"
                            f"/Contents {content} 0 R>>")
    catalog = doc.pdf_catalog()
    own_root = doc.xref_get_key(catalog, "Pages")[1]
    doc.update_object(root, f"<</Type/Pages/Count {doc.page_count + 1}"
                            f"/Kids[{own_root} {page} 0 R]"
                            f"/{_OWN_ROOT} {own_root}>>")
    doc.xref_set_key(catalog, "Pages", f"{root} 0 R")


def _remove_page(doc: pymupdf.Document) -> None:
    """Undo :func:`_add_page`."""
    catalog = doc.pdf_catalog()
    own_root = doc.xref_get_key(catalog, f"Pages/{_OWN_ROOT}")[1]
    doc.xref_set_key(catalog, "Pages", own_root)


def _give_masks_the_copies(doc: pymupdf.Document,
                           repeated: list[RepeatedImage]) -> None:
    """An image can be the mask of another one too, and that use of it stays
    as it was: MuPDF does not shrink a mask."""
    copies = {image.xref: image.copy for image in repeated}
    for xref in _streams(doc):
        if not is_image(doc, xref):
            continue
        for key in ("SMask", "Mask"):
            mask = stream_number(doc, doc.xref_get_key(xref, key)[1])
            if mask in copies:
                doc.xref_set_key(xref, key, f"{copies[mask]} 0 R")


# ── the size on the page ─────────────────────────────────────────────────


def _places_by_pixels(placed: dict[int, list[PlacedImage]],
                      ) -> defaultdict[tuple[int, int], list[PlacedImage]]:
    """*placed* does not tell one image from another with as many pixels."""
    places = defaultdict(list)
    for images in placed.values():
        for image in images:
            places[image.width, image.height].append(image)
    return places


def _pixels(doc: pymupdf.Document, xref: int) -> tuple[int, int]:
    width, height = (resolve(doc, doc.xref_get_key(xref, key)[1])
                     for key in ("Width", "Height"))
    return (int(width) if width.isdecimal() else 0,
            int(height) if height.isdecimal() else 0)


def _largest_size(places: list[PlacedImage], calls: int) -> _Size | None:
    """None when it is not known for each one of *calls*."""
    if len(places) < calls:
        return None
    size = _Size(max(place.across for place in places),
                 max(place.down for place in places))
    return size if min(size) >= _LEAST_SIDE else None


def _with_all_annotations(doc: pymupdf.Document) -> dict[int, list[PlacedImage]]:
    """What the pages that have a hidden annotation draw with it shown."""
    hidden = {}
    pages = set()
    for page in doc:
        for xref, _source in _annotations(doc, page.xref):
            if not xref:  # written within the page
                continue
            flags = resolve(doc, doc.xref_get_key(xref, "F")[1])
            if _is_hidden(flags):
                hidden[xref] = flags
                pages.add(page.number)
    try:
        for xref in hidden:
            doc.xref_set_key(xref, "F", "0")
        return placed_images(doc, sorted(pages))
    finally:
        for xref, flags in hidden.items():
            doc.xref_set_key(xref, "F", flags)


def _annotations(doc: pymupdf.Document, page: int) -> Iterator[tuple[int, str]]:
    """The number of each annotation of page *page*, itself a number, and its
    source. It is 0 for one that is written within the page.

    ``Page.annot_xrefs`` leaves out those with a /Subtype that MuPDF does not
    know, and MuPDF draws them.
    """
    for item in items(resolve(doc, doc.xref_get_key(page, "Annots")[1])):
        source = resolve(doc, item)
        if source != "null":  # which is what an object that is not there gives
            yield 0 if source == item else int(item.split()[0]), source


def _is_hidden(flags: str) -> bool:
    """*flags* is the /F of an annotation."""
    return flags.isdecimal() and bool(int(flags) & _NOT_DRAWN)


def _has_layers(doc: pymupdf.Document) -> bool:
    return doc.xref_get_key(doc.pdf_catalog(), "OCProperties")[0] != "null"


# ── the appearances that are not in sight ────────────────────────────────

# What a stream names to draw an image: the image, a form or a tiling pattern
# that draws it, or a graphics state with a soft mask that does.
_DRAWING = frozenset(("XObject", "Pattern", "ExtGState"))


def _images_out_of_sight(doc: pymupdf.Document) -> set[int]:
    """The images that an appearance that is not in sight draws, itself or
    through forms, tiling patterns and soft masks, at any depth. Those that
    the glyphs of a Type 3 font draw are left out, for the caller keeps them.

    The number of places does not tell them: a form that three pages have is
    one call and three places, enough for two more calls that nobody measured.
    """
    images: set[int] = set()
    called: dict[int, set[tuple[str, str]]] = {}
    seen: set[tuple[int, str]] = set()
    pending = list(_appearances_out_of_sight(doc))
    while pending:
        xref, around = pending.pop()
        if is_image(doc, xref):
            images.add(xref)
            continue
        kind, own = doc.xref_get_key(xref, "Resources")
        resources = around if kind == "null" else own
        if (xref, resources) in seen:
            continue
        seen.add((xref, resources))
        if xref not in called:
            called[xref] = {(category, _plain(name)) for category, name
                            in called_names(stream_data(doc, xref))
                            if category in _DRAWING}
        pending += [(stream, resources)
                    for stream in _streams_called(doc, called[xref], resources)]
    return images


def _streams_called(doc: pymupdf.Document, called: set[tuple[str, str]],
                    resources: str) -> set[int]:
    """The images, forms and patterns that *called* names in *resources*, and
    the forms of the soft masks."""
    named = {category: _named(doc, resources, category)
             for category in {category for category, _name in called}}
    streams = set()
    for category, name in called:
        source = named[category].get(name, "")
        if category == "ExtGState":
            mask = entries(resolve(doc, source)).get("SMask", "")
            source = entries(resolve(doc, mask)).get("G", "")
        streams.add(stream_number(doc, source))
    return streams - {None}


def _appearances_out_of_sight(doc: pymupdf.Document) -> Iterator[tuple[int, str]]:
    """The form of each one, and the /Resources of its page, which are those
    of a form that has none."""
    for index in range(doc.page_count):
        page = doc.page_xref(index)
        forms: set[int] = set()
        for xref, source in _annotations(doc, page):
            forms |= _forms_out_of_sight(doc, xref, entries(source))
        if forms:
            around = _inherited(doc, page, "Resources")
            yield from ((form, around) for form in forms)


def _forms_out_of_sight(doc: pymupdf.Document, xref: int,
                        annotation: dict[str, str]) -> set[int]:
    """The forms in the /AP of *annotation*, but for the one that is drawn
    now: /N, or the state in it that /AS names. If there is no such state,
    nothing is drawn."""
    kinds = {kind: _forms_by_state(doc, source) for kind, source
             in entries(resolve(doc, annotation.get("AP", ""))).items()}
    forms = {form for states in kinds.values() for form in states.values()}
    if not forms or not _is_measured(doc, xref, annotation):
        return forms
    normal = kinds.get("N", {})
    state = resolve(doc, annotation.get("AS", "")).removeprefix("/")
    return forms - {normal.get(state, normal.get(None))}


def _is_measured(doc: pymupdf.Document, xref: int,
                 annotation: dict[str, str]) -> bool:
    """Whether the images of the pages have those of *annotation* too. Where
    that is not certain, it is taken for one that they do not have.

    MuPDF does not draw a link, a popup, or a field with no type or no name,
    and other readers may. For a signature with no value, and for every field
    of a document that asks for new appearances, it draws one of its own and
    not that of the file. A hidden annotation is there if it has a number,
    for then :func:`_with_all_annotations` shows it.
    """
    subtype = resolve(doc, annotation.get("Subtype", ""))
    if subtype == "/Widget":
        asks_for_new = doc.xref_get_key(doc.pdf_catalog(),
                                        "AcroForm/NeedAppearances")[1]
        return (xref != 0 and resolve(doc, asks_for_new) != "true"
                and resolve(doc, _inherited(doc, xref, "FT")) not in ("null", "/Sig")
                and _inherited(doc, xref, "T") != "null")
    is_shown = xref != 0 or not _is_hidden(resolve(doc, annotation.get("F", "")))
    return is_shown and subtype not in ("/Link", "/Popup")


def _forms_by_state(doc: pymupdf.Document, source: str) -> dict[str | None, int]:
    """The forms in an entry of /AP, which is one form, of no state, or a
    dictionary with one for each state."""
    form = stream_number(doc, source)
    if form is not None:
        return {None: form}
    states = {state: stream_number(doc, value)
              for state, value in entries(resolve(doc, source)).items()}
    return {state: form for state, form in states.items() if form is not None}


# ── the calls ────────────────────────────────────────────────────────────


class _Drawing(NamedTuple):
    """The content of a page, a form or a pattern, and the images in its
    /Resources, by name."""

    content: bytes
    images: dict[str, int]


def _calls(doc: pymupdf.Document) -> Counter[int]:
    """How many times each image is called: by every page, and by every form
    (that of an annotation or of a soft mask included) and tiling pattern,
    counted once however many pages have it.

    The glyphs of a Type 3 font are left out, for MuPDF does not shrink the
    images that they call. A form with no /Resources calls those of whatever
    calls it, so its calls are counted wherever there is an image with that
    name.
    """
    streams = _streams(doc)
    if not any(is_image(doc, xref) for xref in streams):
        return Counter()  # nor is any page read
    borrowed = Counter(name for xref in streams
                       if doc.xref_get_key(xref, "Subtype") == ("name", "/Form")
                       and doc.xref_get_key(xref, "Resources")[0] == "null"
                       for name in _called_xobjects(stream_data(doc, xref)))
    calls: Counter[int] = Counter()
    for drawing in _drawings(doc, streams):
        names = borrowed + Counter(_called_xobjects(drawing.content))
        for name, image in drawing.images.items():
            calls[image] += names[name]
    return calls


def _drawings(doc: pymupdf.Document, streams: list[int]) -> Iterator[_Drawing]:
    """The pages, and those of *streams*, with an image in their /Resources."""
    for page in doc:
        images = _images_by_name(doc, _inherited(doc, page.xref, "Resources"))
        if images:
            yield _Drawing(_page_content(doc, page), images)
    for xref in streams:
        images = _images_by_name(doc, doc.xref_get_key(xref, "Resources")[1])
        if images:
            yield _Drawing(stream_data(doc, xref), images)


def _page_content(doc: pymupdf.Document, page: pymupdf.Page) -> bytes:
    """The content of *page* as MuPDF draws it: the streams in its /Contents,
    with a space between two. Anything else there draws nothing, but it makes
    ``Page.read_contents`` raise an error if it is not in an array."""
    return b" ".join(stream_data(doc, xref) for xref in page.get_contents()
                     if doc.xref_is_stream(xref))


def _streams(doc: pymupdf.Document) -> list[int]:
    return [xref for xref in range(1, doc.xref_length())
            if doc.xref_is_stream(xref)]


def _inherited(doc: pymupdf.Document, xref: int, key: str) -> str:
    """The source of *key* in page or field *xref*, its own or the one that it
    inherits."""
    for _ in range(doc.xref_length()):  # and not for ever
        kind, source = doc.xref_get_key(xref, key)
        parent = doc.xref_get_key(xref, "Parent")
        if kind != "null" or parent[0] != "xref":
            return source
        xref = int(parent[1].split()[0])
        if not 0 < xref < doc.xref_length():  # there is no such object
            break
    return "null"


def _images_by_name(doc: pymupdf.Document, resources: str) -> dict[str, int]:
    """The images in *resources*, which is PDF source."""
    numbers = {name: stream_number(doc, value)
               for name, value in _named(doc, resources, "XObject").items()}
    return {name: xref for name, xref in numbers.items()
            if xref is not None and is_image(doc, xref)}


def _named(doc: pymupdf.Document, resources: str, category: str) -> dict[str, str]:
    """What *resources* has in *category*, by name. All of it is PDF source."""
    named = entries(resolve(doc, resources)).get(category, "")
    return {_plain(name): value
            for name, value in entries(resolve(doc, named)).items()}


def _called_xobjects(content: bytes) -> list[str]:
    return [_plain(name) for category, name in called_names(content)
            if category == "XObject"]


_ESCAPE = re.compile("#([0-9A-Fa-f]{2})")


def _plain(name: str) -> str:
    """*name* without its #xx escapes, which a content stream and an object
    can each write in their own way."""
    return _ESCAPE.sub(lambda escape: chr(int(escape[1], 16)), name)
