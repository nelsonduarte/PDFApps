"""With ``OFFER_GHOSTSCRIPT`` off, the installer does not offer, mention,
look for, download nor install Ghostscript. With it on, it offers one where
there is none, and installs it if the option stays ticked.

``_build`` and ``_install`` are the real ones, one after the other on the
same page. There is no window: the page is ``InstallerApp`` over a stand-in
for ``tk.Tk``, and its widgets are stand-ins too. The functions that look
for, download, install or register something are replaced as well.
"""

from __future__ import annotations

import glob
import inspect
import shutil
import sys
import types

import pytest
from _cwd_exec_helpers import launches_forbidden, touch
from test_no_cwd_executables_installers import _load_script

from app import utils

# sys.platform -> the ending of the names of its install functions.
SYSTEMS = {"win32": "windows", "darwin": "macos", "linux": "linux"}
# What is called for Tesseract where it is missing.
TESSERACT_CALLS = {
    "win32": ["install_tesseract_windows", "install_lang_packs_windows"],
    "darwin": ["install_tesseract_macos"],
    "linux": ["install_tesseract_linux"],
}
BUNDLED = ("PDFApps.exe", "PDFApps", "PDFAppsUninstall.exe", "icon.ico",
           "icon.png")

on_every_system = pytest.mark.parametrize("system", SYSTEMS)
with_and_without_tesseract = pytest.mark.parametrize(
    "tesseract", [True, False], ids=["tesseract", "no_tesseract"])


@pytest.fixture(autouse=True)
def no_real_launches(monkeypatch):
    # _install catches every Exception: the check after each test is what
    # shows a launch there.
    yield from launches_forbidden(monkeypatch)


@pytest.fixture(scope="module")
def installer():
    yield from _load_script("installer")


class Var:
    """A tkinter variable."""

    def __init__(self, value=None):
        self._value = value

    def get(self):
        return self._value

    def set(self, value):
        self._value = value


class Widget:
    """Any tkinter widget: its options, and whether it was laid out."""

    def __init__(self, parent=None, **options):
        self.options = options
        self.shown = False

    def __setitem__(self, option, value):
        self.options[option] = value

    def pack(self, **options):
        self.shown = True

    def place(self, **options):
        self.shown = True

    def pack_propagate(self, flag):
        pass

    @property
    def text(self):
        variable = self.options.get("textvariable")
        return variable.get() if variable else self.options.get("text", "")


class Window:
    """What ``InstallerApp`` uses of ``tk.Tk``. Keeps the status line and
    the percentage of each refresh, and the functions to run later."""

    def __init__(self):
        self.steps = []
        self.scheduled = []

    def update_idletasks(self):
        self.steps.append((self._status_var.get(), self._pb.options["value"]))

    def after(self, delay, function, *args):
        self.scheduled.append(function)

    def destroy(self):
        pass


def _windowless_page(installer):
    """An ``InstallerApp``, with ``Window`` in the place of ``tk.Tk``."""
    methods = {name: value
               for name, value in vars(installer.InstallerApp).items()
               if inspect.isfunction(value) and name != "__init__"}
    return type("Page", (Window,), methods)()


@pytest.fixture
def install(installer, monkeypatch, tmp_path):
    """Build the page and install, on a computer with or without Tesseract
    and Ghostscript. The page returned also has ``texts``, what it showed
    before the installation, and ``calls``, what was looked for, downloaded
    or installed."""
    for name in BUNDLED:
        touch(tmp_path / "bundle" / name)
    monkeypatch.setattr(installer, "resource",
                        lambda name: str(tmp_path / "bundle" / name))
    monkeypatch.setattr(installer, "_LANG", "en")
    for name in ("register_uninstall", "register_file_association"):
        monkeypatch.setattr(installer, name, lambda *args: None)

    def run(system, *, offer, ghostscript, tesseract=True, ticked=True):
        there = {"tesseract": tesseract, "ghostscript": ghostscript}
        calls, widgets = [], []

        def widget(*args, **options):
            widgets.append(Widget(*args, **options))
            return widgets[-1]

        def recorded(label, answer=None, installs=None):
            def call(*args, **kwargs):
                calls.append(label)
                if installs:
                    there[installs] = True
                return answer
            return call

        monkeypatch.setattr(sys, "platform", system)
        monkeypatch.setattr(installer, "OFFER_GHOSTSCRIPT", offer)
        monkeypatch.setattr(installer, "tk", types.SimpleNamespace(
            Frame=widget, Label=widget, Button=widget, Entry=widget,
            Checkbutton=widget, StringVar=Var, BooleanVar=Var))
        monkeypatch.setattr(installer, "ttk",
                            types.SimpleNamespace(Progressbar=widget))

        monkeypatch.setattr(installer, "tesseract_installed",
                            lambda: there["tesseract"])

        def ghostscript_installed():
            calls.append("ghostscript_installed")
            return there["ghostscript"]

        monkeypatch.setattr(installer, "ghostscript_installed",
                            ghostscript_installed)
        for program in there:
            for ending in SYSTEMS.values():
                name = f"install_{program}_{ending}"
                monkeypatch.setattr(installer, name,
                                    recorded(name, installs=program))
        for name in ("install_lang_packs_windows", "download_file"):
            monkeypatch.setattr(installer, name, recorded(name))
        # For a look-up that does not go through the functions above.
        monkeypatch.setattr(shutil, "which", recorded("which"))
        monkeypatch.setattr(glob, "glob", recorded("glob", answer=[]))

        page = _windowless_page(installer)
        page._build()
        page.texts = [w.text for w in widgets if w.shown]
        page.calls = calls
        page._dir_var.set(str(tmp_path / "target"))
        page._desktop_var.set(False)
        page._startmenu_var.set(False)
        page._gs_var.set(ticked)
        page._install()
        # After an exception, _install schedules an error message instead.
        assert page.scheduled == [page._done], page.steps
        return page

    return run


