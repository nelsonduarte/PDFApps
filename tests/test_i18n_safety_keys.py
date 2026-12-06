"""The texts of the refused writes, in the 8 languages (PR-SEC1).

``show_error`` builds the key at run time from the class
(``type(exc).message_key``), so a grep for a key does not find its use:
this test walks every subclass of ``PdfSafetyError`` instead. Each key is
in every language, with a text of its own per language, ``{page}`` as its
only placeholder in all of them (M-6) and no U+2014.
"""

import importlib
import json
import string
from pathlib import Path

import pytest

from app.page_geometry import PdfSafetyError

ROOT = Path(__file__).resolve().parent.parent
LANGS = ["en", "pt", "es", "fr", "de", "zh", "it", "nl"]
# Every module that defines a PdfSafetyError subclass.
MODULES = ["app.editor.apply_edits", "app.page_geometry", "app.redaction",
           "app.tools._page_numbers_core"]
# The keys as they stand; a new subclass must add its key here too.
EXPECTED_KEYS = {
    "tool.err.redaction_unverified",
    "tool.err.redaction_annotations",
    "tool.err.page_geometry_unsupported",
    "tool.err.user_unit_unsupported",
    "tool.page_numbers.err.replace_unverified",
    # the editor's texts for the same refusals (review D12)
    "edit.err.page_geometry_unsupported",
    "edit.err.user_unit_unsupported",
}


def _translations():
    return json.loads((ROOT / "app" / "translations.json")
                      .read_text(encoding="utf-8"))


def _subclasses(cls):
    out = [cls]
    for sub in cls.__subclasses__():
        out.extend(_subclasses(sub))
    return out


def _safety_classes():
    for name in MODULES:
        importlib.import_module(name)
    return [c for c in _subclasses(PdfSafetyError)
            if c.__module__.startswith("app.")]


def _fields(text):
    return sorted(f for _lit, f, _spec, _conv in string.Formatter().parse(text)
                  if f is not None)


def test_every_class_has_one_of_the_expected_keys():
    classes = _safety_classes()
    assert {c.__module__ for c in classes} == set(MODULES)
    keys = {c.message_key for c in classes}
    assert keys == EXPECTED_KEYS


# Every key PR-SEC1 adds, with the placeholders it takes in all languages:
# the refusals of a write name the page; the refused click (status bar,
# R3a) names nothing.
KEY_FIELDS = dict({key: ["page"] for key in EXPECTED_KEYS},
                  **{"edit.err.text_edit_unsupported_here": []})


@pytest.mark.parametrize("key", sorted(KEY_FIELDS))
def test_the_key_is_in_every_language(key):
    langs = _translations()
    assert list(langs) == LANGS
    texts = {lang: langs[lang].get(key, "") for lang in LANGS}
    assert all(text.strip() for text in texts.values()), texts
    assert len(set(texts.values())) == len(LANGS), "one text per language"
    assert not any(chr(0x2014) in text for text in texts.values())
    for lang, text in texts.items():
        assert _fields(text) == KEY_FIELDS[key], (lang, text)
        if KEY_FIELDS[key]:
            assert "{page}" not in text.format(page=12), lang
            assert "12" in text.format(page=12), lang


def test_the_languages_have_the_same_keys():
    langs = _translations()
    assert all(set(keys) == set(langs["en"]) for keys in langs.values())


def test_the_english_texts():
    en = _translations()["en"]
    assert en["tool.err.redaction_unverified"].startswith(
        "PDFApps could not confirm that the edit on page {page} removed "
        "exactly what it should, and nothing else. Nothing was saved")
    assert "it is enough to remove that edit" in en[
        "tool.err.redaction_unverified"]
    assert "remove them first" not in en["tool.err.redaction_annotations"]
    assert "it is enough to remove that redaction" in en[
        "tool.err.redaction_annotations"]
    # the way out the question already offers ("No = keep old and add new
    # on top"), named with the same word
    assert "answer No to keep the old numbers" in en[
        "tool.page_numbers.err.replace_unverified"]
    assert "No  = keep old and add new on top" in en[
        "tool.page_numbers.existing_found"]


@pytest.mark.parametrize("what", ["page_geometry", "user_unit"])
def test_the_editor_says_the_edits_are_still_pending(what):
    """Review D12: the editor's text is the tool's, then the way out the
    redaction's text gives; the tool's own text is left as it was (the
    page numbers show it)."""
    langs = _translations()
    for lang in LANGS:
        texts = langs[lang]
        tool = texts[f"tool.err.{what}_unsupported"]
        editor = texts[f"edit.err.{what}_unsupported"]
        first = tool.rsplit(".", 2)[0] if lang != "zh" else tool.split("。")[0]
        assert editor.startswith(first), lang
        # the end of the way out, the same words as the redaction's text
        assert editor.endswith(
            texts["tool.err.redaction_unverified"][-25:]), lang
        assert len(editor) > len(tool), lang
    en, pt = langs["en"], langs["pt"]
    assert en[f"edit.err.{what}_unsupported"].endswith(
        "Nothing was saved, and your edits are still pending: to save the "
        "others, it is enough to remove that edit.")
    assert en[f"tool.err.{what}_unsupported"].endswith("Nothing was saved.")
    assert pt[f"edit.err.{what}_unsupported"].endswith(
        "Nada foi gravado e as edições continuam pendentes: para gravar as "
        "outras, basta retirar essa edição.")
