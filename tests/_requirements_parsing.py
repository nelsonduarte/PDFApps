"""requirements.txt parsing shared by the dependency tests.

Not a test module: pytest does not collect it because its name matches
neither ``test_*.py`` nor ``*_test.py``, the default ``python_files``
patterns. The tests import it by bare name, which works because
``tests/`` has no ``__init__.py``, so pytest's default import mode
puts ``tests/`` on ``sys.path``.
"""

from __future__ import annotations

import re

from packaging.requirements import Requirement
from packaging.specifiers import Specifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

# pip strips "#" to end of line when it starts the line or follows
# whitespace; "pypdf>=6.19.0  # note" is a valid requirements line.
INLINE_COMMENT = re.compile(r"(^|\s)#.*$")


def target_environment(python: str, sys_platform: str) -> dict[str, str]:
    """A complete PEP 508 marker environment for one build target.

    Complete on purpose: ``Marker.evaluate`` fills any missing key from
    the interpreter running pytest, so a partial dict would make the
    result depend on the machine the suite happens to run on.

    ``python`` is "X.Y", taken as X.Y.0, or "X.Y.Z", for markers on
    ``python_full_version`` whose boundary is not a .0 release.
    """
    parts = python.split(".")
    assert len(parts) in (2, 3) and all(p.isdigit() for p in parts), python
    python_version = ".".join(parts[:2])
    full_version = python if len(parts) == 3 else f"{python}.0"
    system, os_name, machine = {
        "win32": ("Windows", "nt", "AMD64"),
        "darwin": ("Darwin", "posix", "arm64"),
        "linux": ("Linux", "posix", "x86_64"),
    }[sys_platform]
    return {
        "implementation_name": "cpython",
        "implementation_version": full_version,
        "os_name": os_name,
        "platform_machine": machine,
        "platform_python_implementation": "CPython",
        "platform_release": "",
        "platform_system": system,
        "platform_version": "",
        "python_full_version": full_version,
        "python_version": python_version,
        "sys_platform": sys_platform,
    }


# Every environment that installs requirements.txt, keyed by a label
# used in test ids. The Python versions come from the workflows and
# manifests named below; when one of them moves, this table moves with it.
TARGET_ENVIRONMENTS = {
    # build.yml matrix; tests.yml also runs 3.14 on Windows and Linux,
    # security-deps.yml on Linux.
    "windows-py3.14": target_environment("3.14", "win32"),
    "macos-py3.14": target_environment("3.14", "darwin"),
    "linux-py3.14": target_environment("3.14", "linux"),
    # tests.yml's pytest-py312 job (3.12.3, Ubuntu 24.04's python3.12).
    "linux-py3.12": target_environment("3.12.3", "linux"),
    # The snap (base: core22, python3.10 in snap/snapcraft.yaml; core22
    # ships 3.10.12).
    "linux-py3.10": target_environment("3.10.12", "linux"),
}


# Every Python a source install could plausibly use, on every desktop
# platform, plus the build targets. A marker split is judged on all of
# them, not only on the targets, so a gap or overlap cannot hide in a
# version no build happens to use today.
# The micro releases: either side of soupsieve's 3.11.5 boundary, and
# what core22 (3.10.12) and Ubuntu 24.04 (3.12.3) ship.
SWEEP_ENVIRONMENTS = [
    target_environment(python, platform)
    for python in [f"3.{minor}" for minor in range(8, 21)]
    + ["3.10.12", "3.11.4", "3.11.5", "3.12.3"]
    for platform in ("win32", "darwin", "linux")
] + list(TARGET_ENVIRONMENTS.values())


def parse_line(line: str) -> Requirement | None:
    s = INLINE_COMMENT.sub("", line).strip()
    return Requirement(s) if s else None


def parse_requirement_lines(text: str) -> dict[str, list[Requirement]]:
    """Map PEP 503 name -> every line for it, in file order.

    A name may appear on more than one line only when every one of those
    lines carries an environment marker (a marker split, such as Pillow's
    Python 3.10 line). A repeated line without a marker fails.
    """
    out: dict[str, list[Requirement]] = {}
    for line in text.splitlines():
        req = parse_line(line)
        if req is None:
            continue
        out.setdefault(canonicalize_name(req.name), []).append(req)
    for reqs in out.values():
        if len(reqs) > 1:
            assert all(r.marker is not None for r in reqs), (
                f"{reqs[0].name} listed twice"
            )
    return out


def applicable(reqs: list[Requirement], environment: dict[str, str]) -> list[Requirement]:
    """The lines of ``reqs`` that pip installs in ``environment``."""
    return [r for r in reqs if r.marker is None or r.marker.evaluate(environment)]


def line_per_environment(
    text: str, name: str
) -> tuple[list[tuple[dict[str, str], Requirement]], list[str]]:
    """The one line for ``name`` in each of SWEEP_ENVIRONMENTS, and problems.

    An environment where no line applies, or more than one does, gives a
    problem instead of a line. A missing name gives one in every
    environment.
    """
    reqs = parse_requirement_lines(text).get(name, [])
    lines, problems = [], []
    for env in SWEEP_ENVIRONMENTS:
        kept = applicable(reqs, env)
        if len(kept) == 1:
            lines.append((env, kept[0]))
        else:
            problems.append(
                f"{name}: {len(kept)} lines apply on Python "
                f"{env['python_full_version']} on {env['sys_platform']}"
            )
    return lines, list(dict.fromkeys(problems))


def parse_requirements_text(
    text: str, environment: dict[str, str] | None = None
) -> dict[str, Requirement]:
    """Map PEP 503 name -> Requirement, failing on a repeated name.

    Without ``environment``, a marker-split name has no single
    requirement and is left out: a caller that needs it must pass an
    environment. With ``environment``, lines whose marker is false there
    are dropped and a kept line keeps its marker, so callers that reject
    markers still see it. More than one line applying in ``environment``
    fails, as pip would then be handed both.
    """
    out: dict[str, Requirement] = {}
    for name, reqs in parse_requirement_lines(text).items():
        if environment is None:
            if len(reqs) == 1:
                out[name] = reqs[0]
            continue
        kept = applicable(reqs, environment)
        assert len(kept) <= 1, (
            f"{reqs[0].name}: {len(kept)} lines apply in the same environment: "
            + "; ".join(str(r) for r in kept)
        )
        if kept:
            out[name] = kept[0]
    return out


def lowest_admitted(clause: Specifier) -> Version | None:
    """Lowest version ``clause`` can admit, or None if it has no floor.

    ``==X.*`` admits X's dev and pre-releases, which sort below X, so its
    floor is ``X.dev0``. Every other bounding operator admits nothing
    below its own version (``>X`` admits nothing at or below X).
    """
    if clause.operator in ("<", "<=", "!="):
        return None
    ver = clause.version
    if ver.endswith(".*"):
        ver = ver[:-2] + ".dev0"
    try:
        return Version(ver)
    except InvalidVersion:
        return None  # "===" with a non-PEP 440 string


def floor_of(spec: SpecifierSet) -> Version | None:
    """The highest clause floor in ``spec``, or None if no clause has one.

    Clauses are ANDed, so the highest floor is the one that binds.
    """
    floors = [f for f in map(lowest_admitted, spec) if f is not None]
    return max(floors) if floors else None
