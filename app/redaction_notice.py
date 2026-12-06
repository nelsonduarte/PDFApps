"""PDFApps – whether to show the one-time notice about old redactions.

Before 1.15.3, text removed by a redaction (Redact, Edit existing text,
replacing page numbers) could stay in the saved file. The Microsoft Store,
the Snap and the AUR update the app on their own and show no release
notes, so the app tells the users who had an earlier version, once.

Nothing in the config says which version wrote it. What tells an update
from a fresh install is whether the config file existed when this code
first ran, before anything of that run wrote it; the decision is then
stored under ``CONFIG_KEY`` so the next starts do not have to guess
again. A fresh install that opens a tool or a file creates the config in
its first run, so asking any later than that would see an update.

No Qt imports: the dialog is ``app/redaction_notice_dialog.py``.
"""

from __future__ import annotations

import json
import logging
import os
import re

from app import constants

_log = logging.getLogger(__name__)

#: The release that fixed the defects. A fact about the past, so it does
#: not follow APP_VERSION: a user who jumps from 1.15.2 to a later version
#: still redacted "before 1.15.3".
FIXED_IN = "1.15.3"

#: Config key and its values.
CONFIG_KEY = "redaction_notice"
PENDING = "pending"        # updated from an earlier version, not closed yet
SEEN = "seen"              # the user closed the notice
NOT_NEEDED = "not_needed"  # the first run of FIXED_IN or later was a fresh install

#: The fixed release's entry in the site's changelog. docs/changelog.html
#: has to give that entry this id; tests/test_redaction_notice.py checks
#: it as soon as the entry exists. Without it the page still opens, at its
#: top.
LEARN_MORE_URL = f"https://pdf-apps.com/changelog#v{FIXED_IN}"

_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def _version(text) -> tuple[int, int, int] | None:
    m = _VERSION_RE.match(text) if isinstance(text, str) else None
    return tuple(int(g) for g in m.groups()) if m else None


def is_active(app_version: str | None = None) -> bool:
    """Whether this build has the fix, so that the notice can tell the user
    to redo the redactions with it. Read at call time, not import time, so
    a test can set ``constants.APP_VERSION``."""
    if app_version is None:
        app_version = constants.APP_VERSION
    current = _version(app_version)
    return current is not None and current >= _version(FIXED_IN)


def decide(existed: bool, config: dict | None,
           app_version: str | None = None) -> tuple[bool, str | None]:
    """``(show, state_to_store)`` from the config as found at startup.

    *existed*: whether the config file was there. *config*: its contents,
    or None when it could not be read or is not a JSON object.
    ``state_to_store`` is None when nothing has to be written.
    """
    if not is_active(app_version):
        # A build without the fix decides nothing: once one with the fix
        # runs, this user still counts as one who had an earlier version.
        return False, None
    state = config.get(CONFIG_KEY) if config is not None else None
    if state in (SEEN, NOT_NEEDED):
        return False, None
    if state == PENDING:
        return True, None
    if existed:
        # An update, an unreadable config, or a value this module never
        # writes. All but the first are rare, and showing the notice once
        # too often costs a click; not showing it to someone who redacted
        # with an old version costs what the notice is about.
        return True, PENDING
    return False, NOT_NEEDED


def _read(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError, RecursionError):
        # Missing, unreadable (a folder, no permission), not UTF-8, not
        # JSON or nested too deep: all of them are "no usable config",
        # which decide() tells apart with the existence check.
        return None
    return cfg if isinstance(cfg, dict) else None


def _store(state: str) -> bool:
    """Write *state* under CONFIG_KEY; False when the config could not be
    written. A failure is logged, never raised: the caller is the startup
    of the app, and the notice is not worth failing it."""
    from app import i18n

    def mutate(cfg: dict) -> None:
        # Another instance may have settled it after our read. Only
        # closing the notice moves it on from SEEN or NOT_NEEDED.
        if state == SEEN or cfg.get(CONFIG_KEY) not in (SEEN, NOT_NEEDED):
            cfg[CONFIG_KEY] = state

    try:
        i18n._update_config(mutate)
    except Exception:
        _log.warning("redaction notice: could not store %r in the config",
                     state, exc_info=True)
        return False
    return True


def decide_at_startup() -> bool:
    """Decide, store the decision, and say whether to show the notice.

    Must run before anything in this run writes the config. Never raises:
    an error here is logged and the notice is not shown.
    """
    try:
        from app import i18n
        path = i18n._CONFIG_PATH
        existed = os.path.exists(path)
        show, state = decide(existed, _read(path))
        if state is not None:
            _log.info("redaction notice: %s", state)
            _store(state)
        return show
    except Exception:
        _log.warning("redaction notice: startup check failed", exc_info=True)
        return False


def mark_seen() -> bool:
    """The user closed the notice: do not show it again."""
    return _store(SEEN)
