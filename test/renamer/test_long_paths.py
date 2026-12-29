"""Files whose full path is over the Windows length limit: matching, renaming, reversal."""

import os
import re

import pytest

from lib.utils import Utils, WINDOWS_MAX_PATH_LENGTH
from refacdir import search_funcs
from refacdir.batch import BatchArgs, BatchJob
from refacdir.batch_job_history import begin_batch_job, finish_batch_job, reverse_job
from refacdir.duplicate_remover import DuplicateRemover
from refacdir.file_renamer import FileRenamer, hashed_name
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


def test_unfixable_path_is_not_matched_but_named_in_a_warning(root, monkeypatch):
    warnings = []
    monkeypatch.setattr(search_funcs.logger, "warning", warnings.append)
    path = os.path.join(str(root), *["d" * 50] * 5, "a" * 100 + ".txt")
    assert is_long_path(path) is False
    assert len(warnings) == 1
    assert path in warnings[0]


def test_a_path_that_renaming_fixes_gives_no_warning(root, monkeypatch):
    warnings = []
    monkeypatch.setattr(search_funcs.logger, "warning", warnings.append)
    assert is_long_path(_path_of_length(root, WINDOWS_MAX_PATH_LENGTH + 1)) is True
    assert warnings == []


_LONG_NAME = "Rechnung_Mueller_Januar_" + "x" * 150 + ".pdf"


def test_hashed_name_keeps_the_start_and_ends_in_the_hash():
    assert re.fullmatch(r"Rechnung_Mueller_Januar_[0-9a-f]{10}\.pdf", hashed_name(_LONG_NAME))


def test_hashed_name_depends_on_the_whole_name_but_not_on_a_download_index():
    assert hashed_name(_LONG_NAME) != hashed_name(_LONG_NAME.replace(".pdf", "y.pdf"))
    assert hashed_name(_LONG_NAME) == hashed_name(_LONG_NAME.replace(".pdf", " (2).pdf"))


def test_hashed_name_leaves_its_own_result_alone():
    name = hashed_name(_LONG_NAME)
    assert hashed_name(name) == name
    indexed = name.replace(".pdf", " (1).pdf")
    assert hashed_name(indexed) == indexed


@pytest.mark.parametrize("stem", ["x" * 200, "\U0001F600" * 100, "a b " * 50, "-" * 200])
@pytest.mark.parametrize("prefix", ["", "long_"])
def test_hashed_name_leaves_room_for_an_index(stem, prefix):
    name = hashed_name(stem + ".txt", prefix)
    assert name.startswith(prefix)
    assert Utils.path_length(name) + len(" (99)") <= search_funcs.RENAMED_STEM_LENGTH + len(".txt")


def test_second_download_gets_the_same_name_with_an_index(root):
    renamer = FileRenamer(str(root), test=False)
    expected = hashed_name(_LONG_NAME)
    # Longer than the limit is not needed here: the function applies to any match.
    source = root / _LONG_NAME
    for content in ("same", "same"):
        with open(Utils.long_path(str(source)), "w", encoding="utf-8") as f:
            f.write(content)
        renamer.rename_by_name_hash("Rechnung_Mueller_Januar_x", "")

    indexed = expected.replace(".pdf", " (1).pdf")
    assert sorted(os.listdir(root)) == sorted([expected, indexed])

    DuplicateRemover("d", [str(root)], skip_confirm=True, use_hash_cache=False, match_name=True).run()
    assert os.listdir(root) == [expected]


def test_a_taken_name_is_never_overwritten(root):
    expected = hashed_name(_LONG_NAME)
    (root / expected).write_text("first", encoding="utf-8")
    with open(Utils.long_path(str(root / _LONG_NAME)), "w", encoding="utf-8") as f:
        f.write("second")
    FileRenamer(str(root), test=False).rename_by_name_hash("Rechnung_Mueller_Januar_x", "")
    assert (root / expected).read_text(encoding="utf-8") == "first"
    assert (root / expected.replace(".pdf", " (1).pdf")).read_text(encoding="utf-8") == "second"


def test_a_test_run_renames_nothing(root):
    with open(Utils.long_path(str(root / _LONG_NAME)), "w", encoding="utf-8") as f:
        f.write("x")
    FileRenamer(str(root), test=True).rename_by_name_hash("Rechnung_Mueller_Januar_x", "")
    assert os.listdir(root) == [_LONG_NAME]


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

    # As in a config: the preset has no rename_tag.
    renamer, function = BatchJob(BatchArgs()).construct_batch_renamer({
        "name": "long",
        "function": preset["function_hint"],
        "mappings": [{"search_patterns": preset["search_patterns"]}],
        "locations": [str(root)],
        "test": False,
        "skip_confirm": True,
    })
    begin_batch_job(["long.yaml"], test=False)
    getattr(renamer, function)()
    job_id = finish_batch_job({}, [], False)

    names = set(os.listdir(root))
    assert {"short.txt", os.path.basename(long_dir)} < names
    (renamed,) = names - {"short.txt", os.path.basename(long_dir)}
    assert renamed == hashed_name(os.path.basename(original))
    assert (root / renamed).read_text(encoding="utf-8") == "long"
    assert is_long_path(str(root / renamed)) is False

    assert reverse_job(job_id).succeeded == 1
    assert os.path.isfile(Utils.long_path(original))
