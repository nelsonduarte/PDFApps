"""pdfapps.spec must leave out what PyMuPDF brings and the app never uses.

PyMuPDF 2.x installs numpy, onnxruntime and networkx. PyInstaller bundles
whatever an import statement can reach, even inside a ``try``, and that is
how openpyxl and pytesseract import numpy: both work without it, but with
it installed the executable carried it for nothing (27.6 MB unpacked,
PyMuPDF 2.3 on Windows, 2026-12-28). The other two were not in that build.
They are excluded so that an import added to a dependency cannot bring
them in.

An excluded package does not exist in the frozen app, so an import that
works from source fails there. The second check therefore takes the
packages from the spec and rejects any import of them in app/ and
pdfapps.py. It cannot see a dependency that starts to need one. The third
rejects a package that requirements.txt asks for: some, such as lxml, are
there only because the dependencies import them.

PyMuPDF 2.x also carries the models of its page layout analysis, and
PyInstaller's hook bundles every data file of the package (42 MB of the
executable, same build). ``excludes`` does not reach data files, so the
spec filters what Analysis found. That is code and not a value to read,
so the checks run the spec and look at what gets to EXE. Another one
rejects the PyMuPDF calls that would need the models.
"""

from __future__ import annotations

import ast
import shutil
from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest
from _requirements_parsing import parse_requirement_lines
from _spec_parsing import assigned_literal, keyword_literal, packed_by_exe, spec_call
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
APP_SPEC = ROOT / "pdfapps.spec"
LAYOUT_CALLS = frozenset({"find_tables", "get_layout"})


def _excluded_packages(source: str) -> frozenset[str]:
    return frozenset(keyword_literal(spec_call(source, "Analysis"), "excludes"))


def _unused_data_folder() -> str:
    return assigned_literal(APP_SPEC.read_text(encoding="utf-8"), "_unused_data")


def _shipped_files() -> list[Path]:
    files = [*sorted((ROOT / "app").rglob("*.py")), ROOT / "pdfapps.py"]
    assert len(files) > 40, "scan found suspiciously few files: wrong ROOT?"
    return files


def _named_modules(node: ast.AST) -> list[str]:
    """The modules that an import, a call such as import_module("x") or ``a.b`` names.

    ``a.b`` counts because pymupdf imports its layout package when the
    attribute is first read.
    """
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
    if isinstance(node, ast.Call) and node.args:
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return [first.value]
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return [f"{node.value.id}.{node.attr}"]
    return []


def _lines_importing(source: str, packages: frozenset[str]) -> list[int]:
    return [
        node.lineno for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.stmt, ast.expr))
        and any(name == package or name.startswith(f"{package}.")
                for name in _named_modules(node) for package in packages)
    ]


