"""PDFApps – entry point."""
import os
import sys

# Font subsetting child of the compress tool (app/_font_subset.py). It has
# to stay above every other import, so that this file makes the child load
# neither Qt nor the app, and it must run before logging setup and
# single-instance forwarding. In the bundle a runtime hook has already loaded
# a little of Qt by now: see the docstring of that module.
# The whole block is guarded, the import included, and leaves by os._exit:
# an exception escaping to the windowed bootloader opens its "Unhandled
# exception in script" dialog and blocks there. dump_traceback_later is no
# substitute: with the GIL held it did not fire in the bundle.
if sys.argv[1:2] == ["--internal-subset-fonts"]:
    try:
        from app._font_subset import worker_main
        worker_main()
    finally:
        os._exit(2)

import argparse
import logging

from PySide6.QtWidgets import QApplication, QMessageBox

try:
    # Defensive import — surfaces the missing-dependency dialog before
    # the rest of app.* drags pypdf in via tools/*.py and crashes with
    # an opaque traceback. The names are intentionally unused here.
    from pypdf import PdfReader, PdfWriter  # noqa: F401
except ImportError:
    _app = QApplication(sys.argv)
    QMessageBox.critical(None, "Missing dependency",
                         "Install the pypdf library:\n\npip install pypdf")
    sys.exit(1)

try:
    import pymupdf  # PyMuPDF — used by viewer render, editor, most tools
    del pymupdf
except ImportError:
    _app = QApplication(sys.argv)
    QMessageBox.critical(None, "Missing dependency",
                         "Install PyMuPDF:\n\npip install pymupdf")
    sys.exit(1)

from app.constants import APP_VERSION
from app.window import MainWindow
from app.styles import STYLE, STYLE_LIGHT
from app.utils import _make_palette, setup_logging


def _excepthook(exc_type, exc_value, exc_traceback):
    """Route uncaught exceptions through the logging framework so
    PyInstaller --windowed builds still surface crashes in the log
    file instead of silently swallowing them on closed stderr.

    Without this hook (R7 I2), tracebacks raised from queued Qt slots
    in console=False builds (Windows/macOS PyInstaller --windowed) are
    written to a stderr stream wired to ``NUL`` / ``/dev/null`` and
    never reach ``pdfapps.log`` either. The default :data:`sys.excepthook`
    only prints to stderr, so the user sees a silent "nothing happened"
    while we have zero diagnostic trail.

    KeyboardInterrupt keeps the default behavior so Ctrl-C in a console
    build still exits cleanly without spamming the log.
    """
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    logging.getLogger(__name__).critical(
        "Uncaught exception",
        exc_info=(exc_type, exc_value, exc_traceback),
    )
    # Best-effort: surface a user-facing dialog so the app doesn't appear
    # to silently hang after a slot blew up. Guarded against the (rare)
    # case where the QApplication is gone or QMessageBox itself raises.
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is not None:
            QMessageBox.critical(
                None, "Unexpected error",
                f"{exc_type.__name__}: {exc_value}\n\nDetails logged.",
            )
    except Exception:
        pass


def _load_dark_pref() -> bool:
    try:
        import json
        from app.i18n import _CONFIG_PATH
        with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f).get("dark_mode", True)
    except Exception:
        return True


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the PDFApps command-line.

    Accepting *multiple* positional PDF paths fixes R8-M1: previously
    only ``sys.argv[1]`` was loaded, so dragging-and-dropping more than
    one file onto the executable (or "Open With" multi-selection on
    Windows / macOS) silently dropped every file after the first.
    ``argparse`` also brings standard ``--help`` / ``--version`` for
    free; the old hand-rolled parser treated ``-h`` as an invalid path
    and launched into the welcome screen.
    """
    parser = argparse.ArgumentParser(
        prog="pdfapps",
        description="PDFApps — fast desktop PDF editor.",
        add_help=True,
    )
    parser.add_argument(
        "files", nargs="*", metavar="PDF",
        help=("One or more PDF files to open. Each file opens in its "
              "own tab. Defaults to the welcome screen."),
    )
    parser.add_argument(
        "-v", "--version", action="version",
        version=f"PDFApps {APP_VERSION}",
    )
    return parser.parse_args(argv)


def main():
    setup_logging()
    # Install the global excepthook AFTER setup_logging (so the rotating
    # file handler is in place) and BEFORE QApplication so any crash in
    # window construction is already covered.
    sys.excepthook = _excepthook
    # Parse BEFORE QApplication so --help / --version exit cleanly
    # without bringing up the Qt event loop (and the splash screen).
    args = _parse_args(sys.argv[1:])

    # Single-instance forwarding: if PDFApps is already running and the
    # user double-clicked a PDF (or invoked us with one or more files),
    # ship the paths over QLocalSocket and exit. The running instance
    # opens them as new tabs and raises its window — much faster and
    # less RAM than a second full process. Must happen BEFORE
    # QApplication() so we never pay the splash/startup cost in the
    # second invocation.
    #
    # QLocalSocket.waitForConnected/waitForBytesWritten work standalone
    # without any QApplication/QCoreApplication instance — so we do NOT
    # construct a probe app here. A previous version did, then tried to
    # ``del _probe_app`` before constructing the main app, but ``del``
    # only drops the Python reference; the Qt singleton survives and
    # the subsequent QApplication construction raised
    # ``RuntimeError: Please destroy the QCoreApplication singleton
    # before creating a new QApplication instance.`` That crashed the
    # cold-start "open PDF from Explorer" path (the most common second
    # invocation scenario when PDFApps was not already running).
    pdf_files = [
        os.path.abspath(f) for f in (args.files or [])
        if os.path.isfile(f) and f.lower().endswith(".pdf")
    ]
    if pdf_files:
        from app.single_instance import send_to_existing
        if send_to_existing(pdf_files):
            # Paths delivered to the existing instance — quit silently.
            sys.exit(0)

    # Before anything of this run writes the config: the files opened below
    # go into the recent files, which creates the config of a fresh install
    # and would make it look like an update. See app/redaction_notice.py.
    from app import redaction_notice
    show_redaction_notice = redaction_notice.decide_at_startup()

    app = QApplication(sys.argv)
    app.setApplicationName(" ")
    app.setApplicationDisplayName(" ")
    app.setStyle("Fusion")
    dark = _load_dark_pref()
    app.setPalette(_make_palette(dark))
    app.setStyleSheet(STYLE if dark else STYLE_LIGHT)

    window = MainWindow()
    window.show()
    # After a Linux self-update: this version started, so the copy of the
    # previous one kept in case it did not is no longer needed.
    from app.update_apply import discard_backup_after_update
    discard_backup_after_update()

    # Open PDFs passed as arguments (e.g.: double-click on a .pdf file
    # or multi-select "Open With" on Windows/macOS). Each valid path
    # opens through _load_and_track so it lands in a new tab and is
    # appended to the recents list, matching drag-and-drop semantics.
    for pdf_arg in args.files:
        if os.path.isfile(pdf_arg) and pdf_arg.lower().endswith(".pdf"):
            window._load_and_track(pdf_arg)

    if show_redaction_notice:
        from app import redaction_notice_dialog
        redaction_notice_dialog.open_when_idle(window)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
