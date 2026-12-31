"""The texts of the compression levels give the numbers Compress works with.

In each of the languages, a text says first the resolution of the level, then
the one that scans in black and white are not brought below, if it is higher,
and last the JPEG quality. The numbers come from the code: when a level
changes there, these tests fail until the texts say the same.
"""

from __future__ import annotations

import re

import pytest

from app import i18n
from app.pdf_ops.image_rewrite import dpi_for_bitonal
from app.utils import _COMPRESS_LEVELS

every_level_text = pytest.mark.parametrize(
    ("lang", "level"),
    [(lang, level) for lang in i18n.available_languages()
     for level in _COMPRESS_LEVELS])


def _text(lang: str, level: str) -> str:
    # Not t(): it gives the English text where a language has none.
    return i18n._TRANSLATIONS[lang][f"tool.compress.{level}"]


def _numbers_of_the_code(level: str) -> list[int]:
    dpi = _COMPRESS_LEVELS[level]["dpi"]
    bitonal_dpi = dpi_for_bitonal(dpi)
    return [dpi, *([bitonal_dpi] if bitonal_dpi > dpi else []),
            _COMPRESS_LEVELS[level]["quality"]]


@every_level_text
def test_a_level_text_gives_the_numbers_of_the_code(lang: str, level: str):
    numbers = [int(number) for number in re.findall(r"\d+", _text(lang, level))]
    assert numbers == _numbers_of_the_code(level)


@every_level_text
def test_a_level_text_has_one_dash(lang: str, level: str):
    """The window cuts the text there: the name goes in the list, and the
    rest is shown below it."""
    assert _text(lang, level).count("—") == 1
