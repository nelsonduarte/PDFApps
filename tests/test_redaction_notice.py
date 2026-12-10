"""The one-time notice about redactions made before 1.15.3.

``app/redaction_notice.py`` decides from the config as found at startup
whether this user had an earlier version, ``app/redaction_notice_dialog.py``
shows the notice and ``pdfapps.main()`` wires the two in. Every config here
lives in ``tmp_path``; no test may start a program: the net of
``tests/_cwd_exec_helpers.py`` is laid for each one, and the user's own
running PDFApps is never reached (``send_to_existing`` and the
single-instance server are replaced wherever ``main()`` runs).
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from _cwd_exec_helpers import launches_forbidden
from _fail_closed_modals import install_fail_closed_modals

from app import constants, i18n
from app import redaction_notice as rn

ROOT = Path(__file__).resolve().parent.parent
LANGS = ("en", "pt", "es", "fr", "de", "zh", "it", "nl")
KEYS = ("notice.redaction.title", "notice.redaction.body",
        "notice.redaction.learn_more", "notice.redaction.learn_more_tip",
        "notice.redaction.close")
ACTIVE = rn.FIXED_IN

# The keys a 1.15.2 config can hold, with values of the shapes it writes.
CONFIG_1152 = {
    "language": "en",
    "recent_files": [],
    "tool_usage": {"nav.edit": 3, "nav.compress": 2},
    "dark_mode": True,
    "splitter_sizes": [900, 320],
    "sidebar_mode": "full",
    "temp_path": "",
}


@pytest.fixture(autouse=True)
def no_real_launches(monkeypatch):
    yield from launches_forbidden(monkeypatch)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """The config path, in a folder with spaces and non-ASCII letters."""
    home = tmp_path / "casa do utilizador ção"
    home.mkdir()
    path = home / ".pdfapps_config.json"
    monkeypatch.setattr(i18n, "_CONFIG_PATH", str(path))
    return path


@pytest.fixture
def active(monkeypatch):
    """This build carries the fix, whatever APP_VERSION the tree has."""
    monkeypatch.setattr(constants, "APP_VERSION", ACTIVE)


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _translations() -> dict:
    return json.loads((ROOT / "app" / "translations.json")
                      .read_text(encoding="utf-8"))


# ── 1. The decision, as a pure function ───────────────────────────────


@pytest.mark.parametrize("existed, config, version, expected", [
    # A build without the fix decides nothing.
    (True, CONFIG_1152, "1.15.2", (False, None)),
    (False, None, "1.15.2", (False, None)),
    (True, CONFIG_1152, "1.9.9", (False, None)),
    (True, CONFIG_1152, "", (False, None)),
    (True, CONFIG_1152, "dev", (False, None)),
    # Fresh install and update.
    (False, None, ACTIVE, (False, rn.NOT_NEEDED)),
    (True, CONFIG_1152, ACTIVE, (True, rn.PENDING)),
    (True, {}, ACTIVE, (True, rn.PENDING)),
    # Already decided.
    (True, {rn.CONFIG_KEY: rn.PENDING}, ACTIVE, (True, None)),
    (True, {rn.CONFIG_KEY: rn.SEEN}, ACTIVE, (False, None)),
    (True, {rn.CONFIG_KEY: rn.NOT_NEEDED}, ACTIVE, (False, None)),
    # Unreadable, corrupt or not an object: the file was there.
    (True, None, ACTIVE, (True, rn.PENDING)),
    # A value this module never writes.
    (True, {rn.CONFIG_KEY: "yes"}, ACTIVE, (True, rn.PENDING)),
    (True, {rn.CONFIG_KEY: None}, ACTIVE, (True, rn.PENDING)),
    (True, {rn.CONFIG_KEY: [rn.SEEN]}, ACTIVE, (True, rn.PENDING)),
    (True, {rn.CONFIG_KEY: {"state": rn.SEEN}}, ACTIVE, (True, rn.PENDING)),
    # Later versions, compared as numbers: as text "1.15.10" < "1.15.3".
    (True, CONFIG_1152, "1.15.10", (True, rn.PENDING)),
    (True, CONFIG_1152, "1.16.0", (True, rn.PENDING)),
    (True, CONFIG_1152, "2.0.0", (True, rn.PENDING)),
    (False, None, "1.15.10", (False, rn.NOT_NEEDED)),
    (True, CONFIG_1152, "1.15.3-rc1", (True, rn.PENDING)),
])
def test_decide(existed, config, version, expected):
    assert rn.decide(existed, config, version) == expected


def test_is_active_reads_app_version_at_call_time(monkeypatch):
    monkeypatch.setattr(constants, "APP_VERSION", "1.15.2")
    assert rn.is_active() is False
    monkeypatch.setattr(constants, "APP_VERSION", ACTIVE)
    assert rn.is_active() is True


def test_the_shipped_app_version_is_one_the_gate_can_read():
    # An APP_VERSION the parser cannot read would keep the notice off
    # in silence: it would never count as carrying the fix.
    assert rn._version(constants.APP_VERSION) is not None


def test_the_fixed_release_is_a_version():
    assert rn._version(rn.FIXED_IN) == (1, 15, 3)


# ── 2. At startup, against a real config file ─────────────────────────


def test_fresh_install_never_shows_it_even_after_tools_and_restarts(cfg,
                                                                    active):
    assert not cfg.exists()
    assert rn.decide_at_startup() is False
    assert _read(cfg) == {rn.CONFIG_KEY: rn.NOT_NEEDED}
    # What the window writes in that first run: a recent file, the theme
    # when the user switches it, the layout when the window closes.
    i18n.add_recent_file(str(cfg.parent / "a.pdf"))
    i18n._update_config(lambda c: c.__setitem__("dark_mode", False))
    i18n._update_config(lambda c: c.update(splitter_sizes=[1, 2],
                                           sidebar_mode="full"))
    for _ in range(3):
        assert rn.decide_at_startup() is False
    saved = _read(cfg)
    assert saved[rn.CONFIG_KEY] == rn.NOT_NEEDED
    assert (saved["dark_mode"], saved["splitter_sizes"],
            saved["sidebar_mode"]) == (False, [1, 2], "full")


def test_update_from_1152_shows_it_until_closed_and_keeps_the_settings(
        cfg, active):
    _write(cfg, CONFIG_1152)
    assert rn.decide_at_startup() is True
    assert _read(cfg) == {**CONFIG_1152, rn.CONFIG_KEY: rn.PENDING}
    # Shown but not closed (the app was killed): it comes back.
    assert rn.decide_at_startup() is True
    assert rn.mark_seen() is True
    assert _read(cfg) == {**CONFIG_1152, rn.CONFIG_KEY: rn.SEEN}
    for _ in range(3):
        assert rn.decide_at_startup() is False
    assert _read(cfg) == {**CONFIG_1152, rn.CONFIG_KEY: rn.SEEN}


def test_a_second_instance_while_it_is_open_shows_it_too(cfg, active):
    """Two windows started without files: each takes the shared state.
    Shown in both until one closes it; after that, in neither."""
    _write(cfg, CONFIG_1152)
    assert rn.decide_at_startup() is True   # first instance
    assert rn.decide_at_startup() is True   # second, notice still open
    assert rn.mark_seen() is True           # closed in one of them
    assert rn.decide_at_startup() is False  # a third start
    assert rn.mark_seen() is True           # the other one closes it too
    assert _read(cfg)[rn.CONFIG_KEY] == rn.SEEN


def test_a_build_without_the_fix_writes_nothing(cfg, monkeypatch):
    monkeypatch.setattr(constants, "APP_VERSION", "1.15.2")
    assert rn.decide_at_startup() is False
    assert not cfg.exists()
    _write(cfg, CONFIG_1152)
    before = cfg.read_bytes()
    assert rn.decide_at_startup() is False
    assert cfg.read_bytes() == before


@pytest.mark.parametrize("raw", [
    b"{not json",
    b"",
    b"\xff\xfe\x00garbage",
    b"[1, 2, 3]",
    b'"text"',
    b"[" * 100000 + b"]" * 100000,
])
def test_a_corrupt_config_counts_as_an_update_and_is_kept_aside(cfg, active,
                                                                raw):
    cfg.write_bytes(raw)
    assert rn.decide_at_startup() is True
    assert _read(cfg) == {rn.CONFIG_KEY: rn.PENDING}
    backups = list(cfg.parent.glob(cfg.name + ".corrupt-*.bak"))
    if raw:
        # i18n._update_config's own backup, untouched by the notice.
        assert [b.read_bytes() for b in backups] == [raw]
    else:
        assert backups == []


def test_a_config_that_is_a_folder_neither_breaks_startup_nor_is_kept(
        cfg, active, caplog):
    cfg.mkdir()
    with caplog.at_level(logging.WARNING, logger=rn.__name__):
        assert rn.decide_at_startup() is True
    assert cfg.is_dir()
    assert "could not store 'pending'" in caplog.text
    # Nothing could be stored, so it shows again; no temp file is left.
    assert rn.decide_at_startup() is True
    assert rn.mark_seen() is False
    assert sorted(p.name for p in cfg.parent.iterdir()) == [cfg.name]


@pytest.mark.parametrize("existing", [None, CONFIG_1152])
def test_a_failed_write_is_logged_and_the_decision_still_returned(
        cfg, active, monkeypatch, caplog, existing):
    if existing is not None:
        _write(cfg, existing)
    before = cfg.read_bytes() if cfg.exists() else None

    def refuse(_cfg):
        raise PermissionError(13, "Access is denied", str(cfg))

    monkeypatch.setattr(i18n, "_atomic_write_config", refuse)
    with caplog.at_level(logging.WARNING, logger=rn.__name__):
        assert rn.decide_at_startup() is (existing is not None)
        assert rn.mark_seen() is False
    assert caplog.text.count("could not store") == 2
    assert (cfg.read_bytes() if cfg.exists() else None) == before


def test_an_unexpected_error_hides_the_notice_and_is_logged(cfg, active,
                                                            monkeypatch,
                                                            caplog):
    _write(cfg, CONFIG_1152)

    def broken(*_a, **_k):
        raise RuntimeError("a bug in decide")

    monkeypatch.setattr(rn, "decide", broken)
    with caplog.at_level(logging.WARNING, logger=rn.__name__):
        assert rn.decide_at_startup() is False
    assert "startup check failed" in caplog.text
    assert _read(cfg) == CONFIG_1152


@pytest.mark.parametrize("on_disk, stored, expected", [
    # Settled by another instance after this one read the config.
    (rn.SEEN, rn.PENDING, rn.SEEN),
    (rn.NOT_NEEDED, rn.PENDING, rn.NOT_NEEDED),
    (rn.SEEN, rn.NOT_NEEDED, rn.SEEN),
    # Closing always wins.
    (rn.PENDING, rn.SEEN, rn.SEEN),
    (rn.NOT_NEEDED, rn.SEEN, rn.SEEN),
    # Anything else is replaced.
    ("yes", rn.PENDING, rn.PENDING),
    (None, rn.NOT_NEEDED, rn.NOT_NEEDED),
])
def test_store_does_not_undo_what_another_instance_settled(cfg, on_disk,
                                                           stored, expected):
    _write(cfg, {"language": "en", rn.CONFIG_KEY: on_disk})
    assert rn._store(stored) is True
    assert _read(cfg) == {"language": "en", rn.CONFIG_KEY: expected}


def test_the_config_path_is_read_at_call_time(tmp_path, monkeypatch, active):
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    _write(second, CONFIG_1152)
    monkeypatch.setattr(i18n, "_CONFIG_PATH", str(first))
    assert rn.decide_at_startup() is False
    monkeypatch.setattr(i18n, "_CONFIG_PATH", str(second))
    assert rn.decide_at_startup() is True
    assert _read(first) == {rn.CONFIG_KEY: rn.NOT_NEEDED}
    assert _read(second)[rn.CONFIG_KEY] == rn.PENDING


def test_an_update_on_linux_with_the_xdg_config_is_seen(tmp_path, monkeypatch,
                                                        active):
    monkeypatch.setattr(i18n, "_LEGACY_CONFIG", str(tmp_path / "no-legacy"))
    monkeypatch.setattr(i18n, "_LEGACY_SIGNATURE", str(tmp_path / "no-sig"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    path, _sig = i18n._resolve_config_paths()
    assert path == str(tmp_path / "xdg" / "pdfapps" / "config.json")
    os.makedirs(os.path.dirname(path))
    _write(Path(path), CONFIG_1152)
    monkeypatch.setattr(i18n, "_CONFIG_PATH", path)
    assert rn.decide_at_startup() is True


# ── 3. Texts ─────────────────────────────────────────────────────────


def test_every_language_has_every_key_with_its_placeholders():
    data = _translations()
    assert set(data) == set(LANGS)
    for lang in LANGS:
        for key in KEYS:
            value = data[lang].get(key)
            assert isinstance(value, str) and value.strip(), (lang, key)
            assert "—" not in value, (lang, key)
        for key in ("notice.redaction.title", "notice.redaction.body"):
            text = data[lang][key]
            assert re.findall(r"{[^}]*}", text) == ["{version}"] * text.count(
                "{"), (lang, key)
            assert "{version}" in text, (lang, key)
            assert ACTIVE in text.format(version=ACTIVE)


def test_english_hedges_once_and_tells_what_to_do():
    en = _translations()["en"]
    text = en["notice.redaction.title"] + " " + en["notice.redaction.body"]
    assert len(re.findall(r"\bmay\b", text, re.IGNORECASE)) == 1
    assert en["notice.redaction.title"].startswith("Check ")
    body = en["notice.redaction.body"]
    assert body.startswith("Before version {version}, text removed")
    for action in ("Redo those redactions", "from the original documents",
                   "Do not trust files you already shared"):
        assert action in body


def test_portuguese_speaks_to_the_user_as_tu():
    pt = _translations()["pt"]
    title, body = pt["notice.redaction.title"], pt["notice.redaction.body"]
    assert title.startswith("Verifica ")
    for informal in ("Refaz ", "Não confies ", "partilhaste", "redigiste"):
        assert informal in title + body, informal
    for formal in ("você", "Refaça", "Verifique", "Não confie ", "usou"):
        assert formal not in title + body, formal
    assert len(re.findall(r"\bpode\b", title + body)) == 1


# ── 4. The Learn more address ─────────────────────────────────────────


def test_learn_more_opens_the_fixed_release_in_the_site_changelog():
    url = urlsplit(rn.LEARN_MORE_URL)
    assert (url.scheme, url.netloc, url.path) == (
        "https", "pdf-apps.com", "/changelog")
    assert url.fragment == f"v{rn.FIXED_IN}"
    assert not url.query


def _anchor_state(html: str, version: str) -> bool | None:
    """None while the changelog has no entry for *version*; else whether
    the anchor the notice links to exists."""
    if f'<span class="version-tag">v{version}</span>' not in html:
        return None
    return f'id="v{version}"' in html


@pytest.mark.parametrize("html, expected", [
    ('<div class="release"><span class="version-tag">v1.15.2</span></div>',
     None),
    ('<div class="release"><span class="version-tag">v1.15.3</span></div>',
     False),
    (('<div class="release" id="v1.15.3">'
      '<span class="version-tag">v1.15.3</span></div>'), True),
])
def test_anchor_check(html, expected):
    assert _anchor_state(html, "1.15.3") is expected


def test_the_changelog_entry_of_the_fixed_release_has_the_anchor():
    """A cross-file contract: whoever writes the 1.15.3 entry of
    docs/changelog.html gives it id="v1.15.3", or the notice's Learn more
    lands at the top of the page instead of on that entry."""
    html = (ROOT / "docs" / "changelog.html").read_text(encoding="utf-8")
    state = _anchor_state(html, rn.FIXED_IN)
    if state is None:
        pytest.skip(f"docs/changelog.html has no v{rn.FIXED_IN} entry yet")
    assert state, f'the v{rn.FIXED_IN} entry needs id="v{rn.FIXED_IN}"'


# ── 5. The dialog ─────────────────────────────────────────────────────


@pytest.fixture
def dialog(qtbot, cfg):
    from app.redaction_notice_dialog import RedactionNoticeDialog

    _write(cfg, {**CONFIG_1152, rn.CONFIG_KEY: rn.PENDING})

    def make(parent=None):
        dlg = RedactionNoticeDialog(parent)
        if parent is None:
            qtbot.addWidget(dlg)
        return dlg

    return make


@pytest.fixture
def opened(monkeypatch):
    """The browser, replaced by a list of the addresses it was given."""
    from app import _browser

    urls: list[str] = []

    def record(url):
        urls.append(url)
        return True

    monkeypatch.setattr(_browser, "open", record)
    return urls


@pytest.mark.parametrize("lang", LANGS)
def test_the_dialog_in_every_language(qtbot, dialog, monkeypatch, lang):
    monkeypatch.setattr(i18n, "_LANG", lang)
    tr = _translations()[lang]
    dlg = dialog()
    assert dlg.isModal()
    # Enter closes it wherever the focus is; it never opens the browser.
    assert dlg.close_btn.isDefault()
    assert not dlg.learn_more_btn.isDefault()
    dlg.show()
    qtbot.waitExposed(dlg)
    # The whole text fits: the offscreen screen is 800 px wide, so Qt
    # narrows the window below the width its height was computed for.
    for label in (dlg.title_label, dlg.body_label):
        assert label.height() >= label.heightForWidth(label.width()), lang
    title = tr["notice.redaction.title"].format(version=rn.FIXED_IN)
    body = tr["notice.redaction.body"].format(version=rn.FIXED_IN)
    assert dlg.title_label.text() == title
    assert dlg.body_label.text() == body
    assert "{" not in title + body
    assert dlg.accessibleName() == title
    assert dlg.accessibleDescription() == body
    assert dlg.windowTitle() == "PDFApps"
    for btn, key in ((dlg.learn_more_btn, "notice.redaction.learn_more"),
                     (dlg.close_btn, "notice.redaction.close")):
        assert btn.text() == tr[key]
        assert btn.accessibleName() == tr[key]
    tip = tr["notice.redaction.learn_more_tip"]
    assert dlg.learn_more_btn.toolTip() == tip
    assert dlg.learn_more_btn.accessibleDescription() == tip
    assert not dlg.learn_more_btn.icon().isNull()


def _closed_by(qtbot, dlg, how):
    from PySide6.QtCore import Qt

    dlg.show()
    qtbot.waitExposed(dlg)
    if how == "escape":
        qtbot.keyClick(dlg, Qt.Key.Key_Escape)
    elif how == "enter":
        qtbot.keyClick(dlg, Qt.Key.Key_Return)
    elif how == "close":
        qtbot.mouseClick(dlg.close_btn, Qt.MouseButton.LeftButton)
    elif how == "learn_more":
        qtbot.mouseClick(dlg.learn_more_btn, Qt.MouseButton.LeftButton)
    elif how == "title_bar":
        dlg.close()
    qtbot.waitUntil(lambda: not dlg.isVisible())


@pytest.mark.parametrize("how, result, urls", [
    ("escape", 0, []),
    ("enter", 1, []),
    ("close", 1, []),
    ("title_bar", 0, []),
    ("learn_more", 1, [rn.LEARN_MORE_URL]),
])
def test_every_way_of_closing_marks_it_seen(qtbot, dialog, cfg, opened, how,
                                            result, urls, no_real_launches):
    dlg = dialog()
    assert _read(cfg)[rn.CONFIG_KEY] == rn.PENDING
    _closed_by(qtbot, dlg, how)
    assert dlg.result() == result
    assert opened == urls
    assert _read(cfg) == {**CONFIG_1152, rn.CONFIG_KEY: rn.SEEN}
    assert no_real_launches == []


def test_showing_it_is_not_seeing_it(qtbot, dialog, cfg, opened):
    dlg = dialog()
    dlg.open()
    qtbot.waitExposed(dlg)
    qtbot.wait(50)
    assert dlg.isVisible()
    assert _read(cfg)[rn.CONFIG_KEY] == rn.PENDING
    assert opened == []


@pytest.mark.parametrize("failure", ["false", "raises"])
def test_learn_more_closes_it_even_when_no_browser_opens(qtbot, dialog, cfg,
                                                         monkeypatch, caplog,
                                                         failure):
    from app import _browser

    def no_browser(url):
        if failure == "raises":
            raise OSError("no handler for the URL")
        return False

    monkeypatch.setattr(_browser, "open", no_browser)
    dlg = dialog()
    with caplog.at_level(logging.WARNING):
        _closed_by(qtbot, dlg, "learn_more")
    assert rn.LEARN_MORE_URL in caplog.text
    assert _read(cfg)[rn.CONFIG_KEY] == rn.SEEN


def test_learn_more_reaches_the_real_opener_only_through_the_net(
        qtbot, dialog, cfg, no_real_launches):
    """No spy on app._browser: the click goes down to the launcher the
    platform uses, which the net has replaced; the dialog still closes."""
    dlg = dialog()
    _closed_by(qtbot, dlg, "learn_more")
    launcher = "os.startfile" if sys.platform == "win32" else "webbrowser.open"
    assert [(name, args[0]) for name, args in no_real_launches] == [
        (launcher, rn.LEARN_MORE_URL)]
    no_real_launches.clear()
    assert _read(cfg)[rn.CONFIG_KEY] == rn.SEEN


@pytest.fixture
def theme(qapp):
    """Apply a theme the way MainWindow._apply_theme does; undone after."""
    from PySide6.QtGui import QPalette

    from app.styles import STYLE, STYLE_LIGHT
    from app.utils import _make_palette

    palette, sheet = QPalette(qapp.palette()), qapp.styleSheet()

    def apply(dark: bool) -> None:
        qapp.setPalette(_make_palette(dark))
        qapp.setStyleSheet(STYLE if dark else STYLE_LIGHT)

    yield apply
    qapp.setStyleSheet(sheet)
    qapp.setPalette(palette)


def _icon_color(btn) -> str:
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QImage

    img = btn.icon().pixmap(QSize(32, 32)).toImage().convertToFormat(
        QImage.Format.Format_ARGB32)
    colors = {img.pixelColor(x, y).name()
              for y in range(img.height()) for x in range(img.width())
              if img.pixelColor(x, y).alpha() == 255}
    assert len(colors) == 1, colors
    return colors.pop()


def _text_color(label) -> str:
    from PySide6.QtGui import QPalette
    return label.palette().color(QPalette.ColorRole.WindowText).name()


def test_the_dialog_follows_the_theme_and_a_change_while_open(qtbot, dialog,
                                                              theme):
    from app.constants import _LP, TEXT_PRI

    theme(False)
    dlg = dialog()
    dlg.show()
    qtbot.waitExposed(dlg)
    assert _icon_color(dlg.learn_more_btn) == _LP.lower()
    assert _text_color(dlg.title_label) == _LP.lower()
    assert _text_color(dlg.body_label) == _LP.lower()
    theme(True)
    qtbot.waitUntil(lambda: _icon_color(dlg.learn_more_btn) == TEXT_PRI.lower())
    assert _text_color(dlg.title_label) == TEXT_PRI.lower()
    assert _text_color(dlg.body_label) == TEXT_PRI.lower()
    # Nothing coloured by hand: only size and weight on the title.
    for label in (dlg.title_label, dlg.body_label):
        assert "color" not in label.styleSheet()
    assert dlg.styleSheet() == ""
    for btn in (dlg.learn_more_btn, dlg.close_btn):
        assert btn.styleSheet() == ""


def test_open_when_idle_opens_it_over_the_window_once_the_loop_runs(
        qtbot, cfg, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMainWindow

    from app import redaction_notice_dialog as rnd

    # A blocking exec() would hang here; with these it returns at once
    # and lands in the record.
    modals: list = []
    install_fail_closed_modals(monkeypatch, modals)
    _write(cfg, {rn.CONFIG_KEY: rn.PENDING})
    win = QMainWindow()
    qtbot.addWidget(win)
    win.show()
    rnd.open_when_idle(win)
    assert win.findChildren(rnd.RedactionNoticeDialog) == []
    qtbot.waitUntil(lambda: bool(win.findChildren(rnd.RedactionNoticeDialog)))
    assert modals == []
    (dlg,) = win.findChildren(rnd.RedactionNoticeDialog)
    qtbot.waitUntil(dlg.isVisible)
    assert dlg.parentWidget() is win
    assert dlg.windowModality() == Qt.WindowModality.WindowModal
    assert dlg.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    qtbot.keyClick(dlg, Qt.Key.Key_Escape)
    qtbot.waitUntil(lambda: win.findChildren(rnd.RedactionNoticeDialog) == [])
    assert _read(cfg)[rn.CONFIG_KEY] == rn.SEEN


def test_open_when_idle_does_nothing_for_a_window_already_gone(qtbot,
                                                              monkeypatch):
    from PySide6.QtWidgets import QMainWindow
    from shiboken6 import delete

    from app import redaction_notice_dialog as rnd

    made = []
    monkeypatch.setattr(rnd, "open_notice", made.append)
    win = QMainWindow()
    rnd.open_when_idle(win)
    delete(win)
    qtbot.wait(50)
    assert made == []
    # The same call with the window alive does reach open_notice.
    win = QMainWindow()
    qtbot.addWidget(win)
    rnd.open_when_idle(win)
    qtbot.waitUntil(lambda: made == [win])


# ── 6. pdfapps.main() ─────────────────────────────────────────────────


@pytest.fixture(scope="module")
def pdfapps_module():
    spec = importlib.util.spec_from_file_location(
        "_pdfapps_under_test", ROOT / "pdfapps.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pdf(tmp_path):
    import pymupdf

    path = tmp_path / "relatório com espaços.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "hello")
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture
def run_main(pdfapps_module, qtbot, qapp, cfg, monkeypatch):
    """``run(argv, during_loop)``: main() with ``argv``; ``during_loop``
    gets the window in place of ``app.exec()``. Returns the exit code."""
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QPalette
    from shiboken6 import isValid

    from app import single_instance, update_apply
    from app.update_controller import UpdateController

    class _NoServer(QObject):
        new_paths = Signal(list)

    monkeypatch.setattr(UpdateController, "check_async", lambda self: None)
    # A real one would listen on the user's own pipe, and a real
    # send_to_existing would hand the test's files to the user's PDFApps.
    monkeypatch.setattr("app.window.SingleInstanceServer", _NoServer)
    monkeypatch.setattr(single_instance, "send_to_existing",
                        lambda paths: False)
    monkeypatch.setattr(update_apply, "discard_backup_after_update",
                        lambda: None)
    monkeypatch.setattr(pdfapps_module, "setup_logging", lambda: None)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    modals: list = []
    install_fail_closed_modals(monkeypatch, modals)
    palette, sheet = QPalette(qapp.palette()), qapp.styleSheet()
    windows: list = []
    real_window = pdfapps_module.MainWindow

    def make_window():
        windows.append(real_window())
        return windows[-1]

    monkeypatch.setattr(pdfapps_module, "MainWindow", make_window)

    def run(argv, during_loop=None):
        class _App:
            def __init__(self, _argv):
                pass

            def __getattr__(self, name):
                # setApplicationName, setStyle, setPalette, setStyleSheet:
                # the suite's one QApplication stays as it is.
                return lambda *a, **k: None

            def exec(self):
                if during_loop is not None:
                    during_loop(windows[-1])
                return 0

        monkeypatch.setattr(pdfapps_module, "QApplication", _App)
        monkeypatch.setattr(sys, "argv", ["pdfapps", *argv])
        with pytest.raises(SystemExit) as stop:
            pdfapps_module.main()
        return stop.value.code

    run.windows = windows
    yield run
    for win in windows:
        if isValid(win):
            win.close()
            win.deleteLater()
    qtbot.wait(50)
    qapp.setStyleSheet(sheet)
    qapp.setPalette(palette)
    assert modals == []


def _notices(win):
    from app.redaction_notice_dialog import RedactionNoticeDialog
    return [d for d in win.findChildren(RedactionNoticeDialog)
            if d.isVisible()]


def test_main_fresh_install_with_a_file_never_shows_it(run_main, cfg, pdf,
                                                      active, qtbot):
    from app.editor.tab import TabEditar
    from app.window import NAV_ITEMS

    editor = next(i for i, item in enumerate(NAV_ITEMS)
                  if item[2] is TabEditar)

    def first_run(win):
        assert win._viewer.current_path() == str(pdf)
        qtbot.wait(200)
        assert _notices(win) == []
        win._activate_tool(editor)
        assert win._current_tool == editor
        assert _notices(win) == []
        win.close()

    assert run_main([str(pdf)], first_run) == 0
    saved = _read(cfg)
    assert saved[rn.CONFIG_KEY] == rn.NOT_NEEDED
    # The window stopped counting tool use with the Frequent section.
    assert "tool_usage" not in saved
    assert os.path.normpath(str(pdf)) in saved["recent_files"]

    def second_run(win):
        qtbot.wait(200)
        assert _notices(win) == []
        win.close()

    assert run_main([], second_run) == 0
    assert _read(cfg)[rn.CONFIG_KEY] == rn.NOT_NEEDED


@pytest.mark.parametrize("step", ["_load_dark_pref", "MainWindow"])
def test_main_decides_before_the_startup_can_write_the_config(
        run_main, pdfapps_module, cfg, active, qtbot, monkeypatch, step):
    """In a fresh install, neither the theme preference nor the window
    writes the config at startup today. One that did (a first-run default,
    a saved layout) must not make it look like an update, so the decision
    comes before both."""
    real = getattr(pdfapps_module, step)

    def writes_the_config_first(*args, **kwargs):
        i18n._update_config(
            lambda c: c.__setitem__("written_at_startup_by", step))
        return real(*args, **kwargs)

    monkeypatch.setattr(pdfapps_module, step, writes_the_config_first)

    def first_run(win):
        qtbot.wait(200)
        assert _notices(win) == []
        win.close()

    assert not cfg.exists()
    assert run_main([], first_run) == 0
    saved = _read(cfg)
    assert saved[rn.CONFIG_KEY] == rn.NOT_NEEDED
    assert saved["written_at_startup_by"] == step


def test_main_update_shows_it_after_the_window_and_the_file(run_main, cfg,
                                                           pdf, active,
                                                           qtbot, opened):
    from PySide6.QtCore import Qt

    _write(cfg, CONFIG_1152)
    seen_at_start = []

    def first_run(win):
        # Decided before the window: the file is open, the window shown,
        # and the notice not yet there until the loop runs.
        seen_at_start.append(_read(cfg)[rn.CONFIG_KEY])
        assert win._viewer.current_path() == str(pdf)
        assert win.isVisible()
        assert _notices(win) == []
        qtbot.waitUntil(lambda: len(_notices(win)) == 1)
        (dlg,) = _notices(win)
        assert dlg.parentWidget() is win
        assert dlg.isModal()
        qtbot.keyClick(dlg, Qt.Key.Key_Escape)
        qtbot.waitUntil(lambda: _notices(win) == [])
        win.close()

    assert run_main([str(pdf)], first_run) == 0
    assert seen_at_start == [rn.PENDING]
    saved = _read(cfg)
    assert saved[rn.CONFIG_KEY] == rn.SEEN
    assert saved["language"] == "en" and saved["tool_usage"] == {
        "nav.edit": 3, "nav.compress": 2}

    def second_run(win):
        qtbot.wait(200)
        assert _notices(win) == []
        win.close()

    assert run_main([], second_run) == 0
    assert opened == []


def test_main_update_without_files_shows_it(run_main, cfg, active, qtbot):
    """Started from the Start menu or a launcher, with no file to open."""
    from PySide6.QtCore import Qt

    _write(cfg, CONFIG_1152)

    def first_run(win):
        assert win._viewer.current_path() == ""
        qtbot.waitUntil(lambda: len(_notices(win)) == 1)
        (dlg,) = _notices(win)
        assert dlg.parentWidget() is win
        qtbot.keyClick(dlg, Qt.Key.Key_Escape)
        qtbot.waitUntil(lambda: _notices(win) == [])
        win.close()

    assert run_main([], first_run) == 0
    assert _read(cfg)[rn.CONFIG_KEY] == rn.SEEN


def test_main_second_instance_forwards_and_decides_nothing(run_main, cfg, pdf,
                                                          active, monkeypatch):
    from app import single_instance

    _write(cfg, CONFIG_1152)
    before = cfg.read_bytes()
    sent, decided = [], []
    monkeypatch.setattr(single_instance, "send_to_existing",
                        lambda paths: sent.append(paths) or True)
    monkeypatch.setattr(rn, "decide_at_startup",
                        lambda: decided.append(True) or True)
    assert run_main([str(pdf)]) == 0
    assert sent == [[os.path.abspath(str(pdf))]]
    assert decided == []
    assert run_main.windows == []
    assert cfg.read_bytes() == before


def test_main_version_flag_decides_nothing(run_main, cfg, active, capsys):
    assert run_main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("PDFApps ")
    assert not cfg.exists()


@pytest.mark.parametrize("kind", ["first_write_only", "every_notice_write"])
def test_main_a_config_write_failure_keeps_the_start_and_the_file(
        run_main, cfg, pdf, active, qtbot, monkeypatch, kind):
    from PySide6.QtCore import Qt

    _write(cfg, CONFIG_1152)
    real_update = i18n._update_config
    refused = []

    def update(mutator):
        probe: dict = {}
        mutator(probe)
        if (kind == "first_write_only" and not refused) or (
                kind == "every_notice_write" and rn.CONFIG_KEY in probe):
            refused.append(dict(probe))
            raise PermissionError(13, "Access is denied", str(cfg))
        return real_update(mutator)

    monkeypatch.setattr(i18n, "_update_config", update)

    def first_run(win):
        assert win._viewer.current_path() == str(pdf)
        qtbot.waitUntil(lambda: len(_notices(win)) == 1)
        qtbot.keyClick(_notices(win)[0], Qt.Key.Key_Escape)
        qtbot.waitUntil(lambda: _notices(win) == [])
        win.close()

    assert run_main([str(pdf)], first_run) == 0
    assert refused[0] == {rn.CONFIG_KEY: rn.PENDING}
    saved = _read(cfg)
    assert os.path.normpath(str(pdf)) in saved["recent_files"]
    if kind == "first_write_only":
        assert saved[rn.CONFIG_KEY] == rn.SEEN
    else:
        # Never stored: it comes back at the next start.
        assert rn.CONFIG_KEY not in saved
        assert refused == [{rn.CONFIG_KEY: rn.PENDING},
                           {rn.CONFIG_KEY: rn.SEEN}]
        assert rn.decide_at_startup() is True
