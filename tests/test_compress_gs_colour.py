"""The Ghostscript pass of ``_compress_pdf`` asks for RGB on every level.

The ``-dPDFSETTINGS`` presets do not all convert colours in the same way,
and no level turns a PDF gray, so the conversion is always on the command
line. Ghostscript documents the switch under "Color Conversion and
Management" in
https://ghostscript.readthedocs.io/en/latest/VectorDevices.html.

No Ghostscript is needed: the stand-in of ``test_compress_gs_pipes.py``
takes its place. The file it writes is the one delivered, so the command
line recorded here is the one that made the result.
"""

from __future__ import annotations

import subprocess

import pymupdf
import pytest
from _ghostscript_pass import turn_on_ghostscript
from test_compress_gs_pipes import (
    _MARKER_SIZE,
    _route_fake_gs,
    _write_fake_gs,
    _write_source,
)

from app import utils

_RGB = "-sColorConversionStrategy=RGB"


def _ghostscript_command(monkeypatch, tmp_path, level: str) -> list[str]:
    """The command line of pass A, the pass whose file is delivered."""
    fake = _write_fake_gs(tmp_path)
    src = _write_source(tmp_path)
    dst = tmp_path / "out é.pdf"
    turn_on_ghostscript(monkeypatch)
    monkeypatch.setattr(utils, "_find_gs", lambda: fake)
    _route_fake_gs(monkeypatch, fake)
    start = subprocess.Popen
    commands: list[list[str]] = []

    def record(cmd, *args, **kwargs):
        # Pass B starts a child process of its own.
        if cmd[0] == fake:
            commands.append(list(cmd))
        return start(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", record)
    utils._compress_pdf(str(src), str(dst), level=level)
    with pymupdf.open(str(dst)) as doc:
        size = doc[0].rect
        assert (round(size.width), round(size.height)) == _MARKER_SIZE
    (command,) = commands
    return command


@pytest.mark.parametrize("level", ["extreme", "recommended", "low"])
def test_ghostscript_is_asked_for_rgb(monkeypatch, tmp_path, level):
    command = _ghostscript_command(monkeypatch, tmp_path, level)

    assert [a for a in command if "ColorConversionStrategy" in a] == [_RGB]
    # gs applies a switch only to the input files that follow it.
    assert command.index(_RGB) < len(command) - 1
    # A gray conversion has gray in its value. In the name, as in
    # -dGrayImageResolution, it only sets the size of images already gray.
    values = [a.partition("=")[2] for a in command[1:-1]
              if not a.startswith("-sOutputFile=")]
    assert [v for v in values if "gray" in v.lower()] == []
    # The colour profiles of the source stay in use.
    assert [a for a in command if a.startswith("-dOverrideICC")] == []
