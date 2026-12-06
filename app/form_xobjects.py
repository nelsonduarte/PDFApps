"""PDFApps – form_xobjects: the Form XObjects a page reaches, and emptying
the ones a redaction left behind.

Moved out of ``app.redaction`` (PR-SEC1, R5a), which kept them private:
that module had grown past 800 lines, and the rewrite of the quote
operators (``app.quote_rewrite``) walks the same Forms, which it could not
import from ``app.redaction`` without a cycle. ``app.redaction`` imports
every name it used, so its callers see no change. The one change since the
move: :func:`_is_form` reads a ``/Subtype`` given by reference.

Pure: no Qt, no ``app`` module, no ``pymupdf`` import; the functions take
an open PyMuPDF document.
"""

import re

_REF = re.compile(rb"/([^\x00\t\n\x0c\r ()<>\[\]{}/%]+)\s*(\d+)\s+\d+\s+R")
_MAX_FORMS = 10000
_INDIRECT = re.compile(r"\d+\s+\d+\s+R")
# A chain of indirect references deeper than this is malformed.
_MAX_INDIRECT = 8


def _resolve_source(doc, kind, value):
    """The source text of a dictionary value from ``xref_get_key``."""
    if kind == "xref":
        return doc.xref_object(int(value.split()[0]), compressed=True)
    return value if kind == "dict" else ""


def _resources_key(doc, xref, category, inherit):
    kind, value = doc.xref_get_key(xref, "Resources/" + category)
    if kind != "null" or not inherit:
        return kind, value
    for _ in range(64):
        if doc.xref_get_key(xref, "Resources")[0] != "null":
            return "null", "null"
        pkind, parent = doc.xref_get_key(xref, "Parent")
        if pkind != "xref":
            return "null", "null"
        xref = int(parent.split()[0])
        kind, value = doc.xref_get_key(xref, "Resources/" + category)
        if kind != "null":
            return kind, value
    return "null", "null"


def _resource_owners(doc, page):
    """The page, then every Form XObject it reaches through ``/Resources
    /XObject`` (nested, direct or indirect), as ``(xref, inherit)``: only
    the page inherits resources from its ``/Pages`` nodes."""
    pending = [(page.xref, True)]
    owners = []
    seen = set()
    while pending:
        owner, inherit = pending.pop()
        owners.append((owner, inherit))
        xobjs = _resolve_source(doc, *_resources_key(doc, owner, "XObject",
                                                     inherit))
        for _name, ref in _REF.findall(xobjs.encode("latin-1", "replace")):
            x = int(ref)
            if x in seen:
                continue
            seen.add(x)
            if len(seen) > _MAX_FORMS:
                raise ValueError("too many Form XObjects")
            if not _is_form(doc, x):
                continue
            pending.append((x, False))
    return owners


def _is_form(doc, xref):
    """``/Subtype /Form``, read through indirect references too (review
    S-11): MuPDF draws a Form whose ``/Subtype`` is ``5 0 R``, so the walk
    must reach it, or V6, the rewrite of the quote operators and I-3 would
    not see it."""
    kind, value = doc.xref_get_key(xref, "Subtype")
    for _ in range(_MAX_INDIRECT):
        if kind != "xref":
            break
        value = doc.xref_object(int(value.split()[0]), compressed=True).strip()
        kind = "xref" if _INDIRECT.fullmatch(value) else "name"
    return kind == "name" and value == "/Form"


def _form_xrefs(doc, page):
    """The Form XObjects the page draws, nested ones included."""
    return {owner for owner, _inherit in _resource_owners(doc, page)
            if owner != page.xref}


# An indirect reference in an object's source; group 1 is set when it is
# the /Stm of a marked-content reference of the structure tree.
_USE_REF = re.compile(r"(/Stm\s*)?(?<![\w.+-])(\d+)\s+\d+\s+R(?!\w)")


def _empty_orphan_forms(doc, candidates):
    """Empty the Form XObjects a redaction left behind (review I-3).

    ``apply_redactions`` gives the page a redacted copy of each Form
    XObject it changes. The original, with the removed text, is dropped by
    the garbage collection of the save, unless something still points to
    it: a structure tree's marked-content reference (``/Stm``) keeps it in
    the file, out of every check. A candidate is emptied (no content, no
    resources) unless the document still reaches it from its trailer
    without following a ``/Stm``: through a page, an annotation's
    appearance, a Form that is reached. A Form another page draws keeps
    its content: it is on show there, not hidden.
    """
    if not candidates:
        return
    reached = set()
    pending = [int(m.group(2)) for m in _USE_REF.finditer(
        doc.pdf_trailer(compressed=True)) if not m.group(1)]
    size = doc.xref_length()
    while pending:
        xref = pending.pop()
        if xref in reached or not 0 < xref < size:
            continue
        reached.add(xref)
        pending.extend(int(m.group(2)) for m in _USE_REF.finditer(
            doc.xref_object(xref, compressed=True)) if not m.group(1))
    for x in sorted(candidates - reached):
        doc.update_stream(x, b"")
        doc.xref_set_key(x, "Resources", "<<>>")
