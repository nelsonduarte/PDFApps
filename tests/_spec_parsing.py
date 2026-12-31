"""Read a PyInstaller ``.spec`` with ``ast``, or run it without building anything.

Shared by the tests that check what a spec asks for. Not a test module:
tests/_requirements_parsing.py says why pytest does not collect it and
why the tests can import it by bare name.
"""

from __future__ import annotations

import ast
import runpy
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

# Destination in the bundle, source file and type, as PyInstaller lists them.
TocEntry = tuple[str, str, str]


def spec_call(source: str, name: str) -> ast.Call:
    """The one ``name(...)`` call in the spec, ``Analysis`` for instance."""
    calls = [
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == name
    ]
    assert len(calls) == 1, f"expected one {name}(...) call in the spec, found {len(calls)}"
    return calls[0]


def keyword_literal(call: ast.Call, name: str) -> Any:
    """The value of the call's ``name=`` argument, which must be a literal."""
    values = [keyword.value for keyword in call.keywords if keyword.arg == name]
    assert values, f"the call on line {call.lineno} of the spec has no {name}="
    return ast.literal_eval(values[0])


def assigned_literal(source: str, name: str) -> Any:
    """The value of the spec's ``name = ...`` line, which must be a literal."""
    values = [
        node.value for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name
                for target in node.targets)
    ]
    assert len(values) == 1, f"expected one {name} = ... in the spec, found {len(values)}"
    return ast.literal_eval(values[0])


def packed_by_exe(spec: Path, collected: list[TocEntry]) -> list[TocEntry]:
    """What the spec hands to ``EXE`` if ``Analysis`` finds the data files ``collected``.

    PyInstaller's classes are stand-ins, so nothing is built. The spec does
    run, though: it reads app/constants.py and overwrites version_info.txt
    in the current folder, so call this from a temporary one.
    """
    analysis = SimpleNamespace(scripts=[], pure=[], binaries=[], datas=list(collected))
    exe = Mock()
    runpy.run_path(str(spec), init_globals={
        "Analysis": Mock(return_value=analysis),
        "PYZ": Mock(),
        "EXE": exe,
        "BUNDLE": Mock(),
    })
    exe.assert_called_once()
    return [entry for toc in exe.call_args.args if isinstance(toc, list) for entry in toc]
