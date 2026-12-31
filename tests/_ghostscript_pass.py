"""Turn on the Ghostscript pass of Compress in a test.

Not a test module: pytest does not collect it, and the tests import it by
bare name (same mechanism as ``_inline_background.py``).
"""

from __future__ import annotations

import pytest


def turn_on_ghostscript(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever this version does, ``_compress_pdf`` runs its Ghostscript
    pass, if ``app.utils._find_gs`` finds one.

    A test of that pass needs this besides its stand-in for ``_find_gs``.
    Without it the stand-in is never asked for, and a test that only looks at
    the end of the pipeline passes all the same.
    """
    monkeypatch.setattr("app.utils.USE_GHOSTSCRIPT", True)
