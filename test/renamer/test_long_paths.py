"""Files whose full path is over the Windows length limit: matching, renaming, reversal."""

import os

import pytest

from lib.utils import Utils, WINDOWS_MAX_PATH_LENGTH
from refacdir.batch_job_history import begin_batch_job, finish_batch_job, reverse_job
from refacdir.batch_renamer import BatchRenamer, Location
from refacdir.filename_ops import FilenameMappingDefinition
from refacdir.renamer_rule_generation import common_pattern_presets
from refacdir.search_funcs import is_long_path


def _path_of_length(directory, length, extension=".txt"):
    stem_length = length - len(str(directory)) - 1 - len(extension)
    assert stem_length > 0
    return os.path.join(str(directory), "a" * stem_length + extension)


@pytest.fixture
def root(tmp_path, monkeypatch):
    # A directory of its own: the autouse fixtures create configs/ in tmp_path.
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    monkeypatch.chdir(files_dir)  # restores the cwd, which FileRenamer changes
    return files_dir


def test_matches_only_paths_over_the_limit(root):
    assert is_long_path(_path_of_length(root, WINDOWS_MAX_PATH_LENGTH)) is False
    assert is_long_path(_path_of_length(root, WINDOWS_MAX_PATH_LENGTH + 1)) is True


def test_relative_name_is_measured_with_its_directories():
    name = "a" * 60 + ".txt"
    limit = len(os.path.abspath(name)) + 10
    assert is_long_path(name, max_length=limit) is False
    assert is_long_path(os.path.join("d" * 20, name), max_length=limit) is True


def test_unfixable_path_is_not_matched(root):
    deep = os.path.join(str(root), *["d" * 50] * 5)
    assert is_long_path(os.path.join(deep, "a" * 100 + ".txt")) is False


def test_length_counts_utf16_units():
    assert Utils.path_length("ab") == 2
    assert Utils.path_length("\U0001F600") == 2


@pytest.mark.parametrize(
    "path, expected",
    [
        (r"C:\dir\file.txt", r"\\?\C:\dir\file.txt"),
        (r"\\server\share\file.txt", r"\\?\UNC\server\share\file.txt"),
        (r"\\?\C:\dir\file.txt", r"\\?\C:\dir\file.txt"),
    ],
)
def test_extended_length_path(path, expected):
    assert Utils.extended_length_path(path) == expected


def test_long_path_leaves_a_short_path_unchanged():
    assert Utils.long_path("file.txt") == "file.txt"


def test_preset_shortens_an_over_limit_file_and_can_be_reversed(root):
    preset = next(
        p for p in common_pattern_presets() if p["search_patterns"] == "{{is_long_path}}"
    )
    original = _path_of_length(root, WINDOWS_MAX_PATH_LENGTH + 10)
    with open(Utils.long_path(original), "w", encoding="utf-8") as f:
        f.write("long")
    # Directories over the limit are not files to rename.
    long_dir = _path_of_length(root, WINDOWS_MAX_PATH_LENGTH + 11, extension=".dir")
    os.mkdir(Utils.long_path(long_dir))
    (root / "short.txt").write_text("short", encoding="utf-8")

    mappings = FilenameMappingDefinition.construct_mappings(
        [{"search_patterns": preset["search_patterns"], "rename_tag": preset["rename_tag"]}]
    )
    renamer = BatchRenamer(
        "long", mappings, [Location(str(root))], test=False, skip_confirm=True,
    )
    begin_batch_job(["long.yaml"], test=False)
    getattr(renamer, preset["function_hint"])()
    job_id = finish_batch_job({}, [], False)

    names = set(os.listdir(root))
    assert {"short.txt", os.path.basename(long_dir)} < names
    (renamed,) = names - {"short.txt", os.path.basename(long_dir)}
    assert renamed.startswith(preset["rename_tag"]) and renamed.endswith(".txt")
    assert (root / renamed).read_text(encoding="utf-8") == "long"
    assert is_long_path(str(root / renamed)) is False

    assert reverse_job(job_id).succeeded == 1
    assert os.path.isfile(Utils.long_path(original))
