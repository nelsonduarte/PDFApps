"""Source guards for the redaction work (AST, not text).

* ``apply_redactions`` and ``add_redact_annot`` are called only in
  ``app/redaction.py``: every redaction of the app (Redact mode, text edit,
  page numbers) goes through ``app.redaction.redact_areas``.
* nothing in ``app/`` saves with ``clean`` set (``clean=True``, ``clean=1``,
  ``clean=<a name>``, ``{"clean": ...}``, or ``clean`` given by position)
  or calls ``clean_contents``: both rewrite content streams, the other
  trigger of PyMuPDF 1.28.2's #5152. The rewrite of the quote operators
  (``app.quote_rewrite``) is the only content rewrite, and it is checked.
* the new modules parse as Python 3.10 (the Snap's interpreter), import
  neither Qt nor ``app.utils``, and only ``app.redaction`` imports
  ``pymupdf``, inside functions.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NEW_MODULES = ["app/_content_tokens.py", "app/form_xobjects.py",
               "app/page_geometry.py", "app/page_write.py",
               "app/quote_rewrite.py", "app/redaction.py",
               "app/tools/_page_numbers_core.py"]
# The position of ``clean`` among the positional arguments of PyMuPDF's
# Document.save / ez_save (after the file name) and write / tobytes.
_CLEAN_POSITION = {"save": 2, "ez_save": 2, "write": 1, "tobytes": 1}


def _app_trees():
    for path in sorted((ROOT / "app").rglob("*.py")):
        yield (path.relative_to(ROOT).as_posix(),
               ast.parse(path.read_text(encoding="utf-8")))


def _calls_to(tree, name):
    return sum(1 for node in ast.walk(tree)
               if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute)
               and node.func.attr == name)


def _may_be_true(node):
    """Anything but a literal false value: ``clean=1`` and ``clean=flag``
    count, ``clean=False``, ``clean=0`` and ``clean=None`` do not."""
    return not (isinstance(node, ast.Constant) and not node.value)


def _clean_hits(tree):
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = (func.attr if isinstance(func, ast.Attribute)
                    else getattr(func, "id", None))
            if any(k.arg == "clean" and _may_be_true(k.value)
                   for k in node.keywords):
                hits.append((node.lineno, "clean="))
            at = _CLEAN_POSITION.get(name)
            if (isinstance(func, ast.Attribute) and at is not None
                    and len(node.args) > at
                    and not any(isinstance(a, ast.Starred)
                                for a in node.args[:at + 1])
                    and _may_be_true(node.args[at])):
                hits.append((node.lineno, "clean by position"))
            if name == "clean_contents":
                hits.append((node.lineno, "clean_contents"))
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and key.value == "clean"
                        and _may_be_true(value)):
                    hits.append((node.lineno, '{"clean": ...}'))
    return hits


def test_redaction_calls_only_where_expected():
    # (add_redact_annot, apply_redactions) per file
    expected = {
        "app/redaction.py": (1, 1),
    }
    found = {}
    for rel, tree in _app_trees():
        counts = (_calls_to(tree, "add_redact_annot"),
                  _calls_to(tree, "apply_redactions"))
        if counts != (0, 0):
            found[rel] = counts
    assert found == expected


def test_no_clean_save_and_no_clean_contents():
    hits = [(rel, *hit) for rel, tree in _app_trees()
            for hit in _clean_hits(tree)]
    assert hits == []


def test_the_guards_see_what_they_look_for():
    # the AST patterns above, proven on a sample, so a typo cannot make
    # them vacuous
    tree = ast.parse('doc.save(p, clean=True)\nopts = {"clean": True}\n'
                     "page.clean_contents()\npage.apply_redactions()\n"
                     "page.add_redact_annot(r)\n")
    assert _calls_to(tree, "apply_redactions") == 1
    assert _calls_to(tree, "add_redact_annot") == 1
    assert [kind for _line, kind in _clean_hits(tree)] == [
        "clean=", '{"clean": ...}', "clean_contents"]
    for source in ("doc.save(p, clean=1)", "doc.save(p, clean=flag)",
                   'opts = {"clean": 1}', "kw = dict(clean=True)",
                   "doc.save(p, 4, 1)", "doc.ez_save(p, 3, True)",
                   "doc.tobytes(4, True)", "doc.write(0, flag)"):
        assert len(_clean_hits(ast.parse(source))) == 1, source
    for source in ("doc.save(p, clean=False)", "doc.save(p, clean=0)",
                   'kw = dict(garbage=4, clean=False)', 'o = {"clean": None}',
                   'img.save(p, "PNG")', "doc.save(p, 4, 0)",
                   'pix.tobytes("png")', "doc.save(*args)",
                   "f.write(data)"):
        assert _clean_hits(ast.parse(source)) == [], source


@pytest.mark.parametrize("rel", NEW_MODULES)
def test_new_module_parses_as_python_310(rel):
    ast.parse((ROOT / rel).read_text(encoding="utf-8"), feature_version=(3, 10))


def _imports(tree, *, top_level_only):
    nodes = tree.body if top_level_only else list(ast.walk(tree))
    names = []
    for node in nodes:
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
    return names


@pytest.mark.parametrize("rel", NEW_MODULES)
def test_new_module_is_pure(rel):
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    every = _imports(tree, top_level_only=False)
    top = _imports(tree, top_level_only=True)
    assert not [n for n in every if n.split(".")[0] in ("PySide6", "shiboken6",
                                                         "qtawesome")]
    assert "app.utils" not in every
    assert "pymupdf" not in top
    if rel != "app/redaction.py":
        assert "pymupdf" not in every
    allowed_app = {"app/_content_tokens.py": set(),
                   "app/form_xobjects.py": set(),
                   "app/page_geometry.py": set(),
                   "app/page_write.py": {"app.page_geometry"},
                   "app/quote_rewrite.py": {"app._content_tokens",
                                            "app.form_xobjects"},
                   "app/redaction.py": {"app._content_tokens",
                                        "app.form_xobjects",
                                        "app.page_geometry",
                                        "app.page_write",
                                        "app.quote_rewrite"},
                   # no app.i18n either: it reads QSettings
                   "app/tools/_page_numbers_core.py": {"app.page_geometry",
                                                       "app.page_write",
                                                       "app.redaction"}}[rel]
    assert {n for n in every if n.split(".")[0] == "app"} == allowed_app
