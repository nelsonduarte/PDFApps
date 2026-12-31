"""requirements.txt must keep PyMuPDF below the next major on every Python.

A new major has changed what this app relies on before: 2.0 (2026-10-19,
Requires-Python >=3.11) brought new dependencies and moved text the
Redact tool must leave in place (pymupdf/PyMuPDF#5201, see
app/quote_rewrite.py). So the next one is taken on purpose, once the
suite passes with it, and not on the day it is published. Each of the
two lines (tests/test_pymupdf_floor.py says why there are two) has its
own ceiling:

* Python 3.11 and later: below 3.
* Python 3.10: below 2, which needs Python 3.11.

This stops a ceiling being widened or dropped by accident (a Dependabot
PR, a hand edit). It also fails if a line shuts out the series the suite
runs with.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _requirements_parsing import line_per_environment
from packaging.specifiers import SpecifierSet

REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements.txt"

# (Python versions, ceiling there, releases from it on the line must
#  reject, releases of the series in use, one of which it must admit).
# The first are checked with prereleases=True, so 3.0rc1 counts.
CEILINGS = (
    (SpecifierSet(">=3.11"), "3",
     ("3.0.dev0", "3.0rc1", "3.0", "3.0.1", "3.1", "4.0"),
     ("2.3", *(f"2.3.{i}" for i in range(1, 20)), *(f"2.{i}" for i in range(4, 100)))),
    (SpecifierSet("<3.11"), "2",
     ("2.0.dev0", "2.0rc1", "2.0", "2.0.1", "2.3", "3.0"),
     tuple(f"1.28.{i}" for i in range(2, 100))),
)


def _ceiling_problems(text: str) -> list[str]:
    lines, problems = line_per_environment(text, "pymupdf")
    for env, req in lines:
        python = env["python_full_version"]
        ceiling, beyond, series = next(
            (ceiling, beyond, series) for pythons, ceiling, beyond, series in CEILINGS
            if pythons.contains(python)
        )
        admitted = [v for v in beyond if req.specifier.contains(v, prereleases=True)]
        if admitted:
            problems.append(f"'{req}' admits {admitted}, not below {ceiling}, on Python {python}")
        if not any(req.specifier.contains(v) for v in series):
            problems.append(f"'{req}' admits none of {series[0]} and later on Python {python}")
    return list(dict.fromkeys(problems))


def _split(new: str = ">=2.3,<3", old: str = ">=1.28.2,<2") -> str:
    return (f'pymupdf{new}; python_version >= "3.11"\n'
            f'pymupdf{old}; python_version < "3.11"\n')


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_split(), None),
        (_split(">=2.3,<3.0.dev0", ">=1.28.2,<2.0.dev0"), None),
        (_split("~=2.3", "~=1.28.2"), None),
        (_split(">=2.4,<3"), None),
        # The 3.11 line.
        (_split(">=2.3"), "admits ['3.0.dev0', '3.0rc1', '3.0', '3.0.1', '3.1', '4.0']"),
        (_split(">=2.3,<4"), "not below 3, on Python 3.11.0"),
        (_split(">=2.3,!=3.0"), "not below 3, on Python 3.14.0"),
        (_split(">=2.3,<=3.0"), "not below 3"),
        (_split(">=2.3,<3.0.1"), "not below 3"),
        (_split(">=1.28.2,<2"), "admits none of 2.3 and later on Python 3.11.0"),
        # The 3.10 line.
        (_split(old=">=1.28.2"), "not below 2, on Python 3.10.12"),
        (_split(old=">=1.28.2,<3"), "not below 2, on Python 3.10.0"),
        (_split(old=">=2.3,<3"), "admits none of 1.28.2 and later on Python 3.10.12"),
        (_split(old="<1.28"), "admits none of 1.28.2 and later on Python 3.10.12"),
        # One line only.
        ("pymupdf>=1.28.2,<2\n", "admits none of 2.3 and later on Python 3.12.3"),
        ("pymupdf>=1.28.2,<3\n", "not below 2, on Python 3.10.12"),
        ('pymupdf>=2.3,<3; python_version >= "3.11"\n', "0 lines apply on Python 3.10.12"),
        ("", "0 lines apply on Python 3.14.0"),
    ],
)
def test_ceiling_check_wants_one_line_with_its_ceiling_on_every_python(text, expected):
    problems = _ceiling_problems(text)
    if expected is None:
        assert problems == []
    else:
        assert any(expected in p for p in problems), problems


def test_requirements_keep_pymupdf_below_the_next_major():
    problems = _ceiling_problems(REQUIREMENTS.read_text(encoding="utf-8"))
    assert not problems, "requirements.txt, PyMuPDF ceilings:\n" + "\n".join(problems)
