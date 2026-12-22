"""app.pdf_ops.rotate: the rotation engine, without Qt.

Every PDF is built here with PyMuPDF, in a folder whose name has spaces
and accents. Where a write fails on purpose, an existing destination must
keep its bytes and no ``pdfapps_rot_`` temporary file may be left. Some of
those checks bite on Windows only, which refuses to remove a file a handle
still holds; elsewhere they pass either way.
"""

import ast
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
import tracemalloc
from pathlib import Path

import pymupdf
import pytest

from app.i18n import t
from app.page_geometry import PdfSafetyError, UnsupportedPageGeometry
from app.pdf_ops import rotate as engine
from app.pdf_ops.rotate import (
    ANGLES,
    RotateError,
    RotatePasswordError,
    RotateRefused,
    RotateVerifyError,
    rotate_pages,
)

ROOT = Path(__file__).resolve().parent.parent
USER_PW = "utilizador-123"
OWNER_PW = "dono-456"
PERMS = int(pymupdf.PDF_PERM_ACCESSIBILITY | pymupdf.PDF_PERM_PRINT)
CIPHERS = {
    "aes256": (pymupdf.PDF_ENCRYPT_AES_256, USER_PW),
    "aes128": (pymupdf.PDF_ENCRYPT_AES_128, USER_PW),
    "rc4_128": (pymupdf.PDF_ENCRYPT_RC4_128, USER_PW),
    "rc4_40": (pymupdf.PDF_ENCRYPT_RC4_40, USER_PW),
    "owner_only_aes256": (pymupdf.PDF_ENCRYPT_AES_256, ""),
}
PREVIOUS = b"%PDF-1.7 the bytes of a file that was already there"


# ── builders ─────────────────────────────────────────────────────────────

def _rich_doc(npages=4):
    """Outline, title, labels, attachments, form fields, annotations, links,
    structure tree, /Lang, /MarkInfo, /ViewerPreferences and XMP."""
    doc = pymupdf.open()
    for i in range(npages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Page {i + 1} PAGINA", fontsize=14)
    doc.set_toc([[1, "Cap 1", 1], [2, "Sec 1.1", 2], [1, "Cap 2", 3]])
    doc.set_metadata({"title": "Título c", "author": "Autor"})
    doc.set_page_labels([
        {"startpage": 0, "prefix": "", "style": "r", "firstpagenum": 1},
        {"startpage": 2, "prefix": "A-", "style": "D", "firstpagenum": 1}])
    doc.embfile_add("anexo.txt", b"conteudo do anexo", filename="anexo.txt")
    p0, p1 = doc[0], doc[1]
    field = pymupdf.Widget()
    field.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    field.field_name = "nome"
    field.rect = pymupdf.Rect(72, 100, 272, 120)
    field.field_value = "valor"
    p0.add_widget(field)
    box = pymupdf.Widget()
    box.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    box.field_name = "aceito"
    box.rect = pymupdf.Rect(72, 130, 90, 148)
    box.field_value = True
    p0.add_widget(box)
    p1.add_text_annot((100, 100), "nota")
    p1.add_highlight_annot(pymupdf.Rect(72, 60, 200, 80))
    p1.add_file_annot((300, 300), b"anexo de pagina", "pag.txt")
    p0.insert_link({"kind": pymupdf.LINK_GOTO,
                    "from": pymupdf.Rect(72, 200, 200, 220),
                    "page": 2, "to": pymupdf.Point(0, 0)})
    p0.insert_link({"kind": pymupdf.LINK_URI,
                    "from": pymupdf.Rect(72, 230, 200, 250),
                    "uri": "https://example.org/"})
    cat = doc.pdf_catalog()
    doc.xref_set_key(cat, "Lang", "(pt-PT)")
    doc.xref_set_key(cat, "ViewerPreferences", "<</DisplayDocTitle true>>")
    doc.xref_set_key(cat, "MarkInfo", "<</Marked true>>")
    root, elem_doc, elem_p, parent_tree = (doc.get_new_xref() for _ in range(4))
    doc.update_object(elem_p, f"<</Type/StructElem/S/P/P {elem_doc} 0 R"
                              f"/Pg {p0.xref} 0 R/K 0>>")
    doc.update_object(elem_doc, f"<</Type/StructElem/S/Document/P {root} 0 R"
                                f"/K[{elem_p} 0 R]>>")
    doc.update_object(parent_tree, f"<</Nums[0[{elem_p} 0 R]]>>")
    doc.update_object(root, f"<</Type/StructTreeRoot/K {elem_doc} 0 R"
                            f"/ParentTree {parent_tree} 0 R/ParentTreeNextKey 1>>")
    doc.xref_set_key(cat, "StructTreeRoot", f"{root} 0 R")
    doc.xref_set_key(p0.xref, "StructParents", "0")
    doc.set_xml_metadata("<x:xmpmeta xmlns:x='adobe:ns:meta/'><!--xmp--></x:xmpmeta>")
    return doc


def _add_signature(doc):
    """A signature field whose /V is a /Sig dictionary: not a real
    signature, but what get_sigflags and the signed bytes depend on."""
    page = doc[2]
    widget = pymupdf.Widget()
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_SIGNATURE
    widget.field_name = "assinatura"
    widget.rect = pymupdf.Rect(72, 300, 272, 350)
    page.add_widget(widget)
    sig = doc.get_new_xref()
    doc.update_object(sig, "<</Type/Sig/Filter/Adobe.PPKLite"
                           "/SubFilter/adbe.pkcs7.detached/ByteRange[0 100 200 300]"
                           "/Contents<" + "00" * 64 + ">/M(D:20261206)>>")
    for w in page.widgets():
        if w.field_name == "assinatura":
            doc.xref_set_key(w.xref, "V", f"{sig} 0 R")


def _add_empty_signature(doc):
    """A signature field with no /V, as a form waiting to be signed:
    PyMuPDF sets /SigFlags 3 for it all the same."""
    page = doc[2]
    widget = pymupdf.Widget()
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_SIGNATURE
    widget.field_name = "por assinar"
    widget.rect = pymupdf.Rect(300, 300, 500, 350)
    page.add_widget(widget)


def _save(doc, path, **kwargs):
    doc.save(str(path), **kwargs)
    doc.close()
    return path


def _plain(path, npages=4):
    return _save(_rich_doc(npages), path)


def _encrypted(path, method=pymupdf.PDF_ENCRYPT_AES_256, user_pw=USER_PW):
    return _save(_rich_doc(), path, encryption=method, user_pw=user_pw,
                 owner_pw=OWNER_PW, permissions=PERMS)


def _signed(path):
    doc = _rich_doc()
    _add_signature(doc)
    return _save(doc, path)


def _own_rotate(path, values):
    """One page per value; each value is that page's raw own /Rotate, or
    None for no key."""
    doc = pymupdf.open()
    for value in values:
        page = doc.new_page(width=600, height=800)
        page.insert_text((100, 100), "SECRET", fontsize=12)
        # new_page writes /Rotate 0; "null" removes the key
        doc.xref_set_key(page.xref, "Rotate", "null" if value is None else value)
    return _save(doc, path)


def _inherited(path, rotate="90", n=3):
    """Written by hand: /Rotate only on the /Pages node, no key on the
    pages, so they inherit it."""
    kids = " ".join(f"{3 + i} 0 R" for i in range(n))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            (f"<< /Type /Pages /Kids [{kids}] /Count {n} /Rotate {rotate}"
             " /MediaBox [0 0 595 842] >>")]
    objs += [f"<< /Type /Page /Parent 2 0 R /Contents {3 + n + i} 0 R"
             " /Resources << >> >>" for i in range(n)]
    for i in range(n):
        text = f"BT /F1 12 Tf 72 720 Td (inh {i + 1}) Tj ET"
        objs.append(f"<< /Length {len(text)} >>\nstream\n{text}\nendstream")
    return _raw_pdf(path, objs)