def _lines_naming(source: str, names: frozenset[str]) -> list[int]:
    """Where one of ``names`` is an attribute, an import or a string, as in getattr."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        match node:
            case (ast.Attribute(attr=name) | ast.alias(name=name)
                  | ast.Constant(value=str(name))) if name in names:
                lines.append(node.lineno)
    return lines


@pytest.fixture
def pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[list[str]], list[str]]:
    """Of the data files Analysis finds, by destination, those the spec packs."""
    constants = tmp_path / "app" / "constants.py"
    constants.parent.mkdir()
    shutil.copyfile(ROOT / "app" / "constants.py", constants)
    monkeypatch.chdir(tmp_path)

    def pack(found: list[str]) -> list[str]:
        packed = packed_by_exe(APP_SPEC, [(name, "source", "DATA") for name in found])
        return [name for name, _source, _type in packed]

    return pack


@pytest.mark.parametrize("package", ["numpy", "onnxruntime", "networkx"])
def test_spec_excludes_the_unused_pymupdf_dependency(package: str) -> None:
    assert package in _excluded_packages(APP_SPEC.read_text(encoding="utf-8"))


def test_shipped_code_imports_nothing_the_spec_excludes() -> None:
    excluded = _excluded_packages(APP_SPEC.read_text(encoding="utf-8"))
    hits = [
        f"{path.relative_to(ROOT).as_posix()}:{line}"
        for path in _shipped_files()
        for line in _lines_importing(path.read_text(encoding="utf-8"), excluded)
    ]
    assert not hits, (
        f"{', '.join(hits)}: imports a package that pdfapps.spec excludes "
        f"({', '.join(sorted(excluded))}), so it fails in the executable. "
        "Remove the import, or stop excluding the package.")


def test_spec_excludes_nothing_that_requirements_txt_asks_for() -> None:
    """pillow, python-docx, python-pptx and beautifulsoup4 are imported by
    another name, which this does not see. app/ imports those four itself, so
    the test above rejects excluding them.
    """
    excluded = _excluded_packages(APP_SPEC.read_text(encoding="utf-8"))
    required = parse_requirement_lines(
        (ROOT / "requirements.txt").read_text(encoding="utf-8"))
    both = sorted(name for name in excluded if canonicalize_name(name) in required)
    assert not both, (
        f"pdfapps.spec excludes {', '.join(both)}, which requirements.txt asks "
        "for, so the executable goes without it. Stop excluding it, or drop "
        "the requirement if nothing needs it.")


@pytest.mark.parametrize("separator", ["/", "\\"])
@pytest.mark.parametrize(
    "models", [["resources/onnx/model.onnx", "resources/onnx/model.yaml", "config.yaml"], []],
    ids=["with the models", "nothing to remove"])
def test_spec_leaves_out_the_unused_folder_and_nothing_else(
        pack: Callable[[list[str]], list[str]], separator: str, models: list[str]) -> None:
    folder = _unused_data_folder()
    unused = [f"{folder}/{name}".replace("/", separator) for name in models]
    others = [name.replace("/", separator) for name in (
        "pymupdf/py.typed", f"{folder}.json", f"other/{folder}/model.onnx",
        "qtawesome/fonts/icons.ttf", "icon.ico")]

    assert pack([*unused, *others]) == others


def test_spec_leaves_out_every_model_of_the_installed_pymupdf(
        pack: Callable[[list[str]], list[str]]) -> None:
    """The folder in the spec is the one PyMuPDF uses. PyMuPDF 1.28 has no models."""
    package = Path(pymupdf.__file__).parent
    models = [str("pymupdf" / path.relative_to(package)) for path in package.rglob("*.onnx")]
    assert pack(models) == []


def test_shipped_code_does_not_use_the_models_the_spec_leaves_out() -> None:
    package = frozenset({_unused_data_folder().replace("/", ".")})
    hits = []
    for path in _shipped_files():
        source = path.read_text(encoding="utf-8")
        lines = {*_lines_importing(source, package), *_lines_naming(source, LAYOUT_CALLS)}
        hits += [f"{path.relative_to(ROOT).as_posix()}:{line}" for line in sorted(lines)]
    assert not hits, (
        f"{', '.join(hits)}: uses the page layout analysis of PyMuPDF, whose "
        "models pdfapps.spec leaves out of the executable. Remove the call, "
        "or let the spec bundle them.")


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("import numpy", True),
        ("import os, numpy.linalg as la", True),
        ("from numpy import ndarray", True),
        ("from numpy.lib import stride_tricks", True),
        ("def f():\n    try:\n        import numpy\n    except ImportError:\n        pass", True),
        ("importlib.import_module('numpy')", True),
        ("__import__('numpy.linalg')", True),
        ("from pymupdf import layout", True),
        ("pymupdf.layout.activate()", True),
        ("self.layout()", False),
        ("import pymupdf", False),
        ("from pymupdf import Rect", False),
        ("import numpydoc", False),
        ("from .numpy import x", False),
        ("numpy = 'numpy'", False),
    ],
)
def test_import_scan(source: str, found: bool) -> None:
    assert bool(_lines_importing(source, frozenset({"numpy", "pymupdf.layout"}))) is found


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("page.find_tables()", True),
        ("doc[0].get_layout()", True),
        ("from pymupdf.table import find_tables", True),
        ("getattr(page, 'find_tables')()", True),
        ("page.get_text()", False),
        ("self.layout()", False),
        ("x = 1  # find_tables", False),
    ],
)
def test_layout_call_scan(source: str, found: bool) -> None:
    assert bool(_lines_naming(source, LAYOUT_CALLS)) is found