def _installs(page):
    return [call for call in page.calls if call.startswith("install_")]


def test_this_version_does_not_offer_ghostscript(installer):
    # Turned on again together with the app: see the constant's comment.
    assert installer.OFFER_GHOSTSCRIPT is False


def test_ghostscript_is_offered_if_and_only_if_the_app_uses_it(installer):
    # Two switches, as the installer cannot import the app. With only one
    # on, people download a program that the app does not use, or are not
    # offered one that it does.
    assert installer.OFFER_GHOSTSCRIPT == utils.USE_GHOSTSCRIPT, (
        "turn OFFER_GHOSTSCRIPT (installer.py) and USE_GHOSTSCRIPT "
        "(app/utils.py) on or off together")


# ── off ──────────────────────────────────────────────────────────────────

@on_every_system
@with_and_without_tesseract
@pytest.mark.parametrize("ghostscript", [False, True],
                         ids=["no_ghostscript", "ghostscript"])
def test_off_ghostscript_is_left_alone(install, system, tesseract,
                                       ghostscript):
    page = install(system, offer=False, tesseract=tesseract,
                   ghostscript=ghostscript)
    assert page._gs_chk.shown is False
    messages = page.texts + [message for message, _ in page.steps]
    assert [m for m in messages if "ghostscript" in m.lower()] == []
    # Nothing else: Ghostscript is not even looked for.
    assert page.calls == ([] if tesseract else TESSERACT_CALLS[system])


@on_every_system
@with_and_without_tesseract
def test_off_the_rest_is_the_same(install, system, tesseract):
    """As with the offer on and nothing to install, but for the note."""
    on = install(system, offer=True, tesseract=tesseract, ghostscript=True)
    off = install(system, offer=False, tesseract=tesseract, ghostscript=True)
    assert off.steps == on.steps
    assert off.steps[-1] == ("Installation complete!", 100)
    assert off._ocr_chk.shown is on._ocr_chk.shown is not tesseract
    note = "Tesseract already installed." if tesseract else ""
    assert off._note_var.get() == note
    # The note is the last text of the page.
    assert off.texts == [*on.texts[:-1], note]


# ── on ───────────────────────────────────────────────────────────────────

@on_every_system
@with_and_without_tesseract
def test_on_it_is_offered_and_installed_where_missing(install, system,
                                                      tesseract):
    page = install(system, offer=True, tesseract=tesseract, ghostscript=False)
    assert page._gs_chk.shown is True
    assert "Ghostscript" in page._gs_chk.text
    assert "Ghostscript" not in page._note_var.get()
    assert _installs(page) == [
        *([] if tesseract else TESSERACT_CALLS[system]),
        f"install_ghostscript_{SYSTEMS[system]}"]


@on_every_system
def test_on_an_option_not_ticked_installs_nothing(install, system):
    page = install(system, offer=True, ghostscript=False, ticked=False)
    assert page._gs_chk.shown is True
    assert _installs(page) == []


@on_every_system
def test_on_an_installed_one_is_only_mentioned(install, system):
    page = install(system, offer=True, ghostscript=True)
    assert page._gs_chk.shown is False
    assert page._note_var.get() == (
        "Tesseract already installed.  Ghostscript already installed.")
    assert _installs(page) == []