def _raw_pdf(path, objs, root="1 0 R", skewed=(), unlisted="", entries=None,
             misplaced=()):
    """``objs`` as objects 1, 2, ..., with a cross-reference table, and
    ``root`` as the trailer's /Root: by default object 1, the catalog.
    The table points 7 bytes past each object of ``skewed``; ``unlisted``
    goes after the objects, where the table points at nothing. With
    ``entries`` the table is that long, the entries past ``objs`` free
    but those of ``misplaced``, in use where there is no object."""
    buf = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, obj in enumerate(objs, start=1):
        offsets.append(len(buf) + (7 if number in skewed else 0))
        buf += f"{number} 0 obj\n{obj}\nendobj\n".encode("latin-1")
    buf += unlisted.encode("latin-1")
    xref = len(buf)
    size = entries or len(objs) + 1
    buf += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        buf += f"{offset:010d} 00000 n \n".encode()
    for number in range(len(objs) + 1, size):
        buf += (b"0000000016 00000 n \n" if number in misplaced
                else b"0000000000 00000 f \n")
    buf += (f"trailer\n<< /Size {size} /Root {root} >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    Path(path).write_bytes(bytes(buf))
    return path


def _repaired(src, path):
    """``src`` with its startxref offset broken: MuPDF repairs it on open,
    and then cannot save it incrementally."""
    data = Path(src).read_bytes()
    match = re.compile(rb"startxref(\s+)(\d+)").match(data, data.rfind(b"startxref"))
    digits = match.group(2)
    Path(path).write_bytes(data[:match.start(2)] + b"9" * len(digits)
                           + data[match.end(2):])
    with pymupdf.open(str(path)) as doc:
        assert doc.is_repaired and not doc.can_save_incrementally()
    return path


# ── readers ──────────────────────────────────────────────────────────────

def _rotations(path, password=""):
    with pymupdf.open(str(path)) as doc:
        if doc.needs_pass:
            assert doc.authenticate(password)
        return [page.rotation for page in doc]


def _own_keys(path):
    with pymupdf.open(str(path)) as doc:
        return [doc.xref_get_key(page.xref, "Rotate") for page in doc]


def _facts(path, password=""):
    with pymupdf.open(str(path)) as doc:
        needs_pass = bool(doc.needs_pass)
        level = doc.authenticate(password) if needs_pass else None
        return {"needs_pass": needs_pass, "level": level,
                "method": (doc.metadata or {}).get("encryption"),
                "permissions": doc.permissions,
                "repaired": doc.is_repaired,
                "rotations": [page.rotation for page in doc]}


def _structure(path, password=""):
    with pymupdf.open(str(path)) as doc:
        if doc.needs_pass:
            assert doc.authenticate(password)
        cat = doc.pdf_catalog()
        first = doc[0]
        return {
            "toc": doc.get_toc(),
            "title": doc.metadata["title"],
            "labels": doc.get_page_labels(),
            "attachments": {n: doc.embfile_get(n) for n in doc.embfile_names()},
            "is_form_pdf": doc.is_form_pdf,
            "fields": sorted((w.field_name, str(w.field_value))
                             for page in doc for w in page.widgets()),
            "annots": [sorted(a.type[1] for a in page.annots()) for page in doc],
            "links": [(link["kind"], link.get("page"), link.get("uri"))
                      for link in first.get_links()],
            "struct_tree": doc.xref_get_key(cat, "StructTreeRoot"),
            "mark_info": doc.xref_get_key(cat, "MarkInfo"),
            "lang": doc.xref_get_key(cat, "Lang"),
            "viewer_preferences": doc.xref_get_key(cat, "ViewerPreferences"),
            "xmp": doc.get_xml_metadata(),
            "struct_parents": doc.xref_get_key(first.xref, "StructParents"),
        }


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _listing(folder):
    return sorted(os.listdir(folder))


def _temps_left(folder):
    return [n for n in os.listdir(folder) if n.startswith("pdfapps_rot_")]


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "pasta com espaços ção"
    path.mkdir()
    return path


def _rotate(src, dst, pages, angle, password=""):
    return rotate_pages(str(src), str(dst), pages=pages, angle=angle,
                        password=password)


# ── the angle is added, not set ──────────────────────────────────────────

def test_two_clicks_add_up_instead_of_setting_the_angle(folder):
    src = _plain(folder / "src.pdf")
    one, two = folder / "one.pdf", folder / "two.pdf"
    first = _rotate(src, one, [0], 90)
    second = _rotate(one, two, [0], 90)
    assert _rotations(one)[0] == 90
    assert _rotations(two)[0] == 180
    assert _rotations(one)[0] != _rotations(two)[0]
    assert first.rotations_before == (0, 0, 0, 0)
    assert first.rotations_after == second.rotations_before == (90, 0, 0, 0)
    assert second.rotations_after == (180, 0, 0, 0)


@pytest.mark.parametrize("angles", [(90, 90, 90, 90), (270, 90), (180, 180)])
def test_full_turns_come_back_to_the_original_with_key_0(folder, angles):
    current = _plain(folder / "src.pdf")
    for step, angle in enumerate(angles):
        nxt = folder / f"step{step}.pdf"
        outcome = _rotate(current, nxt, [0], angle)
        current = nxt
    assert _rotations(current) == [0, 0, 0, 0]
    assert outcome.rotations_after == (0, 0, 0, 0)
    # the page's own key says 0, never 360 or 540
    assert _own_keys(current)[0] == ("int", "0")


def test_pages_not_asked_for_stay_as_they_were(folder):
    src = _own_rotate(folder / "src.pdf", [None, "270", None, "90"])
    dst = folder / "out.pdf"
    outcome = _rotate(src, dst, [0, 3], 180)
    assert _rotations(dst) == [180, 270, 0, 270]
    before, after = _own_keys(src), _own_keys(dst)
    assert after[1] == before[1] == ("int", "270")
    assert after[2][0] == before[2][0] == "null"
    assert after[0] == ("int", "180")
    assert outcome.rotations_before == (0, 270, 0, 90)
    assert outcome.rotations_after == (180, 270, 0, 270)


def test_a_page_listed_twice_turns_once(folder):
    src = _plain(folder / "src.pdf")
    dst = folder / "out.pdf"
    _rotate(src, dst, iter([0, 0, 2]), 90)
    assert _rotations(dst) == [90, 0, 90, 0]


def test_an_inherited_rotation_is_added_to_on_the_page_only(folder):
    src = _inherited(folder / "inherited.pdf")
    assert _rotations(src) == [90, 90, 90]
    dst = folder / "out.pdf"
    outcome = _rotate(src, dst, [0], 90)
    assert _rotations(dst) == [180, 90, 90]
    keys = _own_keys(dst)
    assert keys[0] == ("int", "180")
    assert [k[0] for k in keys[1:]] == ["null", "null"]
    assert outcome.rotations_before == (90, 90, 90)
    assert Path(dst).read_bytes().startswith(Path(src).read_bytes())


# ── what the PDF had, it keeps ───────────────────────────────────────────

@pytest.mark.parametrize("locked", [False, True], ids=["plain", "aes256"])
def test_the_structure_is_kept_field_by_field(folder, locked):
    src = (_encrypted(folder / "src.pdf") if locked
           else _plain(folder / "src.pdf"))
    password = USER_PW if locked else ""
    dst = folder / "out.pdf"
    before = _structure(src, password)
    # the comparison would be empty without these
    assert before["toc"] and before["labels"] and before["xmp"]
    assert before["title"] == "Título c"
    assert before["attachments"] == {"anexo.txt": b"conteudo do anexo"}
    assert before["is_form_pdf"]
    assert ("nome", "valor") in before["fields"]
    assert before["annots"][1] == ["FileAttachment", "Highlight", "Text"]
    assert (pymupdf.LINK_GOTO, 2, None) in before["links"]
    assert before["struct_tree"][0] == "xref"
    assert before["lang"][1] == "pt-PT"
    assert before["struct_parents"] == ("int", "0")
    assert before["mark_info"][0] != "null"
    assert before["viewer_preferences"][0] != "null"

    _rotate(src, dst, [0, 1], 270, password)

    assert _structure(dst, password) == before
    assert _rotations(dst, password) == [270, 270, 0, 0]


@pytest.mark.parametrize("name", sorted(CIPHERS))
def test_two_clicks_keep_the_encryption(folder, name):
    method, user_pw = CIPHERS[name]
    src = _encrypted(folder / "src.pdf", method, user_pw)
    one, two = folder / "one.pdf", folder / "two.pdf"
    before = _facts(src, user_pw)
    structure = _structure(src, user_pw)
    _rotate(src, one, [0, 2], 90, user_pw)
    _rotate(one, two, [0], 90, user_pw)
    after = _facts(two, user_pw)
    for key in ("needs_pass", "level", "method", "permissions"):
        assert after[key] == before[key], key
    assert before["method"] is not None
    assert after["rotations"] == [180, 0, 90, 0]
    assert not after["repaired"]
    # the strings of the objects the saves rewrote are still readable
    assert _structure(two, user_pw) == structure
    assert structure["lang"][1] == "pt-PT"
    if user_pw:
        assert after["needs_pass"] and after["level"] == 2
        with pymupdf.open(str(two)) as doc:
            assert doc.authenticate(OWNER_PW) == 4
    else:
        assert not after["needs_pass"]


def test_the_owner_password_rotates_too_and_keeps_the_user_one(folder):
    src = _encrypted(folder / "src.pdf")
    dst = folder / "out.pdf"
    _rotate(src, dst, [1], 90, OWNER_PW)
    assert _structure(dst, USER_PW) == _structure(src, USER_PW)
    assert _facts(dst, USER_PW)["level"] == 2
    assert _facts(dst, USER_PW)["permissions"] == _facts(src, USER_PW)["permissions"]
    assert _facts(dst, OWNER_PW)["level"] == 4
    assert _rotations(dst, USER_PW) == [0, 90, 0, 0]


@pytest.mark.parametrize("locked", [False, True], ids=["plain", "aes256"])
def test_the_result_starts_with_the_source_bytes(folder, locked):
    src = (_encrypted(folder / "src.pdf") if locked
           else _plain(folder / "src.pdf"))
    dst = folder / "out.pdf"
    outcome = _rotate(src, dst, [0], 90, USER_PW if locked else "")
    assert outcome.incremental
    data, prefix = Path(dst).read_bytes(), Path(src).read_bytes()
    assert len(data) > len(prefix) and data.startswith(prefix)


def test_a_repaired_file_is_written_whole_and_keeps_the_encryption(folder,
                                                                    monkeypatch):
    good = _encrypted(folder / "good.pdf")
    src = _repaired(good, folder / "repaired.pdf")
    dst = folder / "out.pdf"
    made = []
    real = tempfile.mkstemp

    def _spy(*a, **k):
        fd, path = real(*a, **k)
        made.append(path)
        return fd, path

    monkeypatch.setattr(tempfile, "mkstemp", _spy)
    outcome = _rotate(src, dst, [0], 90, USER_PW)
    assert not outcome.incremental
    assert len(made) == 2, "the whole write goes to a second temporary file"
    facts, source = _facts(dst, USER_PW), _facts(good, USER_PW)
    for key in ("needs_pass", "level", "method", "permissions"):
        assert facts[key] == source[key], key
    assert not facts["repaired"]
    assert facts["rotations"] == [90, 0, 0, 0]
    assert _listing(folder) == ["good.pdf", "out.pdf", "repaired.pdf"]


def test_a_signed_file_is_rotated_incrementally_and_said_to_be_signed(folder):
    src = _signed(folder / "signed.pdf")
    dst = folder / "out.pdf"
    outcome = _rotate(src, dst, [0], 90)
    assert outcome.signed and outcome.incremental
    assert Path(dst).read_bytes().startswith(Path(src).read_bytes())
    with pymupdf.open(str(dst)) as doc:
        (widget,) = [w for w in doc[2].widgets() if w.field_name == "assinatura"]
        assert doc.xref_get_key(widget.xref, "V")[0] == "xref"
        assert doc.get_sigflags() == 3
    assert not _rotate(_plain(folder / "plain.pdf"), folder / "p.pdf",
                       [0], 90).signed


def test_a_signed_file_that_would_be_written_whole_is_refused(folder):
    src = _repaired(_signed(folder / "signed.pdf"), folder / "repaired.pdf")
    sha = _sha(src)
    listing = _listing(folder)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.message_key == "tool.rotate.err.signed_repaired"
    assert _listing(folder) == listing
    assert _sha(src) == sha


# ── a signature is a signature field that holds one ──────────────────────

def test_sigflags_with_no_signature_field_is_not_a_signature(folder):
    doc = _rich_doc()
    doc.xref_set_key(doc.pdf_catalog(), "AcroForm/SigFlags", "1")
    src = _save(doc, folder / "src.pdf")
    with pymupdf.open(str(src)) as check:
        assert check.get_sigflags() == 1
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is False and outcome.incremental


def test_an_empty_signature_field_is_not_a_signature(folder):
    doc = _rich_doc()
    _add_empty_signature(doc)
    src = _save(doc, folder / "src.pdf")
    with pymupdf.open(str(src)) as check:
        assert check.get_sigflags() == 3
        assert [w.field_type for w in check[2].widgets()] == [
            pymupdf.PDF_WIDGET_TYPE_SIGNATURE]
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is False and outcome.incremental
    assert Path(folder / "out.pdf").read_bytes().startswith(src.read_bytes())


def test_a_repaired_file_with_an_empty_signature_field_is_written_whole(folder):
    doc = _rich_doc()
    _add_empty_signature(doc)
    good = _save(doc, folder / "good.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256,
                 user_pw=USER_PW, owner_pw=OWNER_PW, permissions=PERMS)
    src = _repaired(good, folder / "repaired.pdf")
    dst = folder / "out.pdf"
    outcome = _rotate(src, dst, [0], 90, USER_PW)
    assert outcome.signed is False and not outcome.incremental
    facts, source = _facts(dst, USER_PW), _facts(good, USER_PW)
    for key in ("needs_pass", "level", "method", "permissions"):
        assert facts[key] == source[key], key
    assert facts["rotations"] == [90, 0, 0, 0]
    assert _structure(dst, USER_PW) == _structure(good, USER_PW)


def _late(path, field, found_by_the_repair):
    """Object 4 is ``field``, the only field, and 5 a signature value. The
    table points past the page, object 3, so MuPDF repairs the file when
    it first reads the page, after the first look at the fields. The
    repair takes the last ``4 0 obj`` in the file: ``found_by_the_repair``
    when given, which the table does not point at."""
    unlisted = (f"4 0 obj\n{found_by_the_repair}\nendobj\n"
                if found_by_the_repair else "")
    return _form(path, "[4 0 R]", [field, SIG_V], skewed=(3,),
                 unlisted=unlisted)


LATE = {
    "a text field, a filled /Sig found by the repair": (
        "<< /FT /Tx /T (s) >>", "<< /FT /Sig /T (s) /V 5 0 R >>", "refused"),
    "an empty /Sig, a filled /Sig found by the repair": (
        "<< /FT /Sig /T (s) >>", "<< /FT /Sig /T (s) /V 5 0 R >>", "refused"),
    "a filled /Sig, nothing found by the repair": (
        "<< /FT /Sig /T (s) /V 5 0 R >>", None, "refused"),
    # the look after the repair finds nothing: the first one decides
    "a filled /Sig, a text field found by the repair": (
        "<< /FT /Sig /T (s) /V 5 0 R >>", "<< /FT /Tx /T (s) >>", "refused"),
    "an empty /Sig, nothing found by the repair": (
        "<< /FT /Sig /T (s) >>", None, "written whole"),
}


@pytest.mark.parametrize("case", list(LATE))
def test_a_late_repair_never_writes_a_signed_result_whole(folder, case):
    field, found, expected = LATE[case]
    src = _late(folder / "src.pdf", field, found)
    with pymupdf.open(str(src)) as doc:
        assert not doc.is_repaired
        first_look = engine._has_signature(doc)
        assert doc[0].rotation == 0
        assert doc.is_repaired and not doc.can_save_incrementally()
    assert first_look is ("/V" in field)
    data = src.read_bytes()
    dst = folder / "out.pdf"
    if expected == "refused":
        listing = _listing(folder)
        with pytest.raises(RotateRefused) as info:
            _rotate(src, dst, [0], 90)
        assert info.value.message_key == "tool.rotate.err.signed_repaired"
        assert _listing(folder) == listing
    else:
        outcome = _rotate(src, dst, [0], 90)
        assert (outcome.signed, outcome.incremental) == (False, False)
        assert _rotations(dst) == [90]
    assert src.read_bytes() == data


SIG_V = ("<</Type/Sig/Filter/Adobe.PPKLite/SubFilter/adbe.pkcs7.detached"
         "/ByteRange[0 1 2 3]/Contents<" + "00" * 8 + ">>>")


def _field_tree(path, shape):
    """One page and an AcroForm built by hand as ``shape`` names it. ``S``
    is a signature value; the other objects are the fields."""
    doc = pymupdf.open()
    page = doc.new_page()
    cat = doc.pdf_catalog()
    x = {name: doc.get_new_xref() for name in ("S", "A", "B", "C", "N")}
    ref = {name: f"{number} 0 R" for name, number in x.items()}
    doc.update_object(x["S"], SIG_V)
    widget = f"/Type/Annot/Subtype/Widget/Rect[0 0 9 9]/P {page.xref} 0 R"
    objects, fields = {}, f"[{ref['A']}]"
    if shape == "filled, the value on the field, widgets as kids":
        objects["A"] = f"<</FT/Sig/T(a)/V {ref['S']}/Kids[{ref['B']}]>>"
        objects["B"] = f"<<{widget}/Parent {ref['A']}>>"
    elif shape == "/FT inherited from the parent":
        objects["A"] = f"<</FT/Sig/T(a)/Kids[{ref['B']}]>>"
        objects["B"] = f"<</T(b)/Parent {ref['A']}/V {ref['S']}>>"
    elif shape == "/V inherited from the parent":
        objects["A"] = f"<</T(a)/V {ref['S']}/Kids[{ref['B']}]>>"
        objects["B"] = f"<</FT/Sig/T(b)/Parent {ref['A']}>>"
    elif shape == "a field with no widget":
        objects["A"] = f"<</FT/Sig/T(a)/V {ref['S']}>>"
    elif shape == "deep, after other fields":
        # the walk takes the last one first: the text field comes before
        fields = f"[{ref['A']} {ref['C']}]"
        objects["C"] = "<</FT/Tx/T(c)/V(texto)>>"
        objects["A"] = f"<</T(a)/Kids[{ref['B']}]>>"
        objects["B"] = (f"<</T(b)/Parent {ref['A']}/Kids[{ref['N']}]>>")
        objects["N"] = f"<</FT/Sig/T(n)/Parent {ref['B']}/V {ref['S']}>>"
    elif shape == "/Fields by reference":
        fields = ref["B"]
        objects["B"] = f"[{ref['A']}]"
        objects["A"] = f"<</FT/Sig/T(a)/V {ref['S']}>>"
    elif shape == "/Kids by reference":
        objects["A"] = f"<</T(a)/Kids {ref['C']}>>"
        objects["C"] = f"[{ref['B']}]"
        objects["B"] = f"<</FT/Sig/T(b)/Parent {ref['A']}/V {ref['S']}>>"
    elif shape == "/FT by reference":
        objects["N"] = "/Sig"
        objects["A"] = f"<</FT {ref['N']}/T(a)/V {ref['S']}>>"
    elif shape == "a filled text field and an empty signature field":
        fields = f"[{ref['A']} {ref['B']}]"
        objects["A"] = "<</FT/Tx/T(a)/V(valor)>>"
        objects["B"] = f"<<{widget}/FT/Sig/T(b)>>"
    elif shape == "a /V that names no object":
        objects["A"] = "<</FT/Sig/T(a)/V 9999 0 R>>"
    elif shape == "a /V that names a null object":
        # N is never written: it reads as null
        objects["A"] = f"<</FT/Sig/T(a)/V {ref['N']}>>"
    elif shape == "a kid that names no object":
        objects["A"] = "<</FT/Sig/T(a)/Kids[9999 0 R]>>"
    elif shape == "a cycle in /Kids":
        objects["A"] = f"<</FT/Sig/T(a)/Kids[{ref['B']}]>>"
        objects["B"] = f"<</T(b)/Parent {ref['A']}/Kids[{ref['A']}]>>"
    elif shape == "a field that is not a reference":
        fields = "[<</FT/Tx/T(a)>>]"
    elif shape == "a /Kids that is not an array":
        objects["A"] = "<</FT/Tx/T(a)/Kids 5>>"
    else:
        raise AssertionError(shape)
    for name, text in objects.items():
        doc.update_object(x[name], text)
    acroform = f"<</Fields {fields}/SigFlags 3>>"
    if shape == "/Fields by reference":
        # and the AcroForm itself by reference too
        doc.update_object(x["C"], acroform)
        acroform = ref["C"]
    doc.xref_set_key(cat, "AcroForm", acroform)
    return _save(doc, path)


@pytest.mark.parametrize("shape, signed", [
    ("filled, the value on the field, widgets as kids", True),
    ("/FT inherited from the parent", True),
    ("/V inherited from the parent", True),
    ("a field with no widget", True),
    ("deep, after other fields", True),
    ("/Fields by reference", True),
    ("/Kids by reference", True),
    ("/FT by reference", True),
    ("a filled text field and an empty signature field", False),
    ("a /V that names no object", False),
    ("a /V that names a null object", False),
    ("a kid that names no object", False),
    ("a cycle in /Kids", False),
    # a tree the engine cannot follow counts as signed, whatever it holds
    ("a field that is not a reference", True),
    ("a /Kids that is not an array", True),
])
def test_a_signature_is_found_anywhere_in_the_field_tree(folder, shape, signed):
    src = _field_tree(folder / "src.pdf", shape)
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is signed
    assert outcome.incremental and _rotations(folder / "out.pdf") == [90]


def _form(path, fields, bodies, acroform=None, **raw):
    """Written by hand, as PyMuPDF's update_object stores ``5 0 R`` as the
    number 5: one page, an AcroForm whose /Fields is ``fields`` (or the
    /AcroForm ``acroform``), and ``bodies`` as objects 4, 5, ...; ``raw``
    goes to :func:`_raw_pdf`."""
    acroform = acroform or f"<< /Fields {fields} >>"
    return _raw_pdf(path, [
        f"<< /Type /Catalog /Pages 2 0 R /AcroForm {acroform} >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 /MediaBox [0 0 595 842] >>",
        "<< /Type /Page /Parent 2 0 R /Resources << >> >>", *bodies], **raw)


def _fields_through(path, bodies):
    """/Fields names object 5, whose body, like each of ``bodies``, may be
    a reference. Object 4 is a filled text field."""
    return _form(path, "5 0 R", ["<< /FT /Tx /T (a) /V (valor) >>", *bodies])


@pytest.mark.parametrize("case, bodies, signed", [
    ("a chain of references", ["6 0 R", "7 0 R", "8 0 R", "[4 0 R]"], False),
    # a loop is a tree the engine cannot follow: signed, and it ends
    ("a loop of references", ["6 0 R", "5 0 R"], True),
])
def test_references_to_references_are_followed_and_a_loop_ends(folder, case,
                                                               bodies, signed):
    src = _fields_through(folder / "src.pdf", bodies)
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is signed, case
    assert outcome.incremental


def _kid(parent, kid):
    """Field 4, with ``parent`` in its dictionary, over one kid, field 5,
    with ``kid`` in its own; object 6 is a signature value."""
    return [f"<< /T (p) {parent} /Kids [5 0 R] >>",
            f"<< /T (k) /Parent 4 0 R {kid} >>", SIG_V]


def _chain(first, hops, end):
    """Objects ``first``, ``first + 1``, ...: ``hops`` references, each to
    the next object, and then ``end``."""
    return [f"{first + step + 1} 0 R" for step in range(hops)] + [end]


# /Fields [4 0 R]. A field has the signature type by its own /FT or, when
# that is null or names no object, by its parent's. Any /FT but a name or
# null counts as /Sig; the /V decides all the same.
FIELD_TYPES = {
    "an /FT in a loop, a /V": (
        ["<< /FT 5 0 R /T (t) /V 7 0 R >>", "6 0 R", "5 0 R", SIG_V], True),
    "an /FT in a loop, no /V": (
        ["<< /FT 5 0 R /T (t) >>", "6 0 R", "5 0 R"], False),
    # 16 references in a row are past the limit (see the test of 15 and 16)
    "an /FT past the hop limit, a /V": (
        ["<< /FT 6 0 R /T (t) /V 5 0 R >>", SIG_V, *_chain(6, 16, "/Tx")],
        True),
    "an /FT two references away from /Tx, a /V": (
        ["<< /FT 6 0 R /T (t) /V 5 0 R >>", SIG_V, *_chain(6, 2, "/Tx")],
        False),
    "an /FT that is a number, a /V": (
        ["<< /FT 42 /T (t) /V 5 0 R >>", SIG_V], True),
    "an /FT that is a number, no /V": (["<< /FT 42 /T (t) >>"], False),
    "an /FT that is a string, a /V": (
        ["<< /FT (Sig) /T (t) /V 5 0 R >>", SIG_V], True),
    "an /FT that is a dictionary, a /V": (
        ["<< /FT << /Sig true >> /T (t) /V 5 0 R >>", SIG_V], True),
    "an /FT that is an array, a /V": (
        ["<< /FT [/Sig] /T (t) /V 5 0 R >>", SIG_V], True),
    "an /FT that names a number, a /V": (
        ["<< /FT 6 0 R /T (t) /V 5 0 R >>", SIG_V, "42"], True),
    "the name /Tx, a /V": (["<< /FT /Tx /T (t) /V 5 0 R >>", SIG_V], False),
    "no /FT under /Sig, a /V": (_kid("/FT /Sig", "/V 6 0 R"), True),
    "/FT null under /Sig, a /V": (_kid("/FT /Sig", "/FT null /V 6 0 R"), True),
    "/FT null under /Tx, a /V": (_kid("/FT /Tx", "/FT null /V 6 0 R"), False),
    "an /FT naming no object under /Sig, a /V": (
        _kid("/FT /Sig", "/FT 99 0 R /V 6 0 R"), True),
    "an /FT naming no object, none above, a /V": (
        _kid("", "/FT 99 0 R /V 6 0 R"), False),
    "the name /Tx under /Sig, a /V": (_kid("/FT /Sig", "/FT /Tx /V 6 0 R"),
                                      False),
    "a string /FT under /Sig, a /V": (_kid("/FT /Sig", "/FT (Sig) /V 6 0 R"),
                                      True),
    "a string /FT under /Tx, a /V": (_kid("/FT /Tx", "/FT (Sig) /V 6 0 R"),
                                     True),
    "an /FT in a loop under /Tx, a /V": (
        [*_kid("/FT /Tx", "/FT 7 0 R /V 6 0 R"), "8 0 R", "7 0 R"], True),
    "an /FT in a loop under /Tx, no /V": (
        [*_kid("/FT /Tx", "/FT 7 0 R"), "8 0 R", "7 0 R"], False),
    # a /V this cannot resolve counts as there
    "/FT /Sig, a /V in a loop": (
        ["<< /FT /Sig /T (t) /V 5 0 R >>", "6 0 R", "5 0 R"], True),
    "/FT /Sig, a /V past the hop limit": (
        ["<< /FT /Sig /T (t) /V 5 0 R >>", *_chain(5, 16, "null")], True),
}


@pytest.mark.parametrize("case", list(FIELD_TYPES))
def test_what_a_field_type_counts_as(folder, case):
    bodies, signed = FIELD_TYPES[case]
    src = _form(folder / "src.pdf", "[4 0 R]", bodies)
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is signed
    assert outcome.incremental


TEXT_FIELD = "<< /FT /Tx /T (t) /V (valor) >>"


def _references_at(where, links):
    """The /AcroForm and the objects 4, 5, ... of an unsigned form where
    the walk meets ``links`` objects in a row, each a reference to the
    next, at ``where``; the last names what an unsigned form has there."""
    first = {"/Kids": 5, "/V": 5, "/FT": 6}.get(where, 4)
    end = first + links
    return {
        "/AcroForm": ("4 0 R", [*_chain(first, links,
                                        f"<< /Fields [{end + 1} 0 R] >>"),
                                TEXT_FIELD]),
        "/Fields": ("<< /Fields 4 0 R >>",
                    [*_chain(first, links, f"[{end + 1} 0 R]"), TEXT_FIELD]),
        "a field": (None, _chain(first, links, TEXT_FIELD)),
        "/Kids": (None, ["<< /T (p) /Kids 5 0 R >>",
                         *_chain(first, links, f"[{end + 1} 0 R]"),
                         "<< /FT /Tx /T (k) /Parent 4 0 R /V (valor) >>"]),
        "/FT": (None, ["<< /FT 6 0 R /T (t) /V 5 0 R >>", SIG_V,
                       *_chain(first, links, "/Tx")]),
        "/V": (None, ["<< /FT /Sig /T (t) /V 5 0 R >>",
                      *_chain(first, links, "null")]),
    }[where]


@pytest.mark.parametrize("links, signed", [(15, False), (16, True)])
@pytest.mark.parametrize("where", ["/AcroForm", "/Fields", "a field", "/Kids",
                                   "/FT", "/V"])
def test_15_references_in_a_row_are_followed_and_16_count_as_signed(
        folder, where, links, signed):
    """The same limit wherever the walk follows a reference. MuPDF follows
    fewer by itself (nine to a field, eight to the AcroForm, measured with
    PyMuPDF 1.28.2) and then reads every key as null: an AcroForm or a
    field it gave up on must not read as an empty form."""
    acroform, bodies = _references_at(where, links)
    src = _form(folder / "src.pdf", "[4 0 R]", bodies, acroform=acroform)
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is signed
    assert outcome.incremental


@pytest.mark.parametrize("links", [11, 12, 16, 20])
@pytest.mark.parametrize("where", ["a field", "/AcroForm"])
def test_a_signature_past_the_references_mupdf_follows_counts_as_signed(
        folder, where, links):
    """A filled signature field, or an AcroForm over one, ``links``
    references away: past what MuPDF follows by itself, found up to 15
    references, and past that a tree the engine cannot follow."""
    end = 4 + links
    if where == "a field":
        acroform = None
        bodies = _chain(4, links, f"<< /FT /Sig /T (t) /V {end + 1} 0 R >>")
    else:
        acroform = "4 0 R"
        bodies = [*_chain(4, links, f"<< /Fields [{end + 1} 0 R] >>"),
                  f"<< /FT /Sig /T (t) /V {end + 2} 0 R >>"]
    src = _form(folder / "src.pdf", "[4 0 R]", [*bodies, SIG_V],
                acroform=acroform)
    with pymupdf.open(str(src)) as doc:
        # MuPDF alone reads no field there
        if where == "a field":
            assert doc.xref_get_key(4, "FT") == ("null", "null")
        else:
            assert doc.xref_get_key(-1, "Root/AcroForm/Fields") == (
                "null", "null")
        assert engine._has_signature(doc) is True


@pytest.mark.parametrize("fields", ["[4 0 R 5 0 R]", "[5 0 R 4 0 R]"],
                         ids=["the /Sig side listed first",
                              "the /Sig side listed last"])
@pytest.mark.parametrize("passed", ["/FT", "/V"])
def test_a_field_reached_from_two_parents_is_looked_at_with_each(folder,
                                                                 passed,
                                                                 fields):
    """Malformed but met: field 6 is a kid of 4 and of 5, and only what 4
    passes down makes it a signature. In either order one parent is
    walked first, so the kid is looked at again with what the other
    passes."""
    if passed == "/FT":
        parents = ["<< /FT /Sig /T (a) /Kids [6 0 R] >>",
                   "<< /FT /Tx /T (b) /Kids [6 0 R] >>"]
        kid = "<< /T (c) /V 7 0 R >>"
    else:
        parents = ["<< /T (a) /V 7 0 R /Kids [6 0 R] >>",
                   "<< /T (b) /Kids [6 0 R] >>"]
        kid = "<< /FT /Sig /T (c) >>"
    src = _form(folder / "src.pdf", fields, [*parents, kid, SIG_V])
    assert _rotate(src, folder / "out.pdf", [0], 90).signed


# /Fields lists field 5 and not its /Parent, 4 (ISO 32000-1 12.7.3.1: a
# field takes /FT and /V from its parent when it has none of its own).
# Object 6 is a signature value; 7, when there, the parent of 4.
PARENTS = {
    "/FT /Sig from the parent": (
        ["<< /FT /Sig /T (p) /Kids [5 0 R] >>",
         "<< /T (k) /Parent 4 0 R /V 6 0 R >>", SIG_V], True),
    "/V from the parent": (
        ["<< /T (p) /V 6 0 R /Kids [5 0 R] >>",
         "<< /FT /Sig /T (k) /Parent 4 0 R >>", SIG_V], True),
    "/FT /Sig from the grandparent": (
        ["<< /T (p) /Parent 7 0 R /Kids [5 0 R] >>",
         "<< /T (k) /Parent 4 0 R /V 6 0 R >>", SIG_V,
         "<< /FT /Sig /T (g) /Kids [4 0 R] >>"], True),
    "/V from the grandparent, over /Tx": (
        ["<< /FT /Tx /T (p) /Parent 7 0 R /Kids [5 0 R] >>",
         "<< /FT /Sig /T (k) /Parent 4 0 R >>", SIG_V,
         "<< /T (g) /V 6 0 R /Kids [4 0 R] >>"], True),
    "/Tx under /Sig: the nearer type counts": (
        ["<< /FT /Tx /T (p) /Parent 7 0 R /Kids [5 0 R] >>",
         "<< /T (k) /Parent 4 0 R /V 6 0 R >>", SIG_V,
         "<< /FT /Sig /T (g) /Kids [4 0 R] >>"], False),
    "/Sig under /Tx: the nearer type counts": (
        ["<< /FT /Sig /T (p) /Parent 7 0 R /Kids [5 0 R] >>",
         "<< /T (k) /Parent 4 0 R /V 6 0 R >>", SIG_V,
         "<< /FT /Tx /T (g) /Kids [4 0 R] >>"], True),
    "a /Tx parent": (
        ["<< /FT /Tx /T (p) /Kids [5 0 R] >>",
         "<< /T (k) /Parent 4 0 R /V 6 0 R >>", SIG_V], False),
    "a /Parent naming no object": (
        ["<< /FT /Sig /T (p) >>",
         "<< /T (k) /Parent 99 0 R /V 6 0 R >>", SIG_V], False),
    # a tree the engine cannot follow counts as signed, whatever it holds
    "a cycle of parents": (
        ["<< /T (p) /Parent 7 0 R >>",
         "<< /T (k) /Parent 4 0 R /V 6 0 R >>", SIG_V,
         "<< /T (g) /Parent 4 0 R >>"], True),
    "a /Parent that is no reference": (
        ["<< /FT /Tx /T (p) >>",
         "<< /T (k) /Parent << /FT /Tx >> /V 6 0 R >>", SIG_V], True),
}


@pytest.mark.parametrize("case", list(PARENTS))
def test_a_listed_field_takes_its_type_and_value_from_its_parents(folder,
                                                                  case):
    """Malformed but met: /Fields lists a kid and leaves out its parent.
    The walk reads each field /Fields lists with what its /Parent chain
    passes down, which it would not reach otherwise."""
    bodies, signed = PARENTS[case]
    src = _form(folder / "src.pdf", "[5 0 R]", bodies)
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is signed
    assert outcome.incremental and _rotations(folder / "out.pdf") == [90]


def test_a_listed_kid_of_a_signature_is_refused_when_written_whole(folder):
    """The same kid of a /Sig parent, the page skewed: MuPDF repairs the
    copy when it reads the page, and it can only be written whole."""
    bodies, _ = PARENTS["/FT /Sig from the parent"]
    src = _form(folder / "src.pdf", "[5 0 R]", bodies, skewed=(3,))
    data = src.read_bytes()
    listing = _listing(folder)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.message_key == "tool.rotate.err.signed_repaired"
    assert _listing(folder) == listing
    assert src.read_bytes() == data


@pytest.mark.parametrize("repaired", [False, True],
                         ids=["read in place", "repaired on open"])
def test_a_listed_field_reached_through_references_takes_its_parent(
        folder, repaired):
    """/Fields lists 4, which names a field 11 references away, past the
    nine MuPDF follows by itself: no key reads at 4, /Parent neither. The
    field has a /V, and its /Parent is a /Sig that /Fields leaves out:
    the /Parent is read where the keys were."""
    field = 4 + 11
    bodies = [*_chain(4, 11, (f"<< /T (k) /Parent {field + 1} 0 R"
                              f" /V {field + 2} 0 R >>")),
              f"<< /FT /Sig /T (p) /Kids [{field} 0 R] >>", SIG_V]
    src = _form(folder / "src.pdf", "[4 0 R]", bodies)
    if repaired:
        src = _repaired(src, folder / "repaired.pdf")
    with pymupdf.open(str(src)) as doc:
        assert doc.xref_get_key(4, "Parent") == ("null", "null")
        assert engine._has_signature(doc) is True
    if repaired:
        listing = _listing(folder)
        with pytest.raises(RotateRefused) as info:
            _rotate(src, folder / "out.pdf", [0], 90)
        assert info.value.message_key == "tool.rotate.err.signed_repaired"
        assert _listing(folder) == listing


# /Fields [4 0 R]: field 4 lists kid 5 in its /Kids, and 5 names another
# field, 7, as its /Parent (ISO 32000-1 12.7.3.1: a kid's /Parent is the
# field whose /Kids holds it). MuPDF reads the kid by its /Parent; for
# the first shape, with the kid on the page, it shows a filled signature
# field, "q.k". The kid is looked at both ways, each whole: the type and
# the /V must come by the same one. Object 6 is a signature value.
OTHER_PARENT = {
    "/Sig by its /Parent, /Tx by the /Kids": (
        "<< /FT /Tx /T (p) /Kids [5 0 R] >>",
        "<< /T (k) /Parent 7 0 R /V 6 0 R >>",
        ["<< /FT /Sig /T (q) /Kids [5 0 R] >>"], True),
    "a /Parent whose /Kids leaves it out": (
        "<< /FT /Tx /T (p) /Kids [5 0 R] >>",
        "<< /T (k) /Parent 7 0 R /V 6 0 R >>", ["<< /FT /Sig /T (q) >>"], True),
    "/Sig from the /Parent's own /Parent": (
        "<< /FT /Tx /T (p) /Kids [5 0 R] >>",
        "<< /T (k) /Parent 7 0 R /V 6 0 R >>",
        ["<< /T (q) /Parent 8 0 R >>", "<< /FT /Sig /T (g) >>"], True),
    # past the nine references MuPDF follows to it: its keys, and its
    # /Parent, are read where the walk found the kid
    "a kid 11 references away from the /Kids": (
        "<< /FT /Tx /T (p) /Kids [5 0 R] >>", "8 0 R",
        ["<< /FT /Sig /T (q) >>",
         *_chain(8, 10, "<< /T (k) /Parent 7 0 R /V 6 0 R >>")], True),
    "/V by its /Parent, its own /Sig": (
        "<< /T (p) /Kids [5 0 R] >>", "<< /FT /Sig /T (k) /Parent 7 0 R >>",
        ["<< /T (q) /V 6 0 R >>"], True),
    "/Tx by its /Parent": (
        "<< /FT /Tx /T (p) /Kids [5 0 R] >>",
        "<< /T (k) /Parent 7 0 R /V 6 0 R >>", ["<< /FT /Tx /T (q) >>"], False),
    "/Sig by the /Kids, the /V by its /Parent": (
        "<< /FT /Sig /T (p) /Kids [5 0 R] >>", "<< /T (k) /Parent 7 0 R >>",
        ["<< /FT /Tx /T (q) /V 6 0 R >>"], False),
    "a /Parent naming no object": (
        "<< /FT /Tx /T (p) /Kids [5 0 R] >>",
        "<< /T (k) /Parent 99 0 R /V 6 0 R >>", [], False),
    # a tree the engine cannot follow counts as signed, whatever it holds
    "a cycle of parents": (
        "<< /FT /Tx /T (p) /Kids [5 0 R] >>",
        "<< /T (k) /Parent 7 0 R /V 6 0 R >>", ["<< /T (q) /Parent 5 0 R >>"],
        True),
    "a /Parent that is no reference": (
        "<< /FT /Tx /T (p) /Kids [5 0 R] >>",
        "<< /T (k) /Parent << /FT /Tx >> /V 6 0 R >>", [], True),
}


@pytest.mark.parametrize("case", list(OTHER_PARENT))
def test_a_kid_whose_parent_is_another_field_takes_that_ones_chain(folder,
                                                                   case):
    parent, kid, others, signed = OTHER_PARENT[case]
    src = _form(folder / "src.pdf", "[4 0 R]", [parent, kid, SIG_V, *others])
    with pymupdf.open(str(src)) as doc:
        assert engine._has_signature(doc) is signed
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is signed and outcome.incremental


def test_a_kid_signed_by_another_parent_is_refused_when_written_whole(folder):
    """The first shape, the page skewed: MuPDF repairs the copy when it
    reads the page, and it can only be written whole."""
    parent, kid, others, _ = OTHER_PARENT["/Sig by its /Parent, /Tx by the /Kids"]
    src = _form(folder / "src.pdf", "[4 0 R]", [parent, kid, SIG_V, *others],
                skewed=(3,))
    data = src.read_bytes()
    listing = _listing(folder)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.message_key == "tool.rotate.err.signed_repaired"
    assert _listing(folder) == listing
    assert src.read_bytes() == data


@pytest.mark.parametrize("links", [0, 10], ids=["in place", "10 references away"])
def test_a_kid_of_the_field_that_lists_it_is_read_once(folder, monkeypatch,
                                                      links):
    """A kid's own /Parent chain is climbed only when it names another
    field than the one whose /Kids listed it: a kid whose /Parent is that
    field, or that has none, is read once. The field that lists them is
    in place, or 10 references away from /Fields: MuPDF reads no key
    there, and the walk reads them at the field itself. (Past an odd
    count it reads them one reference before the field, as
    _FieldReader.resolve says, and such a kid is climbed once more: one
    more read, the same answer.)"""
    field = 4 + links
    bodies = [*_chain(4, links, (f"<< /FT /Tx /T (p) /Kids [{field + 1} 0 R"
                                 f" {field + 2} 0 R] >>")),
              f"<< /T (a) /Parent {field} 0 R /V (x) >>", "<< /T (b) /V (y) >>"]
    src = _form(folder / "src.pdf", "[4 0 R]", bodies)
    reads, real = [], pymupdf.Document.xref_get_key

    def _counting(self, xref, key):
        if key == "FT":
            reads.append(xref)
        return real(self, xref, key)

    with pymupdf.open(str(src)) as doc:
        monkeypatch.setattr(pymupdf.Document, "xref_get_key", _counting)
        assert engine._has_signature(doc) is False
    assert sorted(reads) == sorted({4, field, field + 1, field + 2})


def test_a_parent_many_listed_fields_share_is_read_once(folder, monkeypatch):
    """200 kids, all in /Fields, under one parent that /Fields leaves out,
    itself under another: each /Parent is read once."""
    n = 200
    kids = " ".join(f"{6 + i} 0 R" for i in range(n))
    bodies = [f"<< /T (p) /Parent 5 0 R /Kids [{kids}] >>",
              "<< /FT /Tx /T (g) /Kids [4 0 R] >>",
              *(f"<< /T (k{i}) /Parent 4 0 R /V (x) >>" for i in range(n))]
    src = _form(folder / "src.pdf", f"[{kids}]", bodies)
    reads, real = [], pymupdf.Document.xref_get_key

    def _counting(self, xref, key):
        if key == "Parent":
            reads.append(xref)
        return real(self, xref, key)

    with pymupdf.open(str(src)) as doc:
        monkeypatch.setattr(pymupdf.Document, "xref_get_key", _counting)
        assert engine._has_signature(doc) is False
    assert sorted(reads) == list(range(4, 6 + n))


@pytest.mark.parametrize("repeats, signed", [(99_998, False), (99_999, True)],
                         ids=["at the cap", "one past it"])
def test_each_parent_climbed_counts_towards_the_cap(folder, repeats, signed):
    """/Fields repeats a kid whose /Parent chain is two fields long: each
    repeat and each parent is a field reached."""
    src = _form(folder / "src.pdf", "4 0 R", [
        "[" + " 5 0 R" * repeats + " ]", "<< /T (k) /Parent 6 0 R /V (x) >>",
        "<< /FT /Tx /T (p) /Parent 7 0 R >>", "<< /T (g) /Kids [6 0 R] >>"])
    with pymupdf.open(str(src)) as doc:
        assert engine._has_signature(doc) is signed


@pytest.mark.parametrize("kids, signed", [(49_999, False), (50_000, True)],
                         ids=["at the cap", "past it"])
def test_each_kid_looked_at_again_counts_towards_the_cap(folder, kids, signed):
    """/Fields [4]; 4 lists ``kids`` text fields, each with a /V and the
    /Parent 5, another text field. 4 is a field reached, and so is each
    kid, once by the /Kids and once more by its /Parent chain, where 5 is
    climbed once: 2 + 2 * kids in all, 100 000 for 49 999 kids and
    100 002 for 50 000."""
    refs = " ".join(f"{6 + i} 0 R" for i in range(kids))
    src = _form(folder / "src.pdf", "[4 0 R]", [
        f"<< /FT /Tx /T (p) /Kids [{refs}] >>", "<< /FT /Tx /T (q) >>",
        *["<< /T (k) /Parent 5 0 R /V (x) >>"] * kids])
    with pymupdf.open(str(src)) as doc:
        assert engine._has_signature(doc) is signed


# 60 entries, those past the objects free: a repair rebuilds the table
# from the objects it finds, 5 or 6 entries long. Object 4 is skewed, so
# MuPDF repairs the file when the look first reads it.
SHRINKING = {
    "/Fields": ("[50 0 R 4 0 R]", ["<< /FT /Tx /T (a) >>"]),
    "/Kids": ("[4 0 R]", ["<< /T (a) /Kids [5 0 R 50 0 R] >>",
                          "<< /FT /Tx /T (b) /Parent 4 0 R >>"]),
    "/FT": ("[4 0 R]", ["<< /FT 50 0 R /T (a) >>"]),
    "/V": ("[4 0 R]", ["<< /FT /Sig /T (a) /V 50 0 R >>"]),
}


@pytest.mark.parametrize("where", list(SHRINKING))
def test_a_table_mupdf_shrinks_while_the_look_reads_it(folder, where):
    """Object 50, named at ``where``, is in the table before the repair
    and past its end after it: a reference to no object, which reads as
    null. Read with the length the look took at the start, PyMuPDF
    raised ValueError or RuntimeError, and rotate_pages passed it on
    with no key."""
    fields, bodies = SHRINKING[where]
    src = _form(folder / "src.pdf", fields, bodies, skewed=(4,), entries=60)
    with pymupdf.open(str(src)) as doc:
        assert doc.xref_length() == 60 and not doc.is_repaired
        assert engine._has_signature(doc) is False
        assert doc.is_repaired and doc.xref_length() < 50
    dst = folder / "out.pdf"
    outcome = _rotate(src, dst, [0], 90)
    assert (outcome.signed, outcome.incremental) == (False, False)
    assert _rotations(dst) == [90]


# Object 4 is skewed: the repair MuPDF makes when the look first reads it
# takes what follows the objects, which the table does not list. Object 5
# is a signature value.
GROWING = {
    "a kid": ("[4 0 R]", ["<< /FT /Tx /T (a) /Kids [9 0 R] >>", SIG_V],
              "9 0 obj\n<< /FT /Sig /T (s) /Parent 4 0 R /V 5 0 R >>\nendobj\n"),
    "a /V": ("[4 0 R]", ["<< /FT /Sig /T (s) /V 9 0 R >>"],
             f"9 0 obj\n{SIG_V}\nendobj\n"),
    # Field 6 is read first (the walk takes the last of /Fields first), and
    # its /Kids, object 7, printed: [8 0 R]. The repair takes the last
    # "7 0 obj", [9 0 R]: what the look printed before belongs to the old
    # table, and a look that only checked the length would miss field 9.
    "a /Kids printed before the repair": (
        "[4 0 R 6 0 R]",
        ["<< /FT /Tx /T (a) >>", SIG_V, "<< /T (b) /Kids 7 0 R >>", "[8 0 R]",
         "<< /FT /Tx /T (c) /Parent 6 0 R >>"],
        ("7 0 obj\n[9 0 R]\nendobj\n"
         "9 0 obj\n<< /FT /Sig /T (d) /Parent 6 0 R /V 5 0 R >>\nendobj\n")),
    # Field 6 is read first, and its /Parent 7, a text field in the table:
    # what 7 passes down is kept for the fields that share it. The repair
    # takes the last "7 0 obj", a /Sig: a look that kept it would miss it.
    "a /Parent read before the repair": (
        "[4 0 R 6 0 R]",
        ["<< /FT /Tx /T (a) >>", SIG_V, "<< /T (k) /Parent 7 0 R /V 5 0 R >>",
         "<< /FT /Tx /T (p) /Kids [6 0 R] >>"],
        "7 0 obj\n<< /FT /Sig /T (p) /Kids [6 0 R] >>\nendobj\n"),
}


@pytest.mark.parametrize("case", list(GROWING))
def test_what_a_repair_adds_while_the_look_reads_is_looked_at(folder, case):
    """The look that read the old table found nothing; it is made again
    on the repaired one, which holds a filled /Sig."""
    fields, bodies, unlisted = GROWING[case]
    src = _form(folder / "src.pdf", fields, bodies, skewed=(4,),
                unlisted=unlisted)
    with pymupdf.open(str(src)) as doc:
        assert not doc.is_repaired
        assert engine._has_signature(doc) is True
        assert doc.is_repaired
    listing = _listing(folder)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.message_key == "tool.rotate.err.signed_repaired"
    assert _listing(folder) == listing


def test_a_look_a_shorter_table_cuts_short_is_made_again(folder):
    """/Fields [50 4 6] in a table of 60 entries, where 6 is free; a filled
    /Sig numbered 6 follows the objects. The walk reads 6 (null), then 4,
    whose entry is skewed: MuPDF repairs the file, the table shrinks and
    takes that 6, and 50 is past its end. The look stops there, before
    it reaches the /Sig; the one made again on the repaired table finds
    it."""
    src = _form(folder / "src.pdf", "[50 0 R 4 0 R 6 0 R]",
                ["<< /FT /Tx /T (a) >>", SIG_V], skewed=(4,), entries=60,
                unlisted="6 0 obj\n<< /FT /Sig /T (s) /V 5 0 R >>\nendobj\n")
    with pymupdf.open(str(src)) as doc:
        assert not doc.is_repaired
        assert engine._has_signature(doc) is True
        assert doc.is_repaired and doc.xref_length() < 50
    listing = _listing(folder)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.message_key == "tool.rotate.err.signed_repaired"
    assert _listing(folder) == listing


def test_a_table_that_changes_under_both_looks_counts_as_signed(folder,
                                                                monkeypatch):
    """MuPDF repairs a document once: in PyMuPDF 1.28.2 the table does not
    change under the second look too. Were it to, what neither look could
    finish counts as signed. Simulated here: after the read error of each
    look (object 5, nested 300 deep), the table is shorter than 5."""
    src = _form(folder / "src.pdf", "[4 0 R]",
                ["<< /FT 5 0 R /T (a) >>", _nested(300)])
    calls, real = [], pymupdf.Document.xref_length

    def _shrinking(self):
        # The odd calls are each look's reader taking the length; the even
        # ones, the check after the read error.
        calls.append(1)
        return real(self) if len(calls) % 2 else 1

    with pymupdf.open(str(src)) as doc:
        monkeypatch.setattr(pymupdf.Document, "xref_length", _shrinking)
        assert engine._has_signature(doc) is True
    assert len(calls) == 4


def test_the_table_length_is_read_once_per_look(folder, monkeypatch):
    """PyMuPDF asks MuPDF for the length afresh at each call: asked at
    every step instead, it took the worst tree measured from 3.5 s to
    9.9 s (Windows). A count, not a clock: the times vary with the load
    of the machine, the count does not."""
    src = _shared_chains(folder / "src.pdf", 1000)
    calls, real = [], pymupdf.Document.xref_length

    def _counting(self):
        calls.append(1)
        return real(self)

    with pymupdf.open(str(src)) as doc:
        monkeypatch.setattr(pymupdf.Document, "xref_length", _counting)
        assert engine._has_signature(doc) is False
    assert len(calls) == 1


def _dag(path, depth, extra):
    """``depth + 1`` layers of two fields, each over both fields of the
    next layer: ``2 ** depth`` ways down from a field of the first layer
    to one of the last. ``extra[(layer, side)]`` goes in that field's
    dictionary, ``{sig}`` in it standing for the signature value."""
    sig = f"{4 + 2 * (depth + 1)} 0 R"
    bodies = []
    for layer in range(depth + 1):
        kids = ("" if layer == depth else
                f"/Kids [{6 + 2 * layer} 0 R {7 + 2 * layer} 0 R]")
        for side in range(2):
            own = extra.get((layer, side), "").format(sig=sig)
            bodies.append(f"<< /T (f{layer}{side}) {own} {kids} >>")
    return _form(path, "[4 0 R 5 0 R]", [*bodies, SIG_V])


DEPTH = 8


@pytest.mark.parametrize("extra, signed", [
    ({(0, 0): "/FT /Sig", (DEPTH, 1): "/V {sig}"}, True),
    ({(0, 1): "/V {sig}", (DEPTH, 0): "/FT /Sig"}, True),
    # the type and the value come down by different fields: no field has both
    ({(0, 0): "/FT /Sig", (0, 1): "/V {sig}"}, False),
], ids=["/Sig at the top, /V at the bottom",
        "/V at the top, /Sig at the bottom",
        "/Sig and /V on two different roots"])
def test_shared_kids_are_looked_at_once_for_each_inherited_value(
        folder, monkeypatch, extra, signed):
    """Each field is read at most once for each of the three inherited
    values the walk can carry on with (neither, the type, the /V); a walk
    down every way would read a field of the last layer 2 ** DEPTH times
    for each root."""
    src = _dag(folder / "src.pdf", DEPTH, extra)
    reads, real = [], pymupdf.Document.xref_get_key

    def _counting(self, xref, key):
        if key == "FT":
            reads.append(xref)
        return real(self, xref, key)

    monkeypatch.setattr(pymupdf.Document, "xref_get_key", _counting)
    assert _rotate(src, folder / "out.pdf", [0], 90).signed is signed
    assert reads and max(reads.count(xref) for xref in set(reads)) <= 3


def test_parents_of_many_types_pass_down_one_answer(folder, monkeypatch):
    """50 parents, each of a type of its own (/A0 to /A49), over one kid
    whose /Kids holds 50 fields. A parent passes down whether its type is
    /Sig, not the name: the kid and its own kids are read at most three
    times each, not once for each name."""
    n = 50
    kid, grandkids = 4 + n, range(5 + n, 5 + 2 * n)
    parents = [f"<< /T (p{i}) /FT /A{i} /Kids [{kid} 0 R] >>" for i in range(n)]
    kids = " ".join(f"{g} 0 R" for g in grandkids)
    roots = " ".join(f"{4 + i} 0 R" for i in range(n))
    src = _form(folder / "src.pdf", f"[{roots}]",
                [*parents, f"<< /T (k) /Kids [{kids}] >>",
                 *(f"<< /T (g{i}) >>" for i in range(n))])
    reads, real = [], pymupdf.Document.xref_get_key

    def _counting(self, xref, key):
        if key == "FT":
            reads.append(xref)
        return real(self, xref, key)

    monkeypatch.setattr(pymupdf.Document, "xref_get_key", _counting)
    assert _rotate(src, folder / "out.pdf", [0], 90).signed is False
    assert {kid, *grandkids} <= set(reads)
    assert max(reads.count(xref) for xref in set(reads)) <= 3


@pytest.mark.parametrize("n, signed", [(315, False), (316, True)])
def test_fields_past_the_visit_cap_count_as_signed(folder, n, signed):
    """Fields whose /Kids all name one array that lists them all: the walk
    reaches each field once per field, ``n + n * n`` in all, 99 540 for
    315 and 100 172 for 316, against a cap of 100 000. None is a
    signature; past the cap it counts as signed all the same."""
    refs = " ".join(f"{5 + i} 0 R" for i in range(n))
    bodies = [f"[{refs}]", *(f"<< /FT /Tx /T (t{i}) /Kids 4 0 R >>"
                             for i in range(n))]
    src = _form(folder / "src.pdf", "4 0 R", bodies)
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is signed and outcome.incremental


@pytest.mark.parametrize("count, signed", [(100_000, False), (100_001, True)],
                         ids=["at the cap", "one past it"])
def test_every_field_reached_counts_towards_the_cap(folder, count, signed):
    """/Fields repeats one text field: each repeat is a field reached."""
    src = _form(folder / "src.pdf", "4 0 R",
                ["[" + " 5 0 R" * count + " ]", "<< /FT /Tx /T (t) >>"])
    assert _rotate(src, folder / "out.pdf", [0], 90).signed is signed


def test_a_form_of_5000_fields_each_over_a_widget_is_read_in_full(folder):
    """A shape forms have: the limits leave it alone."""
    n = 5000
    bodies = []
    for i in range(n):
        field, widget = 4 + 2 * i, 5 + 2 * i
        bodies += [f"<< /FT /Tx /T (f{i}) /V (valor {i}) /Kids [{widget} 0 R] >>",
                   (f"<< /Type /Annot /Subtype /Widget /Rect [0 0 9 9] /P 3 0 R"
                    f" /Parent {field} 0 R >>")]
    roots = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    src = _form(folder / "src.pdf", f"[{roots}]", bodies)
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is False and outcome.incremental


@pytest.mark.parametrize("over, signed", [(0, False), (1, True)],
                         ids=["8 000 000 in all", "one more"])
@pytest.mark.parametrize("where, besides", [("in place", 18), ("printed", 125)])
def test_what_mupdf_hands_back_is_capped_at_8_000_000_characters(folder,
                                                                  where,
                                                                  besides,
                                                                  over,
                                                                  signed):
    """One text field whose /V is a string: 8 000 000 characters taken in
    all pass, one more does not. Besides the string, the look takes
    "[4 0 R]" (/Fields), "/Tx" (/FT) and "null" twice (/Kids, /Parent):
    18. A /V that names object 5 takes "5 0 R" too, and the print of 5,
    the string in its parentheses and 100 more: 125."""
    value = "(" + "a" * (8_000_000 - besides + over) + ")"
    bodies = ([f"<< /FT /Tx /T (t) /V {value} >>"] if where == "in place"
              else ["<< /FT /Tx /T (t) /V 5 0 R >>", value])
    src = _form(folder / "src.pdf", "[4 0 R]", bodies)
    with pymupdf.open(str(src)) as doc:
        assert engine._has_signature(doc) is signed


@pytest.mark.parametrize("n, signed", [(35, False), (45, True)])
def test_a_long_print_counts_every_character(folder, n, signed):
    """``n`` fields with no /V, each /FT naming an array of its own of
    100 000 zeros: each print counts its 200 001 characters besides its
    100, about 200 120 for each field in all, and the 8 000 000 run out
    at the 40th. Counted at 100 each, 45 fields would stay far under."""
    array = "[" + "0 " * 100_000 + "]"
    bodies = []
    for i in range(n):
        bodies += [f"<< /FT {5 + 2 * i} 0 R /T (t{i}) >>", array]
    roots = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    src = _form(folder / "src.pdf", f"[{roots}]", bodies)
    with pymupdf.open(str(src)) as doc:
        assert engine._has_signature(doc) is signed


@pytest.mark.parametrize("n, signed", [(8000, False), (10_000, True)])
def test_each_object_printed_counts_100_characters_more(folder, n, signed):
    """``n`` fields, each /FT a chain of 15 references of its own to /Tx:
    8 objects printed for each, about 895 characters counted with the 100
    of each print, 95 without. 8000 fields stay under the 8 000 000;
    10 000 do not."""
    per = 17
    bodies = []
    for i in range(n):
        first = 4 + i * per
        bodies += [f"<< /FT {first + 1} 0 R /T (t{i}) >>",
                   *_chain(first + 1, 15, "/Tx")]
    roots = " ".join(f"{4 + i * per} 0 R" for i in range(n))
    src = _form(folder / "src.pdf", f"[{roots}]", bodies)
    assert _rotate(src, folder / "out.pdf", [0], 90).signed is signed


def _shared_chains(path, n, links=14):
    """``n`` fields, each with the same /FT, /V and /Kids: an /FT in a
    loop, and a /V and a /Kids each ``links`` references away from null."""
    ft = 4 + n
    v = ft + 2
    kids = v + links + 1
    field = f"<< /FT {ft} 0 R /T (t) /V {v} 0 R /Kids {kids} 0 R >>"
    shared = [f"{ft + 1} 0 R", f"{ft} 0 R",
              *_chain(v, links, "null"), *_chain(kids, links, "null")]
    roots = " ".join(f"{4 + i} 0 R" for i in range(n))
    return _form(path, f"[{roots}]", [field] * n + shared)


def _radio_groups(path, groups, buttons):
    """Fields over widgets that have none of /FT, /V and /Kids."""
    bodies, roots = [], []
    for g in range(groups):
        group = 4 + g * (1 + buttons)
        roots.append(f"{group} 0 R")
        kids = " ".join(f"{group + 1 + b} 0 R" for b in range(buttons))
        bodies.append(f"<< /FT /Btn /Ff 49152 /T (g{g}) /V /b0 /Kids [{kids}] >>")
        bodies += [(f"<< /Type /Annot /Subtype /Widget /Rect [0 0 9 9] /P 3 0 R"
                    f" /Parent {group} 0 R /AS /Off >>")] * buttons
    return _form(path, f"[{' '.join(roots)}]", bodies)


@pytest.mark.parametrize("shape", ["200 fields over shared chains",
                                   "radio groups over widgets"])
def test_each_object_is_printed_at_most_once(folder, monkeypatch, shape):
    """Printing an object is how PyMuPDF tells what it is, and what costs
    time and memory. A field tree whose values are written in place needs
    none; one of widgets as kids none either."""
    if shape == "200 fields over shared chains":
        src = _shared_chains(folder / "src.pdf", 200)
    else:
        src = _radio_groups(folder / "src.pdf", 200, 5)
    prints, real = [], pymupdf.Document.xref_object

    def _counting(self, xref, *args, **kwargs):
        prints.append(xref)
        return real(self, xref, *args, **kwargs)

    with pymupdf.open(str(src)) as doc:
        monkeypatch.setattr(pymupdf.Document, "xref_object", _counting)
        assert engine._has_signature(doc) is False
    if shape == "radio groups over widgets":
        assert prints == []
    else:
        assert prints and max(prints.count(xref) for xref in set(prints)) == 1


def _one_array_for_every_ft(path, n, length):
    """``n`` fields whose /FT all name one array of ``length`` numbers."""
    array = "[" + " ".join(str(i % 1000) for i in range(length)) + "]"
    roots = " ".join(f"{4 + i} 0 R" for i in range(n))
    return _form(path, f"[{roots}]",
                 [f"<< /FT {4 + n} 0 R /T (t) >>"] * n + [array])


def test_fields_that_all_name_one_big_object_are_read_in_seconds(folder):
    """2000 fields whose /FT names one array of a million numbers, 4 MB:
    printed for every field, the look took 79 s (Windows, PyMuPDF
    1.28.2); printed once, 0.15 s. 10 s leaves room for a slow runner."""
    src = _one_array_for_every_ft(folder / "src.pdf", 2000, 1_000_000)
    with pymupdf.open(str(src)) as doc:
        start = time.perf_counter()
        assert engine._has_signature(doc) is False
        assert time.perf_counter() - start < 10


def test_a_fields_array_past_the_character_budget_is_never_listed(folder):
    """/Fields repeats one field two million times, 12 MB, past the
    8 000 000 characters: the read of /Fields itself runs out of the
    budget, and nothing is listed. Listed, the references took 178 MB of
    Python memory (Windows, PyMuPDF 1.28.2); refused there, 24 MB. Past
    the budget, it counts as signed."""
    src = _form(folder / "src.pdf", "[" + " 4 0 R" * 2_000_000 + " ]",
                ["<< /FT /Tx /T (t) >>"])
    with pymupdf.open(str(src)) as doc:
        tracemalloc.start()
        try:
            assert engine._has_signature(doc) is True
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert peak < 64 * 1024 * 1024


def test_references_past_the_visit_cap_are_counted_before_they_are_listed(
        folder):
    """/Fields holds 600 000 references, each to an object number of its
    own, 7.2 MB: under the 8 000 000 characters, so its read goes
    through, and past the 100 000 fields reached before any is listed.
    Listed first, the numbers took the peak of Python memory from 14 MB
    to 28 MB (Windows, PyMuPDF 1.28.2)."""
    count = 600_000
    fields = "[" + " ".join(f"{1_000_000 + i} 0 R" for i in range(count)) + "]"
    src = _form(folder / "src.pdf", fields, ["<< /FT /Tx /T (t) >>"])
    with pymupdf.open(str(src)) as doc:
        tracemalloc.start()
        try:
            assert engine._has_signature(doc) is True
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert peak < 20 * 1024 * 1024


def _nested(depth):
    return "[" * depth + "0" + "]" * depth


# What MuPDF cannot read: an object nested 256 deep or more, and one the
# table lists where there is none (object 50, of 60 entries). In PyMuPDF
# 1.28.2, xref_get_key raises FzErrorLimit and FzErrorFormat for them, and
# so does xref_object with PYMUPDF_USE_EXTRA=0; with PyMuPDF's C++ extra,
# the default, xref_object raises a RuntimeError, "code=5: ..." and
# "code=7: ...". A listed object that is not there also makes MuPDF
# repair the file.
_EXTRA = getattr(pymupdf, "g_use_extra", True)
UNREADABLE = {
    "an /FT nested 300 deep": (
        "[4 0 R]", [f"<< /FT {_nested(300)} /T (a) >>"], {},
        lambda doc: doc.xref_get_key(4, "FT"), pymupdf.mupdf.FzErrorLimit),
    "an /FT naming an object nested 300 deep": (
        "[4 0 R]", ["<< /FT 5 0 R /T (a) >>", _nested(300)], {},
        lambda doc: doc.xref_object(5, compressed=True),
        RuntimeError if _EXTRA else pymupdf.mupdf.FzErrorLimit),
    "a listed field that is not there": (
        "[50 0 R]", ["<< /FT /Tx /T (a) >>"],
        {"entries": 60, "misplaced": (50,)},
        lambda doc: doc.xref_get_key(50, "FT"), pymupdf.mupdf.FzErrorFormat),
    "an /FT naming an object that is not there": (
        "[4 0 R]", ["<< /FT 50 0 R /T (a) >>"],
        {"entries": 60, "misplaced": (50,)},
        lambda doc: doc.xref_object(50, compressed=True),
        RuntimeError if _EXTRA else pymupdf.mupdf.FzErrorFormat),
}


@pytest.mark.parametrize("case", list(UNREADABLE))
def test_what_mupdf_cannot_read_counts_as_signed(folder, case):
    """A field tree that cannot be read cannot be followed. The error
    reached rotate_pages with no key."""
    fields, bodies, raw, read, error = UNREADABLE[case]
    src = _form(folder / "src.pdf", fields, bodies, **raw)
    with pymupdf.open(str(src)) as doc, pytest.raises(error) as info:
        read(doc)
    assert type(info.value) is error
    assert re.match(r"code=[57]: ", str(info.value))
    with pymupdf.open(str(src)) as doc:
        assert engine._has_signature(doc) is True
        repaired = doc.is_repaired
    dst = folder / "out.pdf"
    if repaired:
        listing = _listing(folder)
        with pytest.raises(RotateRefused) as refused:
            _rotate(src, dst, [0], 90)
        assert refused.value.message_key == "tool.rotate.err.signed_repaired"
        assert _listing(folder) == listing
    else:
        outcome = _rotate(src, dst, [0], 90)
        assert outcome.signed and outcome.incremental
        assert _rotations(dst) == [90]


@pytest.mark.parametrize("error", [
    RuntimeError("code=2: a MuPDF error that is no unreadable object"),
    pymupdf.mupdf.FzErrorArgument("a MuPDF error that is no unreadable object"),
    ValueError("bad xref"), TypeError("a programming error")],
    ids=["RuntimeError code=2", "FzErrorArgument", "ValueError in the table",
         "TypeError"])
def test_an_error_that_is_no_mupdf_read_error_is_not_swallowed(
        folder, monkeypatch, error):
    """Only what MuPDF raises for an object it cannot read, or one past a
    table a repair shortened, is taken to mean anything."""
    src = _form(folder / "src.pdf", "[4 0 R]", ["<< /FT 5 0 R /T (a) >>", "/Tx"])

    def _raising(self, *_a, **_k):
        raise error

    with pymupdf.open(str(src)) as doc:
        monkeypatch.setattr(pymupdf.Document, "xref_object", _raising)
        with pytest.raises(type(error)) as info:
            engine._has_signature(doc)
    assert info.value is error


@pytest.mark.parametrize("missing", [["FzErrorLimit"], ["FzErrorFormat"],
                                     ["FzErrorLimit", "FzErrorFormat"]],
                         ids=["no FzErrorLimit", "no FzErrorFormat", "neither"])
def test_a_pymupdf_without_the_read_errors_still_rotates(folder, monkeypatch,
                                                         missing):
    """The AUR package takes the system's PyMuPDF, of any version. One
    whose pymupdf.mupdf lacks these classes must still rotate a PDF with
    a form, and take no other MuPDF error for an object it cannot read."""
    for name in missing:
        monkeypatch.delattr(pymupdf.mupdf, name)
    src = _plain(folder / "src.pdf")
    outcome = _rotate(src, folder / "out.pdf", [0], 90)
    assert outcome.signed is False and outcome.incremental
    assert _rotations(folder / "out.pdf") == [90, 0, 0, 0]
    other = pymupdf.mupdf.FzErrorArgument("a MuPDF error of another kind")
    form = _form(folder / "form.pdf", "[4 0 R]", ["<< /FT 5 0 R /T (a) >>", "/Tx"])

    def _raising(self, *_a, **_k):
        raise other

    with pymupdf.open(str(form)) as doc:
        monkeypatch.setattr(pymupdf.Document, "xref_object", _raising)
        with pytest.raises(pymupdf.mupdf.FzErrorArgument) as info:
            engine._has_signature(doc)
    assert info.value is other


@pytest.mark.parametrize("field", ["filled", "empty"])
@pytest.mark.parametrize("who", ["user", "owner"])
@pytest.mark.parametrize("cipher", sorted(set(CIPHERS) - {"owner_only_aes256"}))
def test_looking_for_a_signature_leaves_the_key_alone(folder, cipher, who,
                                                      field):
    """The defect of PyMuPDF 1.28.2 that ``_needs_pass`` describes would
    show here: an owner's permissions dropped, and /Lang, the labels and
    the attachment names unreadable after the save."""
    method, _ = CIPHERS[cipher]
    doc = _rich_doc()
    (_add_signature if field == "filled" else _add_empty_signature)(doc)
    src = _save(doc, folder / "src.pdf", encryption=method, user_pw=USER_PW,
                owner_pw=OWNER_PW, permissions=PERMS)
    dst = folder / "out.pdf"
    before = {pw: _facts(src, pw) for pw in (USER_PW, OWNER_PW)}
    structure = _structure(src, USER_PW)
    assert structure["lang"][1] == "pt-PT" and structure["labels"]
    assert "anexo.txt" in structure["attachments"]
    outcome = _rotate(src, dst, [0], 90, USER_PW if who == "user" else OWNER_PW)
    assert outcome.signed is (field == "filled") and outcome.incremental
    for pw in (USER_PW, OWNER_PW):
        after = _facts(dst, pw)
        for key in ("needs_pass", "level", "method", "permissions"):
            assert after[key] == before[pw][key], (pw, key)
    assert before[USER_PW]["permissions"] != before[OWNER_PW]["permissions"]
    assert _structure(dst, USER_PW) == structure
    assert _structure(dst, OWNER_PW) == structure


# ── refusals before anything is written ──────────────────────────────────

SECRET = "palavra-SECRETA-ç-42"


def _no_password_in(exc, caplog):
    text = (str(exc) + repr(exc) + repr(exc.args)
            + "".join(traceback.format_exception(exc)) + caplog.text)
    return SECRET not in text and USER_PW not in text


@pytest.mark.parametrize("password", [SECRET, ""])
def test_a_wrong_password_is_refused_and_never_repeated(folder, caplog,
                                                         password):
    caplog.set_level(logging.DEBUG)
    src = _encrypted(folder / "locked.pdf")
    listing = _listing(folder)
    with pytest.raises(RotatePasswordError) as info:
        _rotate(src, folder / "out.pdf", [0], 90, password)
    assert info.value.message_key == "tool.err.wrong_password"
    assert _no_password_in(info.value, caplog)
    assert _listing(folder) == listing


def test_the_right_password_is_in_no_message_either(folder, caplog,
                                                    monkeypatch):
    caplog.set_level(logging.DEBUG)
    src = _encrypted(folder / "locked.pdf")
    outcome = _rotate(src, folder / "ok.pdf", [0], 90, USER_PW)
    assert USER_PW not in repr(outcome) + caplog.text
    _repaired_after_the_save(monkeypatch, lambda: True)
    with pytest.raises(RotateVerifyError) as info:
        _rotate(src, folder / "out.pdf", [0], 90, USER_PW)
    assert _no_password_in(info.value, caplog)


@pytest.mark.parametrize("raw, where", [("45", "own"), ("45", "inherited")])
def test_a_page_to_rotate_that_is_not_at_a_right_angle_is_refused(folder,
                                                                  raw, where):
    src = (_own_rotate(folder / "src.pdf", [raw, None]) if where == "own"
           else _inherited(folder / "src.pdf", rotate=raw, n=2))
    listing = _listing(folder)
    with pytest.raises(UnsupportedPageGeometry) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.page_index == 0
    assert info.value.reason == "/Rotate 45"
    assert _listing(folder) == listing


def test_a_page_not_at_a_right_angle_that_is_not_rotated_is_left_alone(folder):
    src = _own_rotate(folder / "src.pdf", [None, "45"])
    dst = folder / "out.pdf"
    outcome = _rotate(src, dst, [0], 90)
    assert _rotations(dst)[0] == 90
    assert _own_keys(dst)[1] == ("int", "45")
    assert outcome.rotations_before[1] == outcome.rotations_after[1]


@pytest.mark.parametrize("angle", [0, 45, 360, -90, 450, 90.0, True, "90", None])
def test_an_angle_the_panel_never_offers_is_a_value_error(folder, monkeypatch,
                                                          angle):
    src = _plain(folder / "src.pdf")
    calls = []
    monkeypatch.setattr(tempfile, "mkstemp", lambda *a, **k: calls.append(a))
    with pytest.raises(ValueError):
        _rotate(src, folder / "out.pdf", [0], angle)
    assert calls == []
    assert _listing(folder) == ["src.pdf"]


@pytest.mark.parametrize("pages", [[], [4], [0, 7], [-1], [True], ["1"], [1.0]])
def test_a_page_that_is_not_in_the_document_is_a_value_error(folder, pages):
    src = _plain(folder / "src.pdf")
    with pytest.raises(ValueError):
        _rotate(src, folder / "out.pdf", pages, 90)
    assert _listing(folder) == ["src.pdf"]


def test_angles_offered():
    assert ANGLES == (90, 180, 270)


def _png(path):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), False)
    Path(path).write_bytes(pix.tobytes("png"))
    return path


