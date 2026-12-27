"""A form field for the PDFs of the tests.

Not a test module: pytest does not collect it, because its name matches
neither ``test_*.py`` nor ``*_test.py``. Tests import it by bare name, like
``_inline_background.py``.
"""

from __future__ import annotations

import pymupdf


def add_text_field(doc: pymupdf.Document) -> None:
    """Add a text field, "nome", that says "antes" to the first page of
    ``doc``. The caller saves it."""
    widget = pymupdf.Widget()
    widget.field_name = "nome"
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT  # type: ignore[attr-defined]
    widget.field_value = "antes"
    widget.rect = pymupdf.Rect(20, 20, 180, 40)
    doc[0].add_widget(widget)
