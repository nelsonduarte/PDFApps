"""requirements.txt must hold a PyMuPDF floor on every Python version.

PyMuPDF 2.x requires Python >=3.11, and one build still installs
requirements.txt on Python 3.10, the snap (core22). So there are two
lines, split by environment marker, and exactly one of them must apply on
every Python version. The floor of each:

* Python 3.11 and later: 2.3. The comment above the two lines in
  requirements.txt says why.
* Python 3.10: 1.28.2. 1.28.2 fixes one crash of 1.28.0 in
  ``Document.subset_fonts()`` (pymupdf/PyMuPDF#5049), and there is no
  1.28.1 on PyPI. Compress makes that call in a child process
  (``app/_font_subset.py``), but a text edit that re-embeds the original
  font makes it in the app's own (``app/editor/apply_edits.py``), where no
  ``try/except`` catches a crash.

The frozen builds resolve ``>=`` at build time, so the floor is what
protects everything that installs from requirements.txt as it stands:
source installs, dev venvs, and any build run while a resolver picks an
older release. The ceilings are guarded by tests/test_pymupdf_ceiling.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _requirements_parsing import floor_of, line_per_environment
from packaging.specifiers import SpecifierSet
from packaging.version import Version

REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements.txt"

# (Python versions, floor there, releases below it the line must reject).
# Checked with prereleases=True, so a pre-release counts as admitted.
FLOORS = (
    (SpecifierSet(">=3.11"), Version("2.3"),
     ("1.28.2", "2.0", "2.1", "2.2", "2.2.1", "2.3.dev0", "2.3rc1")),
    (SpecifierSet("<3.11"), Version("1.28.2"),
     ("1.27.2.3", "1.28.0", "1.28.0.post1", "1.28.1", "1.28.2rc1")),
)


def _floor_problems(text: str) -> list[str]:
    lines, problems = line_per_environment(text, "pymupdf")
    for env, req in lines:
        python = env["python_full_version"]
        minimum, below = next(
            (floor, below) for pythons, floor, below in FLOORS if pythons.contains(python)
        )
        floor = floor_of(req.specifier)
        if floor is None or floor < minimum:
            problems.append(f"'{req}' has floor {floor}, below {minimum}, on Python {python}")
        admitted = [v for v in below if req.specifier.contains(v, prereleases=True)]
        if admitted:
            problems.append(f"'{req}' admits {admitted} on Python {python}")
    return list(dict.fromkeys(problems))


def _split(new: str = ">=2.3", old: str = ">=1.28.2", new_from: str = "3.11",
           old_below: str = "3.11") -> str:
    return (f'pymupdf{new}; python_version >= "{new_from}"\n'
            f'pymupdf{old}; python_version < "{old_below}"\n')


_BY_PLATFORM = ('pymupdf>=2.3; sys_platform != "linux"\n'
                'pymupdf>=1.28.2; sys_platform == "linux"\n')


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_split(), None),
        (_split(">=2.3,<3", ">=1.28.2,<2"), None),
        (_split(">=2.3,<3  ", ">=1.28.2,<2").replace("\n", "  # note\n"), None),
        (_split("~=2.3", "~=1.28.2"), None),
        (_split("==2.3", "==1.28.2"), None),
        (_split(">=2.4", ">=1.28.3"), None),
        # The floor of the 3.11 line.
        (_split(">=2.2"), "has floor 2.2, below 2.3, on Python 3.11.0"),
        (_split(">=1.28.2"), "has floor 1.28.2, below 2.3, on Python 3.14.0"),
        (_split(">2.2"), "has floor 2.2, below 2.3"),  # admits 2.2.1
        (_split(">=2.3rc1"), "has floor 2.3rc1, below 2.3"),
        (_split("==2.*"), "admits ['2.0', '2.1', '2.2', '2.2.1', '2.3.dev0', '2.3rc1']"),
        (_split("<3"), "has floor None, below 2.3"),
        (_split("!=2.2"), "has floor None, below 2.3"),
        (_split(""), "has floor None, below 2.3"),
        # The floor of the 3.10 line.
        (_split(old=">=1.28.0"), "has floor 1.28.0, below 1.28.2, on Python 3.10.12"),
        (_split(old=">1.28.0"), "has floor 1.28.0, below 1.28.2"),
        (_split(old="==1.28.*"), "admits ['1.28.0', '1.28.0.post1', '1.28.1', '1.28.2rc1']"),
        (_split(old="<2"), "has floor None, below 1.28.2"),
        # One line only: it cannot hold both, with a marker or without.
        ("pymupdf>=1.28.2,<3\n", "has floor 1.28.2, below 2.3, on Python 3.11.0"),
        ('pymupdf>=2.3; python_version >= "3.11"\n', "0 lines apply on Python 3.10.12"),
        # Gap and overlap.
        (_split(new_from="3.12"), "0 lines apply on Python 3.11.0"),
        (_split(old_below="3.12"), "2 lines apply on Python 3.11.0"),
        # The split is by Python version, not by platform.
        (_BY_PLATFORM, "has floor 1.28.2, below 2.3, on Python 3.14.0"),
        ("", "0 lines apply on Python 3.14.0"),
    ],
)
def test_floor_check_wants_one_line_with_its_floor_on_every_python(text, expected):
    problems = _floor_problems(text)
    if expected is None:
        assert problems == []
    else:
        assert any(expected in p for p in problems), problems


def test_requirements_hold_the_pymupdf_floor_on_every_python():
    problems = _floor_problems(REQUIREMENTS.read_text(encoding="utf-8"))
    assert not problems, "requirements.txt, PyMuPDF floors:\n" + "\n".join(problems)