def test_a_file_that_is_not_a_pdf_is_refused(folder):
    src = _png(folder / "imagem.pdf")
    with pytest.raises(RotateRefused) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.message_key == "msg.select_valid_pdf"
    assert _listing(folder) == ["imagem.pdf"]


@pytest.mark.parametrize("acroform, signed", [
    ("/AcroForm << /Fields [3 0 R] >>", True), ("", False)],
    ids=["a filled signature field", "no AcroForm"])
def test_a_catalog_written_in_the_trailer_is_refused(folder, acroform, signed):
    """ISO 32000-1 7.7.2 wants the trailer's /Root a reference. MuPDF
    opens such a file, but its catalog is no object to read back after
    the save. Looking for a signature reads it all the same."""
    src = _raw_pdf(folder / "src.pdf", [
        "<< /Type /Pages /Kids [2 0 R] /Count 1 /MediaBox [0 0 595 842] >>",
        "<< /Type /Page /Parent 1 0 R /Resources << >> >>",
        "<< /FT /Sig /T (s) /V 4 0 R >>", SIG_V],
        root=f"<< /Type /Catalog /Pages 1 0 R {acroform} >>")
    with pymupdf.open(str(src)) as doc:
        assert (doc.page_count, doc.pdf_catalog()) == (1, 0)
        assert engine._has_signature(doc) is signed
    data = src.read_bytes()
    dst = folder / "destino existente.pdf"
    dst.write_bytes(PREVIOUS)
    listing = _listing(folder)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, dst, [0], 90)
    assert info.value.message_key == "msg.select_valid_pdf"
    assert info.value.reason == "catalog not an object"
    assert dst.read_bytes() == PREVIOUS
    assert src.read_bytes() == data
    assert _listing(folder) == listing


