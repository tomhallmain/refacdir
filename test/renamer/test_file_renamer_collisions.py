"""Name collisions are recognized whatever language the OS words the error in."""

import errno
import os

import pytest

from refacdir.file_renamer import FileRenamer

_FIXED_TIME = 1_701_000_000.0


@pytest.fixture(autouse=True)
def windows_rename_in_german(monkeypatch):
    """``os.rename`` that refuses an existing target, as on Windows, with a German message."""
    cwd = os.getcwd()
    real_rename = os.rename

    def rename(src, dst):
        if os.path.exists(dst):
            raise FileExistsError(
                errno.EEXIST, "Eine Datei kann nicht erstellt werden, wenn sie bereits vorhanden ist", src)
        real_rename(src, dst)

    monkeypatch.setattr(os, "rename", rename)
    yield
    os.chdir(cwd)


def _contents(directory):
    return sorted(p.read_text(encoding="utf-8") for p in directory.iterdir() if p.is_file())


def test_files_with_the_same_time_all_get_a_name(tmp_path):
    # Its own directory: the root conftest puts cache/ and configs/ in tmp_path.
    root = tmp_path / "files"
    root.mkdir()
    for name in "abc":
        path = root / f"{name}.txt"
        path.write_text(name, encoding="utf-8")
        os.utime(path, (_FIXED_TIME, _FIXED_TIME))

    FileRenamer(str(root), preserve_alpha=False).rename_by_mtime("*.txt", "out_")

    assert all(p.name.startswith("out_") for p in root.iterdir())
    assert _contents(root) == ["a", "b", "c"]


def _source_and_target(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "a.txt").write_text("new", encoding="utf-8")
    (target / "a.txt").write_text("old", encoding="utf-8")
    return source, target


def test_move_finds_an_unused_name_when_asked_to(tmp_path):
    source, target = _source_and_target(tmp_path)
    FileRenamer(str(source), find_unused_filenames=True).move_files("*.txt", str(target))
    assert (target / "a.txt").read_text(encoding="utf-8") == "old"
    assert (target / "a_1.txt").read_text(encoding="utf-8") == "new"


def test_move_raises_on_a_collision_otherwise(tmp_path):
    source, target = _source_and_target(tmp_path)
    with pytest.raises(FileExistsError):
        FileRenamer(str(source)).move_files("*.txt", str(target))
    assert _contents(source) == ["new"]
    assert _contents(target) == ["old"]
