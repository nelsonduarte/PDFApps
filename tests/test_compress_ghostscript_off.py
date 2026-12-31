"""With ``USE_GHOSTSCRIPT`` off, Compress neither looks for Ghostscript nor
starts it, and its window does not suggest installing one. With it on, the
window suggests one where there is none.

The window is the real ``TabComprimir``, started by its button, with the real
worker thread and the real ``_compress_pdf``. Only the boxes at the end are
stand-ins. No Ghostscript runs, on any machine: the one that is installed here
is a path with no file behind it.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import pymupdf
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from _fail_closed_modals import install_fail_closed_modals
from PySide6.QtWidgets import QMessageBox

from app import utils
from app._font_subset import child_command
from app.i18n import t
from app.tools.compress import TabComprimir

GS = str(Path(__file__).with_name("no such folder") / "gs")
# On a slow machine. The compression itself takes about a second.
DEADLINE_MS = 60_000

with_and_without_ghostscript = pytest.mark.parametrize(
    "gs", [None, GS], ids=["no_ghostscript", "ghostscript"])


class _Found(tuple):
    """What ``_find_gs`` has already found. ``asked`` stays at 0 until
    somebody calls it.

    It looks at ``_GS_CACHE`` before anything else, so no call is missed. A
    stand-in for the function would miss those of a module that has imported
    it by name.
    """

    asked = 0

    def __getitem__(self, index):
        self.asked += 1
        return super().__getitem__(index)


def _set_up(monkeypatch: pytest.MonkeyPatch, *, on: bool, gs: str | None) -> _Found:
    """The switch, and the Ghostscript that this machine has."""
    found = _Found((True, gs))
    monkeypatch.setattr(utils, "USE_GHOSTSCRIPT", on)
    monkeypatch.setattr(utils, "_GS_CACHE", found)
    return found


def _started_processes(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The command of each process from now on. They do start."""
    commands: list[list[str]] = []
    start = subprocess.Popen

    def record(command, *args, **kwargs):
        commands.append(list(command))
        return start(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", record)
    return commands


def _text(path: Path) -> list[str]:
    with pymupdf.open(path) as doc:
        return [page.get_text() for page in doc]


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A PDF that every level makes smaller: nothing in it is compressed, and
    it has a whole font of which it uses a few letters."""
    path = tmp_path / "relatório ç.pdf"
    with pymupdf.open() as doc:
        for number in range(3):
            page = doc.new_page()
            page.insert_font(fontname="F0", fontbuffer=pymupdf.Font("helv").buffer)
            for line in range(40):
                page.insert_text((72, 72 + 16 * line), f"page {number}, line {line}",
                                 fontname="F0")
        doc.save(path)
    return path


@pytest.fixture
def press(source: Path, monkeypatch: pytest.MonkeyPatch,
          qtbot) -> Iterator[Callable[[], tuple[str, str]]]:
    """Compress *source* with the button of the window. Returns the title and
    the text of the box that it ends with."""
    boxes: list[tuple[str, str]] = []
    unexpected: list = []
    install_fail_closed_modals(monkeypatch, unexpected)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(
        lambda _parent, title, text: boxes.append((title, text))))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(
        lambda *args: unexpected.append(("QMessageBox.warning", args[1:]))))
    page = TabComprimir(lambda *_: None)

    def run() -> tuple[str, str]:
        page.drop_in.set_path(str(source))
        page.action_btn.click()
        qtbot.waitUntil(lambda: bool(boxes or unexpected), timeout=DEADLINE_MS)
        assert unexpected == []
        (box,) = boxes
        return box

    yield run
    # Destroying a thread that is still running would end the process.
    page.wait_for_workers(timeout_ms=DEADLINE_MS)
    page.deleteLater()


def test_this_version_does_not_use_ghostscript() -> None:
    # Turned on again together with the installer: see the constant's comment.
    assert utils.USE_GHOSTSCRIPT is False


# ── off ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("level", utils._COMPRESS_LEVELS)
def test_off_compress_leaves_ghostscript_alone(
        source: Path, tmp_path: Path, monkeypatch, level: str) -> None:
    found = _set_up(monkeypatch, on=False, gs=GS)
    commands = _started_processes(monkeypatch)
    result = tmp_path / "saída.pdf"

    before, after = utils._compress_pdf(str(source), str(result), level=level)

    assert found.asked == 0
    assert commands == [child_command()]  # the one that reduces the fonts
    assert (before, after) == (source.stat().st_size, result.stat().st_size)
    assert after < before
    assert utils._is_valid_pdf(str(result))
    assert _text(result) == _text(source)


def test_off_the_first_stage_is_the_same_and_can_cancel(
        source: Path, tmp_path: Path, monkeypatch) -> None:
    _set_up(monkeypatch, on=False, gs=GS)
    result = tmp_path / "saída.pdf"
    stages: list[str] = []

    def cancel(stage: str, _current: int, _total: int) -> bool:
        stages.append(stage)
        return False

    with pytest.raises(utils.CancelledError):
        utils._compress_pdf(str(source), str(result), progress_fn=cancel)

    assert stages == ["passA"]
    assert not result.exists()


@with_and_without_ghostscript
def test_off_the_window_does_not_suggest_it(press, monkeypatch,
                                            gs: str | None) -> None:
    found = _set_up(monkeypatch, on=False, gs=gs)

    title, text = press()

    assert title == t("msg.done")
    assert t("tool.compress.gs_hint") not in text
    assert found.asked == 0


# ── on ───────────────────────────────────────────────────────────────────


@with_and_without_ghostscript
def test_on_the_window_suggests_it_where_there_is_none(press, monkeypatch,
                                                       gs: str | None) -> None:
    _set_up(monkeypatch, on=True, gs=gs)

    title, text = press()

    assert title == t("msg.done")
    assert (t("tool.compress.gs_hint") in text) is (gs is None)