def _first_bytes(count):
    doc = pymupdf.open()
    for i in range(3):
        doc.new_page().insert_text((72, 72), f"pagina {i}")
    data = doc.tobytes()
    doc.close()
    return data[:count]


UNOPENABLE = {
    "only the header": (lambda: b"%PDF-1.7\n", "FileDataError"),
    "garbage after the header": (
        lambda: b"%PDF-1.7\n" + bytes(range(256)) * 2, "FileDataError"),
    "cut at 300 bytes": (lambda: _first_bytes(300), "FileDataError"),
    "empty": (lambda: b"", "EmptyFileError"),
}


@pytest.mark.parametrize("case", sorted(UNOPENABLE))
def test_a_source_mupdf_cannot_open_is_refused_and_leaves_nothing(folder,
                                                                  case):
    """On Windows the copy of such a file stayed next to the destination:
    the error MuPDF raised held its stream open while the cleanup ran."""
    build, error = UNOPENABLE[case]
    data = build()
    src = folder / "danificado.pdf"
    src.write_bytes(data)
    dst = folder / "destino existente.pdf"
    dst.write_bytes(PREVIOUS)
    listing = _listing(folder)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, dst, [0], 90)
    assert info.value.message_key == "msg.select_valid_pdf"
    assert info.value.reason == f"unreadable: {error}"
    assert not isinstance(info.value, RuntimeError)
    assert dst.read_bytes() == PREVIOUS
    assert src.read_bytes() == data
    assert _listing(folder) == listing


