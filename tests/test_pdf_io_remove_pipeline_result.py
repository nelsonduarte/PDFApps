"""``pdf_io.remove_pipeline_result``: what it deletes, and all it leaves.

A tool page keeps its results in a pipeline temp folder of its own, one
folder per result (``BasePage._make_pipeline_temp``). When Rotate's result
reaches a tab that was closed in the meantime, the window deletes that
result and its folder with this function, at once: from an encrypted PDF
the result is a decrypted copy, and the next cleanup may come only when the
window closes. It must delete nothing else: not a file outside the pipeline
folders, whatever its path says before it is resolved, not the pipeline
folder itself, not a folder a tab still shows a file from.

No Qt: the function is pure, and these run headless.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

import pytest

from app.pdf_io import remove_pipeline_result

_WINDOWS_ONLY = pytest.mark.skipif(
    sys.platform != "win32", reason="a Windows path spelling")


def _result(root: Path, folder: str = "k3j_x9",
            name: str = "alfa ç_result.pdf") -> Path:
    path = root / folder / name
    path.parent.mkdir(parents=True)
    path.write_bytes(b"%PDF-1.7 result")
    return path


def _link_dir(target: Path, link: Path) -> None:
    """A link to a folder: a symlink where it may be made, else (Windows
    without the right to make one) a junction, which needs no right."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except OSError:
        if sys.platform != "win32":
            raise
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


@pytest.fixture
def root(tmp_path) -> Path:
    pipe = tmp_path / "pdfapps_pipe ç"
    pipe.mkdir()
    return pipe


def test_deletes_the_result_and_its_own_folder(root):
    path = _result(root)

    assert remove_pipeline_result(str(path), [str(root)]) is True

    assert not path.exists() and not path.parent.exists()
    assert root.is_dir()


def test_any_of_the_pipeline_folders_will_do(root, tmp_path):
    other = tmp_path / "pdfapps_other"
    other.mkdir()
    path = _result(other)

    assert remove_pipeline_result(str(path), [None, str(root), str(other)])

    assert not path.parent.exists()


def test_a_folder_whose_result_is_already_gone_goes_too(root):
    path = _result(root)
    path.unlink()

    assert remove_pipeline_result(str(path), [str(root)]) is True

    assert not path.parent.exists()


def test_a_path_outside_the_pipeline_folders_stays(root, tmp_path):
    path = _result(tmp_path / "pasta do utilizador")

    assert remove_pipeline_result(str(path), [str(root)]) is False

    assert path.read_bytes() == b"%PDF-1.7 result"


def test_a_file_in_the_pipeline_folder_itself_stays(root):
    path = root / "solto.pdf"
    path.write_bytes(b"%PDF-1.7 loose")
    sibling = _result(root)

    assert remove_pipeline_result(str(path), [str(root)]) is False

    assert path.exists() and sibling.exists() and root.is_dir()


def test_a_pipeline_folder_inside_another_stays(root):
    # A folder directly in one pipeline folder, but itself another page's
    # pipeline folder: the other page's, not a result's own.
    inner = root / "pdfapps_inner"
    inner.mkdir()
    path = inner / "x.pdf"
    path.write_bytes(b"%PDF-1.7 result")

    assert remove_pipeline_result(str(path), [str(root), str(inner)]) is False

    assert path.exists() and inner.is_dir()


def test_a_folder_deeper_down_stays(root):
    path = _result(root, folder="k3j_x9/fundo")

    assert remove_pipeline_result(str(path), [str(root)]) is False

    assert path.exists()


def test_a_folder_that_only_shares_the_name_s_start_stays(root, tmp_path):
    # Compared as text, "<root>-copia\..." starts with "<root>".
    path = _result(tmp_path / (root.name + "-copia"))

    assert remove_pipeline_result(str(path), [str(root)]) is False

    assert path.exists()


def test_dot_dot_out_of_the_pipeline_folder_stays(root, tmp_path):
    outside = _result(tmp_path / "fora")
    # Its text starts with the pipeline folder; resolved, it is outside.
    path = os.path.join(str(root), "k3j_x9", "..", "..", "fora", "k3j_x9",
                        outside.name)
    (root / "k3j_x9").mkdir()

    assert remove_pipeline_result(path, [str(root)]) is False

    assert outside.exists() and (root / "k3j_x9").is_dir()


