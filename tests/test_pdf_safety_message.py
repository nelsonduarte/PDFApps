"""What ``show_error`` shows for a refused write (PR-SEC1, R2).

A :class:`app.page_geometry.PdfSafetyError` is not a crash: the app
refused to write because it could not prove the result. It gets a warning
with the class's own text and the page, no details pane and no extra
button, and the log gets the class, the page and the failed checks,
never the exception's text or its cause (which may quote the page).
The generic path and the wrong password are unchanged.
"""

import logging

import pytest
from PySide6.QtWidgets import QMessageBox

from app import utils
from app.editor.apply_edits import (
    EditPageGeometryUnsupported,
    EditUserUnitUnsupported,
)
from app.i18n import t
from app.page_geometry import (
    PdfSafetyError,
    UnsupportedPageGeometry,
    UserUnitUnsupported,
)
from app.redaction import RedactionOverAnnotations, RedactionVerificationError
from app.tools._page_numbers_core import PageNumberReplaceUnverified


def _boxes_shown(monkeypatch):
    """Every QMessageBox ``exec``'d: (icon, title, text, details, buttons)."""
    boxes = []

    def _exec(box):
        boxes.append((box.icon(), box.windowTitle(), box.text(),
                      box.detailedText(), list(box.buttons())))
        return 0
    monkeypatch.setattr(QMessageBox, "exec", _exec)
    return boxes


class _ToolRefusal(RedactionVerificationError):
    """A tool's own refusal, with its own text (as the page numbers do)."""

    message_key = "tool.err.page_geometry_unsupported"


_CASES = [
    (RedactionVerificationError(2, ("V1", "V3")),
     "tool.err.redaction_unverified", 3, "V1, V3"),
    (RedactionOverAnnotations(0, ("V7",)),
     "tool.err.redaction_annotations", 1, "V7"),
    (UnsupportedPageGeometry(4, "/Rotate 45"),
     "tool.err.page_geometry_unsupported", 5, "-"),
    (UserUnitUnsupported(9, "/UserUnit 2"),
     "tool.err.user_unit_unsupported", 10, "-"),
    (_ToolRefusal(6, ("error",)),
     "tool.err.page_geometry_unsupported", 7, "error"),
    (PageNumberReplaceUnverified(1, ("V2",)),
     "tool.page_numbers.err.replace_unverified", 2, "V2"),
    (EditPageGeometryUnsupported(11, "/Rotate 45"),
     "edit.err.page_geometry_unsupported", 12, "-"),
    (EditUserUnitUnsupported(0, "/UserUnit 2"),
     "edit.err.user_unit_unsupported", 1, "-"),
]


@pytest.mark.parametrize("exc,key,page,checks", _CASES,
                         ids=[type(c[0]).__name__ for c in _CASES])
def test_a_refused_write_is_a_warning_with_the_page(
        qapp, monkeypatch, caplog, exc, key, page, checks):
    boxes = _boxes_shown(monkeypatch)
    with caplog.at_level(logging.DEBUG):
        utils.show_error(None, exc)
    assert boxes == [(QMessageBox.Icon.Warning, t("msg.warning"),
                      t(key, page=page), "", [])]
    assert str(page) in boxes[0][2] and "{page}" not in boxes[0][2]
    records = [r for r in caplog.records if r.name == "root"]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is None, "no traceback"
    assert records[0].getMessage() == (
        f"PDF write refused: {type(exc).__name__} on page {page} "
        f"(checks: {checks})")


def test_the_text_of_the_exception_and_its_cause_stay_out(
        qapp, monkeypatch, caplog):
    boxes = _boxes_shown(monkeypatch)
    try:
        try:
            raise RuntimeError("the page said SECRET-CAUSE")
        except RuntimeError as cause:
            raise RedactionVerificationError(
                0, ("error",), "reason with SECRET-REASON") from cause
    except RedactionVerificationError as exc:
        with caplog.at_level(logging.DEBUG):
            utils.show_error(None, exc)
    assert "SECRET" not in caplog.text
    assert not any("SECRET" in str(part) for box in boxes for part in box)


def test_a_refusal_is_not_a_value_error():
    assert not issubclass(PdfSafetyError, ValueError)


@pytest.mark.parametrize("exc", [ValueError("boom"), RuntimeError("boom"),
                                 OSError("boom"), Exception("boom")],
                         ids=lambda e: type(e).__name__)
def test_the_generic_path_is_unchanged(qapp, monkeypatch, exc):
    boxes = _boxes_shown(monkeypatch)
    utils.show_error(None, exc)
    assert [(b[0], b[1], b[2], b[3]) for b in boxes] == [
        (QMessageBox.Icon.Critical, t("msg.error"), t("msg.unexpected"),
         f"{type(exc).__name__}: boom")]


def test_the_wrong_password_is_unchanged(qapp, monkeypatch):
    boxes = _boxes_shown(monkeypatch)
    utils.show_error(None, utils.WrongPasswordError("wrong"))
    assert [(b[0], b[2], b[3]) for b in boxes] == [
        (QMessageBox.Icon.Warning, "wrong", "")]