def test_a_copy_that_is_gone_before_it_is_opened_is_refused(folder,
                                                            monkeypatch):
    src = _plain(folder / "src.pdf")
    monkeypatch.setattr(shutil, "copyfile", lambda _s, d, **_k: os.remove(d))
    with pytest.raises(RotateRefused) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.message_key == "msg.select_valid_pdf"
    assert info.value.reason == "unreadable: FileNotFoundError"
    assert _listing(folder) == ["src.pdf"]


def test_a_mupdf_error_while_opening_that_is_no_runtime_error_is_refused(
        folder, monkeypatch):
    """Raised inside ``Document.__init__`` after the stream is open, where
    PyMuPDF passes MuPDF's own errors on unconverted."""
    src = _plain(folder / "src.pdf")
    dst = folder / "destino existente.pdf"
    dst.write_bytes(PREVIOUS)
    listing = _listing(folder)

    def _broken(self, *_a, **_k):
        raise pymupdf.mupdf.FzErrorFormat("broken object")

    monkeypatch.setattr(pymupdf.Document, "init_doc", _broken)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, dst, [0], 90)
    assert info.value.message_key == "msg.select_valid_pdf"
    assert info.value.reason == "unreadable: FzErrorFormat"
    assert dst.read_bytes() == PREVIOUS
    assert _listing(folder) == listing


