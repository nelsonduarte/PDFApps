"""PDFApps – pdf_ops.type3_glyphs: keep the glyphs of the Type 3 fonts.

Pure: no Qt, no ``app.utils``, no translation and no ``pymupdf`` import.

A Type 3 font draws each glyph with a content stream of its own. An emoji in
colour is one that calls an image, by a name in the /Resources of the font.
``Document.rewrite_images`` is for the images of pages, forms and
annotations, and it writes those streams and that /Resources again as well.
So the glyphs are read first and put back afterwards::

    glyphs = save_glyphs(doc)
    if glyphs is None:
        return                      # nothing in doc has been touched
    doc.rewrite_images(...)
    restore_glyphs(doc, glyphs)

Seen with PyMuPDF 1.28.2 and 2.3: in a font, the streams of the glyphs and
/Resources change, and nothing else. The images, forms, tiling patterns and
colour spaces that a glyph names are not carried over, and an image within
the stream is measured in the units of the glyph, not in those of the page.
A form or a pattern that a glyph calls changes too where a page uses it. The
old images keep their objects. A glyph with only lines, text, shadings or
graphics states is drawn as before, and is not put back.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app._content_tokens import Token
from app.pdf_ops.pdf_source import (
    GAP,
    NAME,
    REGULAR,
    StoredStream,
    called_names,
    dictionary,
    entries,
    is_image,
    read_object,
    resolve,
    stream_data,
    stream_number,
    tokens,
)

if TYPE_CHECKING:
    import pymupdf

__all__ = ["SavedGlyphs", "restore_glyphs", "save_glyphs"]


@dataclass(frozen=True)
class SavedGlyphs:
    """What draws the glyphs, by object number: the content streams, and the
    /Resources of each font, form and pattern, as PDF source. And the images
    that they draw, which are to stay as they are."""

    streams: dict[int, StoredStream] = field(default_factory=dict)
    resources: dict[int, str] = field(default_factory=dict)
    images: set[int] = field(default_factory=set)


def save_glyphs(doc: pymupdf.Document) -> SavedGlyphs | None:
    """Read what :func:`restore_glyphs` needs; *doc* is not changed.

    None when a rewrite of the images could not be undone for some glyph, so
    *doc* is not to have its images rewritten. That is a font whose glyphs
    use an image, a form, a tiling pattern or a named colour space and that

    - is written within another object, with no number of its own, or
    - does not have in its own /Resources all that its glyphs name, or calls
      a form that does not: the name is then looked up in the page, whose
      /Resources are rewritten.

    And, whatever it draws, a font that has a glyph with no stream of its
    own, where the rewrite can end in an error, or one that is written within
    another object and has no /Resources, which PyMuPDF 1.28.2 cannot rewrite.
    """
    saved = SavedGlyphs()
    for xref in range(1, doc.xref_length()):
        source = read_object(doc, xref)
        if "/Type3" not in source:
            continue
        for font in _type3_fonts(source):
            number = xref if font == source else None
            if not _save_font(doc, number, entries(font), saved):
                return None
    return saved


def restore_glyphs(doc: pymupdf.Document, saved: SavedGlyphs) -> None:
    """Put the glyphs back as they were. No object is added: what they call
    has kept its number, and is in use again when *doc* is saved."""
    for xref, stream in saved.streams.items():
        stream.store(doc, xref)
    for xref, resources in saved.resources.items():
        doc.xref_set_key(xref, "Resources", resources)


def _save_font(doc: pymupdf.Document, xref: int | None, font: dict[str, str],
               saved: SavedGlyphs) -> bool:
    """Add to *saved* what draws the glyphs of *font*, which is object *xref*
    or has no number. False when they could not be put back."""
    procs = entries(resolve(doc, font.get("CharProcs", "")))
    glyphs = [stream_number(doc, glyph) for glyph in procs.values()]
    if None in glyphs:
        return False
    altered = any(_is_altered(stream_data(doc, glyph)) for glyph in glyphs)
    if xref is None:
        return not altered and "Resources" in font
    return not altered or _save_drawing(doc, xref, glyphs, saved)


def _save_drawing(doc: pymupdf.Document, font: int, glyphs: list[int],
                  saved: SavedGlyphs) -> bool:
    """Add to *saved* the *glyphs* of *font* and the forms and patterns they
    call, at any depth. False when one of these names what is not in its
    own /Resources."""
    pending = [(font, glyphs)]
    while pending:
        owner, streams = pending.pop()
        called: defaultdict[str, set[str]] = defaultdict(set)
        for xref in streams:
            saved.streams[xref] = StoredStream.load(doc, xref)
            for category, name in _called(stream_data(doc, xref)):
                called[category].add(name)

        source = entries(read_object(doc, owner)).get("Resources", "null")
        resources = entries(resolve(doc, source))
        for category, names in called.items():
            own = entries(resolve(doc, resources.get(category, "")))
            if not names <= own.keys():
                return False
            if category in _DRAWN_BY_STREAM:
                drawn = {stream_number(doc, own[name]) for name in names} - {None}
                images = {xref for xref in drawn if is_image(doc, xref)}
                saved.images.update(images)
                pending += [(form, [form]) for form in drawn - images
                            if form not in saved.streams]
        saved.resources[owner] = _without_other_xobjects(
            doc, source, resources, called["XObject"])
    return True


def _without_other_xobjects(doc: pymupdf.Document, source: str,
                            resources: dict[str, str], called: set[str]) -> str:
    """*source* (the /Resources that *resources* are the entries of), without
    the images and forms that are not *called*. A page may share it, and it
    would keep in the file every image of the page as it was."""
    own = entries(resolve(doc, resources.get("XObject", "")))
    if own.keys() <= called:
        return source
    kept = {name: value for name, value in own.items() if name in called}
    return dictionary({**resources, "XObject": dictionary(kept)})


# ── content streams ──────────────────────────────────────────────────────

_INLINE_IMAGE = re.compile(rb"(?<!" + REGULAR + rb")BI(?!" + REGULAR + rb")")
# The colour space of an inline image, or the base of an indexed one.
_INLINE_SPACE = re.compile(
    rb"/(?:CS|ColorSpace)" + GAP + rb"*(?:\[" + GAP + rb"*/I(?:ndexed)?"
    + GAP + rb"*)?" + NAME)
_DEVICE_SPACES = frozenset(("DeviceGray", "DeviceRGB", "DeviceCMYK", "Pattern"))
_INLINE_DEVICE_SPACES = _DEVICE_SPACES | {"G", "RGB", "CMYK"}
# What a rewritten glyph does not draw as before.
_ALTERED = frozenset(("XObject", "ColorSpace", "Pattern"))
_DRAWN_BY_STREAM = frozenset(("XObject", "Pattern"))


def _called(content: bytes) -> set[tuple[str, str]]:
    """The (category, name) of each resource that *content* names.

    A string or the data of an inline image can look like a name and an
    operator, and a name can be written in another way than MuPDF writes it.
    No /Resources has such a name, so the images then stay as they are.
    """
    called = {(category, name) for category, name in called_names(content)
              if category != "ColorSpace" or name not in _DEVICE_SPACES}
    inline = {name.decode("latin-1") for name in _INLINE_SPACE.findall(content)}
    called |= {("ColorSpace", name) for name in inline - _INLINE_DEVICE_SPACES}
    return called


def _is_altered(content: bytes) -> bool:
    return (_INLINE_IMAGE.search(content) is not None
            or any(category in _ALTERED for category, _ in _called(content)))


def _type3_fonts(source: str) -> list[str]:
    """The Type 3 fonts in *source*, itself or written within it."""
    fonts = []
    starts: list[int] = []  # of the dictionaries that are open
    type3: set[int] = set()
    previous = None
    for token in tokens(source):
        if token.kind == "dict_open":
            starts.append(token.start)
        elif token.kind == "dict_close":
            start = starts.pop()
            if start in type3:
                fonts.append(source[start:token.end])
        elif starts and _is_name(token, b"Type3") and _is_name(previous, b"Subtype"):
            type3.add(starts[-1])
        previous = token
    return fonts


def _is_name(token: Token | None, name: bytes) -> bool:
    return token is not None and token.kind == "name" and token.value == name