def test_a_link_out_of_the_pipeline_folder_stays(root, tmp_path):
    outside = _result(tmp_path / "fora")
    link = root / "k3j_x9"
    _link_dir(outside.parent, link)
    try:
        path = link / outside.name
        assert path.exists()  # the link leads to the user's file

        assert remove_pipeline_result(str(path), [str(root)]) is False

        assert outside.read_bytes() == b"%PDF-1.7 result"
        assert os.path.lexists(link)
    finally:
        # The link only, never what it leads to.
        if sys.platform == "win32":
            os.rmdir(link)
        else:
            os.unlink(link)


def test_a_folder_a_tab_still_shows_a_file_from_stays(root):
    path = _result(root)

    assert remove_pipeline_result(str(path), [str(root)],
                                  keep=[None, str(path)]) is False

    assert path.exists()


def test_a_folder_holding_anything_else_stays(root):
    path = _result(root)
    other = path.parent / "outro.pdf"
    other.write_bytes(b"%PDF-1.7 other")

    assert remove_pipeline_result(str(path), [str(root)]) is False

    assert path.exists() and other.exists()


def test_a_folder_holding_one_file_that_is_not_the_result_stays(root):
    # One file, as a result's folder holds, but by another name.
    folder = root / "k3j_x9"
    folder.mkdir()
    other = folder / "outro.pdf"
    other.write_bytes(b"%PDF-1.7 other")

    assert remove_pipeline_result(str(folder / "alfa ç_result.pdf"),
                                  [str(root)]) is False

    assert other.read_bytes() == b"%PDF-1.7 other"


def _short_name(path: Path) -> str | None:
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    return buf.value if 0 < n < len(buf) else None


@_WINDOWS_ONLY
def test_a_tab_naming_the_result_by_its_short_name_keeps_it(root):
    path = _result(root, folder="pasta longa do resultado")
    short = _short_name(path)
    # Its folder must have a short name of its own: under the long one, a
    # short file name alone would still be found inside it as text.
    if not short or (os.path.normcase(os.path.dirname(short))
                     == os.path.normcase(str(path.parent))):
        pytest.skip("this volume makes no 8.3 short names "
                    "(fsutil 8dot3name), so there is none to name it by")

    assert remove_pipeline_result(str(path), [str(root)],
                                  keep=[short]) is False

    assert path.exists()


@_WINDOWS_ONLY
def test_a_tab_naming_the_result_with_the_long_path_prefix_keeps_it(root):
    path = _result(root)

    assert remove_pipeline_result(str(path), [str(root)],
                                  keep=["\\\\?\\" + str(path)]) is False

    assert path.exists()


@_WINDOWS_ONLY
def test_pipeline_folders_named_with_the_long_path_prefix_count(root):
    path = _result(root)

    assert remove_pipeline_result(str(path), ["\\\\?\\" + str(root)]) is True

    assert not path.parent.exists() and root.is_dir()


@_WINDOWS_ONLY
def test_a_result_named_with_the_long_path_prefix_goes_as_any_other(root):
    path = _result(root)

    assert remove_pipeline_result("\\\\?\\" + str(path), [str(root)]) is True

    assert not path.parent.exists() and root.is_dir()


@pytest.mark.parametrize("key, expected", [
    ("\\\\?\\c:\\temp\\x.pdf", "c:\\temp\\x.pdf"),
    ("\\\\?\\unc\\host\\share\\x.pdf", "\\\\host\\share\\x.pdf"),
    ("c:\\temp\\x.pdf", "c:\\temp\\x.pdf"),
    ("\\\\host\\share\\x.pdf", "\\\\host\\share\\x.pdf"),
    ("/home/u/x.pdf", "/home/u/x.pdf"),
], ids=["drive", "unc", "plain", "plain_unc", "posix"])
def test_only_the_long_path_prefix_goes(key, expected):
    # Text only, on any platform: no UNC share is reached.
    from app.pdf_io import _without_long_prefix

    assert _without_long_prefix(key) == expected


@pytest.mark.parametrize("path", ["", None])
def test_no_path_deletes_nothing(root, path):
    sibling = _result(root)

    assert remove_pipeline_result(path, [str(root)]) is False

    assert sibling.exists()


def test_a_missing_folder_is_no_error(root):
    assert remove_pipeline_result(str(root / "nada" / "x.pdf"),
                                  [str(root)]) is False