def test_an_open_document_reached_only_through_the_context_is_released(
        folder, monkeypatch):
    """A library raising one error while handling another, with no
    ``from``: the frame that holds the document is only in the first
    error, which the second keeps as ``__context__``."""
    src = _plain(folder / "src.pdf")
    real_open = pymupdf.open

    def _holds_it(path):
        doc = real_open(path)  # noqa: F841 - what the frame keeps open
        raise LookupError("failed with the document open")

    def _open(path, *_a, **_k):
        try:
            return _holds_it(path)
        except LookupError:
            raise pymupdf.FileDataError("cannot open")

    monkeypatch.setattr(pymupdf, "open", _open)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    cause = info.value.__cause__
    assert isinstance(cause, pymupdf.FileDataError)
    assert cause.__cause__ is None and isinstance(cause.__context__,
                                                  LookupError)
    assert _listing(folder) == ["src.pdf"]


def test_an_open_document_reached_only_through_the_cause_is_released(
        folder, monkeypatch):
    """``raise ... from`` an error that is no longer being handled: the
    frame that holds the copy open is only in ``__cause__``."""
    src = _plain(folder / "src.pdf")

    def _holds_it(path):
        doc = pymupdf.open(path)  # noqa: F841 - what the frame keeps open
        raise LookupError("failed with the copy open")

    def _save_incr(self):
        try:
            _holds_it(self.name)
        except LookupError as exc:
            held = exc
        raise OSError(5, "refused") from held

    monkeypatch.setattr(pymupdf.Document, "saveIncr", _save_incr)
    with pytest.raises(OSError) as info:
        _rotate(src, folder / "out.pdf", [0], 90)
    assert info.value.__context__ is None
    assert isinstance(info.value.__cause__, LookupError)
    assert _listing(folder) == ["src.pdf"]


def _same_file(case, src, folder):
    """``src`` under another name, or a skip that says why there is none."""
    if case == "the same path":
        return src
    if case == "another case":
        if sys.platform != "win32":
            pytest.skip("names differing only in case are one file on "
                        "Windows only")
        return folder / src.name.upper()
    link = folder / "ligação.pdf"
    try:
        os.link(src, link)
    except OSError as exc:
        pytest.skip(f"no hard link on this file system: {exc}")
    return link


@pytest.mark.parametrize("case", ["the same path", "a hard link",
                                  "another case"])
def test_the_source_as_destination_is_refused_before_any_write(folder,
                                                               monkeypatch,
                                                               case):
    src = _plain(folder / "src.pdf")
    dst = _same_file(case, src, folder)
    calls = []
    monkeypatch.setattr(tempfile, "mkstemp", lambda *a, **k: calls.append(a))
    sha = _sha(src)
    listing = _listing(folder)
    with pytest.raises(RotateRefused) as info:
        _rotate(src, dst, [0], 90)
    assert info.value.message_key == "tool.err.same_source_output"
    # the engine names the key and never translates; RuntimeError, what
    # check_not_same_path raises, means nothing in its contract
    assert not isinstance(info.value, RuntimeError)
    assert str(info.value) == "tool.err.same_source_output"
    assert t(info.value.message_key) != info.value.message_key
    assert calls == []
    assert _sha(src) == sha
    assert _listing(folder) == listing


def test_a_destination_folder_that_does_not_exist_fails_and_writes_nothing(folder):
    src = _plain(folder / "src.pdf")
    with pytest.raises(OSError):
        _rotate(src, folder / "não existe" / "out.pdf", [0], 90)
    assert _listing(folder) == ["src.pdf"]


# ── C1: a failure leaves the destination and the folder as they were ─────

def _fail_copy(_src, dst, **_k):
    Path(dst).write_bytes(b"half a copy")
    raise OSError(28, "No space left on device")


def _fail(*_a, **_k):
    raise OSError(28, "No space left on device")


def _deny(*_a, **_k):
    raise PermissionError(13, "sharing violation")


@pytest.mark.parametrize("where", ["copy", "save", "whole save", "verify",
                                   "replace"])
def test_a_failure_leaves_an_existing_destination_as_it_was(folder,
                                                            monkeypatch, where):
    src = _encrypted(folder / "src.pdf")
    dst = folder / "destino existente.pdf"
    dst.write_bytes(PREVIOUS)
    sha = _sha(src)
    listing = _listing(folder)
    expected = OSError
    if where == "copy":
        monkeypatch.setattr(shutil, "copyfile", _fail_copy)
    elif where == "save":
        monkeypatch.setattr(pymupdf.Document, "saveIncr", _fail)
    elif where == "whole save":
        monkeypatch.setattr(pymupdf.Document, "can_save_incrementally",
                            lambda self: False)
        monkeypatch.setattr(pymupdf.Document, "save", _fail)
    elif where == "verify":
        _repaired_after_the_save(monkeypatch, lambda: True)
        expected = RotateVerifyError
    else:
        monkeypatch.setattr(os, "replace", _deny)
    with pytest.raises(expected):
        _rotate(src, dst, [0], 90, USER_PW)
    assert dst.read_bytes() == PREVIOUS
    assert _listing(folder) == listing
    assert _sha(src) == sha


def _read_only_while_saving(path_of):
    """A real MuPDF error from inside ``saveIncr``: the copy is read-only
    while MuPDF opens it to append, and writable again before the engine
    cleans up, so only a handle left open can keep it there."""
    real = pymupdf.Document.saveIncr

    def _save_incr(self):
        path = path_of(self)
        os.chmod(path, stat.S_IREAD)
        try:
            return real(self)
        finally:
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    return _save_incr


def _into_a_missing_folder(folder):
    """A real MuPDF error from inside the whole ``save``."""
    real = pymupdf.Document.save

    def _save_whole(self, _filename, **kwargs):
        return real(self, str(folder / "não existe" / "x.pdf"), **kwargs)
    return _save_whole


@pytest.mark.parametrize("where", ["incremental save", "whole save"])
def test_a_mupdf_error_part_way_leaves_the_folder_as_it_was(folder,
                                                           monkeypatch,
                                                           where):
    """On Windows ``Document.save`` keeps a ``PdfDocument`` in its frame
    that holds the copy open after ``doc.close()``, while the error lives."""
    src = _encrypted(folder / "src.pdf")
    dst = folder / "destino existente.pdf"
    dst.write_bytes(PREVIOUS)
    listing = _listing(folder)
    if where == "incremental save":
        monkeypatch.setattr(pymupdf.Document, "saveIncr",
                            _read_only_while_saving(lambda doc: doc.name))
    else:
        _whole(monkeypatch)
        monkeypatch.setattr(pymupdf.Document, "save",
                            _into_a_missing_folder(folder))
    with pytest.raises(pymupdf.mupdf.FzErrorBase):
        _rotate(src, dst, [0], 90, USER_PW)
    assert dst.read_bytes() == PREVIOUS
    assert _listing(folder) == listing


def _interrupt(*_a, **_k):
    raise KeyboardInterrupt


@pytest.mark.parametrize("where", ["before the save", "inside MuPDF's save"])
def test_an_interrupt_leaves_an_existing_destination_as_it_was(folder,
                                                              monkeypatch,
                                                              where):
    """Ctrl+C is no Exception: the cleanup must not wait for one."""
    src = _encrypted(folder / "src.pdf")
    dst = folder / "destino existente.pdf"
    dst.write_bytes(PREVIOUS)
    listing = _listing(folder)
    if where == "before the save":
        monkeypatch.setattr(pymupdf.Document, "saveIncr", _interrupt)
    else:
        monkeypatch.setattr(pymupdf.mupdf, "pdf_save_document", _interrupt)
    with pytest.raises(KeyboardInterrupt):
        _rotate(src, dst, [0], 90, USER_PW)
    assert dst.read_bytes() == PREVIOUS
    assert _listing(folder) == listing


def test_an_error_whose_chain_loops_still_ends_the_cleanup(folder, monkeypatch):
    src = _plain(folder / "src.pdf")

    def _looping(*_a, **_k):
        first, second = LookupError("first"), LookupError("second")
        first.__cause__, second.__cause__ = second, first
        raise first

    monkeypatch.setattr(pymupdf.Document, "saveIncr", _looping)
    with pytest.raises(LookupError):
        _rotate(src, folder / "out.pdf", [0], 90)
    assert _listing(folder) == ["src.pdf"]


def _fails_deep_down(sentinel):
    marker = sentinel  # noqa: F841 - what the caller's traceback holds
    raise LookupError("the caller's own error")


def test_the_error_the_caller_is_handling_is_left_alone(folder, monkeypatch):
    """The engine clears the frames of its own failure only: those of an
    error the caller is handling keep their locals."""
    src = _encrypted(folder / "src.pdf")
    monkeypatch.setattr(pymupdf.Document, "saveIncr", _fail)
    sentinel = object()
    try:
        _fails_deep_down(sentinel)
    except LookupError as handled:
        with pytest.raises(OSError) as info:
            _rotate(src, folder / "out.pdf", [0], 90, USER_PW)
        assert info.value.__context__ is handled
        frames = list(traceback.walk_tb(handled.__traceback__))
        assert frames[-1][0].f_locals.get("marker") is sentinel
    assert _listing(folder) == ["src.pdf"]


def _held_temporaries(monkeypatch):
    """``os.unlink`` refuses the engine's temporary files, as Windows does
    while another program holds one; the paths it refused, in order."""
    held, real = [], os.unlink

    def _unlink(path, *args, **kwargs):
        if os.path.basename(os.fspath(path)).startswith("pdfapps_rot_"):
            held.append(os.fspath(path))
            raise PermissionError(13, "held by another program",
                                  os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", _unlink)
    return held


def _warned_about(caplog, path):
    return [record.levelno for record in caplog.records
            if record.name == "app.pdf_ops.rotate"
            and path in record.getMessage()]


def test_a_temporary_that_cannot_be_removed_keeps_the_error_in_flight(
        folder, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="app.pdf_ops.rotate")
    src = _encrypted(folder / "src.pdf")
    held = _held_temporaries(monkeypatch)
    with pytest.raises(RotatePasswordError):
        _rotate(src, folder / "out.pdf", [0], 90, "errada")
    monkeypatch.undo()
    assert len(held) == 1 and os.path.exists(held[0])
    assert _warned_about(caplog, held[0]) == [logging.WARNING]
    os.remove(held[0])
    assert _listing(folder) == ["src.pdf"]


def test_a_temporary_that_cannot_be_removed_does_not_undo_a_finished_rotation(
        folder, monkeypatch, caplog):
    """A file MuPDF repaired is written whole to a second temporary file,
    which the replace takes; the first is left to remove."""
    caplog.set_level(logging.WARNING, logger="app.pdf_ops.rotate")
    src = _repaired(_plain(folder / "good.pdf"), folder / "src.pdf")
    dst = folder / "out.pdf"
    held = _held_temporaries(monkeypatch)
    outcome = _rotate(src, dst, [0], 90)
    monkeypatch.undo()
    assert not outcome.incremental
    assert _rotations(dst) == [90, 0, 0, 0]
    assert len(held) == 1 and os.path.exists(held[0])
    assert _warned_about(caplog, held[0]) == [logging.WARNING]
    os.remove(held[0])
    assert _listing(folder) == ["good.pdf", "out.pdf", "src.pdf"]


def test_the_result_arrives_by_one_replace_from_a_temp_next_to_it(tmp_path,
                                                                  monkeypatch):
    src_dir, dst_dir = tmp_path / "origem", tmp_path / "destino ção"
    src_dir.mkdir()
    dst_dir.mkdir()
    src = _plain(src_dir / "src.pdf")
    dst = dst_dir / "out.pdf"
    dst.write_bytes(PREVIOUS)
    made, replaced = [], []
    real_mkstemp, real_replace = tempfile.mkstemp, os.replace

    def _spy_mkstemp(*a, **k):
        fd, path = real_mkstemp(*a, **k)
        made.append(path)
        return fd, path

    def _spy_replace(a, b):
        replaced.append((a, b))
        return real_replace(a, b)

    monkeypatch.setattr(tempfile, "mkstemp", _spy_mkstemp)
    monkeypatch.setattr(os, "replace", _spy_replace)
    _rotate(src, dst, [0], 90)
    assert len(made) == 1
    assert (os.path.normcase(os.path.dirname(made[0]))
            == os.path.normcase(str(dst_dir)))
    name = os.path.basename(made[0])
    assert name.startswith("pdfapps_rot_") and name.endswith(".pdf")
    assert replaced == [(made[0], str(dst))]
    assert _rotations(dst)[0] == 90
    assert _listing(dst_dir) == ["out.pdf"]
    assert _listing(src_dir) == ["src.pdf"]


# ── A10: the result is checked, and a wrong one is never put in place ────

def _resave(**encryption):
    real = pymupdf.Document.save

    def _save_otherwise(self, filename, **_kwargs):
        return real(self, filename, **encryption)
    return _save_otherwise


def _before_incremental(change):
    real = pymupdf.Document.saveIncr

    def _save_incr(self):
        change(self)
        return real(self)
    return _save_incr


def _whole(monkeypatch):
    monkeypatch.setattr(pymupdf.Document, "can_save_incrementally",
                        lambda self: False)


def _repaired_after_the_save(monkeypatch, read):
    """``is_repaired`` as ``read`` gives it, once the incremental save is
    done: what the reopened result reports, not the copy being saved
    (PyMuPDF's save reads it too)."""
    saved = []
    real_incr = pymupdf.Document.saveIncr
    real_repaired = pymupdf.Document.is_repaired

    def _save_incr(self):
        real_incr(self)
        saved.append(True)

    def _is_repaired(self):
        return read() if saved else real_repaired.fget(self)

    monkeypatch.setattr(pymupdf.Document, "saveIncr", _save_incr)
    monkeypatch.setattr(pymupdf.Document, "is_repaired", property(_is_repaired))


def _missing():
    raise AttributeError("is_repaired")


@pytest.mark.parametrize("case, reason", [
    ("no encryption", "needs_pass"),
    ("another user password", "password"),
    ("another method", "encryption method"),
    ("other permissions", "permissions"),
    ("repaired", "repaired"),
    ("a page less", "page count"),
    ("another rotation", "rotations"),
    ("the wrong key", "objects"),
    ("an attribute missing", "unreadable: AttributeError"),
])
def test_a_result_that_does_not_verify_is_not_put_in_place(folder, monkeypatch,
                                                           case, reason):
    src = _encrypted(folder / "src.pdf")
    dst = folder / "destino existente.pdf"
    dst.write_bytes(PREVIOUS)
    listing = _listing(folder)
    same = {"user_pw": USER_PW, "owner_pw": OWNER_PW, "permissions": PERMS}
    if case == "no encryption":
        _whole(monkeypatch)
        monkeypatch.setattr(pymupdf, "PDF_ENCRYPT_KEEP", pymupdf.PDF_ENCRYPT_NONE)
    elif case == "another user password":
        _whole(monkeypatch)
        monkeypatch.setattr(pymupdf.Document, "save", _resave(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            **dict(same, user_pw="outra")))
    elif case == "another method":
        _whole(monkeypatch)
        monkeypatch.setattr(pymupdf.Document, "save", _resave(
            encryption=pymupdf.PDF_ENCRYPT_AES_128, **same))
    elif case == "other permissions":
        _whole(monkeypatch)
        monkeypatch.setattr(pymupdf.Document, "save", _resave(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            **dict(same, permissions=int(pymupdf.PDF_PERM_PRINT))))
    elif case == "repaired":
        _repaired_after_the_save(monkeypatch, lambda: True)
    elif case == "a page less":
        monkeypatch.setattr(pymupdf.Document, "saveIncr", _before_incremental(
            lambda doc: doc.delete_page(doc.page_count - 1)))
    elif case == "another rotation":
        monkeypatch.setattr(pymupdf.Document, "saveIncr", _before_incremental(
            lambda doc: doc[0].set_rotation(270)))
    elif case == "the wrong key":
        # PyMuPDF 1.28.2: needs_pass after authenticate replaces the key,
        # and the save writes the catalog's strings with the wrong one
        monkeypatch.setattr(pymupdf.Document, "saveIncr", _before_incremental(
            lambda doc: doc.needs_pass))
    else:
        _repaired_after_the_save(monkeypatch, _missing)
    with pytest.raises(RotateVerifyError) as info:
        _rotate(src, dst, [0], 90, USER_PW)
    assert info.value.reason == reason
    assert info.value.message_key == "tool.rotate.err.unverified"
    assert dst.read_bytes() == PREVIOUS
    assert _listing(folder) == listing


# ── the source ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("locked", [False, True], ids=["plain", "aes256"])
def test_the_source_is_not_changed(folder, locked):
    src = (_encrypted(folder / "src.pdf") if locked
           else _plain(folder / "src.pdf"))
    sha = _sha(src)
    st = os.stat(src)
    outcome = _rotate(src, folder / "out.pdf", [0, 1], 180,
                      USER_PW if locked else "")
    assert _sha(src) == sha
    assert outcome.source_stamp == (st.st_mtime_ns, st.st_size)


def test_a_source_another_handle_holds_open_is_rotated(folder):
    src = _plain(folder / "src.pdf")
    held = pymupdf.open(str(src))
    try:
        _rotate(src, folder / "out.pdf", [1], 90)
        assert _rotations(folder / "out.pdf") == [0, 90, 0, 0]
    finally:
        held.close()


def test_no_handle_is_left_on_the_source_or_the_result(folder):
    """On Windows an open handle makes the removal fail; elsewhere this
    passes either way."""
    for build in (_plain, _encrypted):
        src = build(folder / "src.pdf")
        dst = folder / "out.pdf"
        _rotate(src, dst, [0], 90, USER_PW)
        os.remove(dst)
        os.remove(src)
    whole = _repaired(_encrypted(folder / "good.pdf"), folder / "rep.pdf")
    assert not _rotate(whole, folder / "out.pdf", [0], 90, USER_PW).incremental
    os.remove(folder / "out.pdf")
    os.remove(whole)
    assert _listing(folder) == ["good.pdf"]


def _signed_repaired(path):
    return _repaired(_signed(path.with_name("good.pdf")), path)


CLOSED_ON = {
    "rotated": (_plain, "", None),
    "not a PDF": (_png, "", RotateRefused),
    "a wrong password": (_encrypted, "errada", RotatePasswordError),
    "a signature that needs a whole save": (_signed_repaired, "",
                                            RotateRefused),
}


@pytest.mark.parametrize("case", sorted(CLOSED_ON))
def test_every_document_opened_is_closed_whatever_the_outcome(folder,
                                                              monkeypatch,
                                                              case):
    """Closed by the engine, not left to the garbage collector: a reference
    held elsewhere, here ``opened``, keeps a document alive, and on Windows
    the copy it holds could not be removed."""
    build, password, error = CLOSED_ON[case]
    src = build(folder / "src.pdf")
    listing = _listing(folder)
    opened, real_open = [], pymupdf.open

    def _open(*args, **kwargs):
        opened.append(real_open(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(pymupdf, "open", _open)
    if error is None:
        _rotate(src, folder / "out.pdf", [0], 90, password)
        listing = sorted([*listing, "out.pdf"])
    else:
        with pytest.raises(error):
            _rotate(src, folder / "out.pdf", [0], 90, password)
    assert opened and all(doc.is_closed for doc in opened)
    assert _listing(folder) == listing


# ── the module ───────────────────────────────────────────────────────────

def test_importing_the_engine_loads_no_qt(tmp_path):
    script = tmp_path / "probe.py"
    script.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "import app.pdf_ops.rotate\n"
        "loaded = sorted(m for m in ('PySide6', 'shiboken6', 'qtawesome',\n"
        "                            'pymupdf', 'app.utils', 'app.i18n')\n"
        "                if m in sys.modules)\n"
        "assert loaded == [], loaded\n",
        encoding="utf-8")
    result = subprocess.run([sys.executable, "-I", "-B", str(script)],
                            check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("rel", ["app/pdf_ops/__init__.py",
                                 "app/pdf_ops/rotate.py"])
def test_ast_finds_no_syntax_it_gates_after_python_310(rel):
    """Only what ``ast.parse(feature_version=(3, 10))`` refuses: syntax the
    parser gates by version, such as ``except*`` (3.11), ``type`` and type
    parameter lists (3.12) and ``except A, B`` unparenthesised (3.14).
    It accepts the f-strings of PEP 701 (3.12) and ``a[*b]`` (3.11),
    measured on 3.14.6. Those are refused by ruff with
    ``--target-version py310``, which lints all of ``app/`` in
    ``tests/test_audit_pr_j.py::
    test_no_f401_f541_e741_f821_tc004_lint_residual_on_py310``."""
    ast.parse((ROOT / rel).read_text(encoding="utf-8"), feature_version=(3, 10))


def test_the_engine_errors_are_its_own():
    assert not issubclass(RotateError, RuntimeError)
    for cls in (RotatePasswordError, RotateRefused, RotateVerifyError):
        assert issubclass(cls, RotateError)
        assert not issubclass(cls, (ValueError, OSError, PdfSafetyError,
                                    RuntimeError))
    assert RotateVerifyError().message_key == "tool.rotate.err.unverified"
    # Called by pytest.raises: CodeQL reports a direct call with an
    # argument the class does not take.
    pytest.raises(TypeError, RotatePasswordError, SECRET)
    assert str(RotateVerifyError(reason="permissions")) == (
        "tool.rotate.err.unverified: permissions")


# The panel that shows the two rotate keys adds them to translations.json.
KEYS_ADDED_WITH_THE_PANEL = {"tool.rotate.err.unverified",
                             "tool.rotate.err.signed_repaired"}


def test_the_keys_the_engine_names():
    tree = ast.parse((ROOT / "app" / "pdf_ops" / "rotate.py")
                     .read_text(encoding="utf-8"))
    keys = {node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and re.fullmatch(r"(tool|msg)\.[a-z_.]+", node.value)}
    assert keys == {"tool.err.wrong_password", "msg.select_valid_pdf",
                    "tool.err.same_source_output",
                    "tool.rotate.err.unverified",
                    "tool.rotate.err.signed_repaired"}
    langs = json.loads((ROOT / "app" / "translations.json")
                       .read_text(encoding="utf-8"))
    for key in keys - KEYS_ADDED_WITH_THE_PANEL:
        for lang, texts in langs.items():
            assert texts.get(key, "").strip(), (lang, key)
            assert "{" not in texts[key], (lang, key)


def test_the_package_imports_nothing():
    init = (ROOT / "app" / "pdf_ops" / "__init__.py").read_text(encoding="utf-8")
    assert not [n for n in ast.walk(ast.parse(init))
                if isinstance(n, (ast.Import, ast.ImportFrom))]
