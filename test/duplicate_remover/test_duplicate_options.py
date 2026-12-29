"""Choice of the file to keep, name/directory matching, trash and the one-by-one warning."""

import os
import sys
import types

import pytest

from refacdir import duplicate_remover
from refacdir.duplicate_remover import DuplicateRemover


def _write(root, *names, content=b"same"):
    paths = []
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        paths.append(str(path))
    return paths


def _remover(root, **kwargs):
    kwargs.setdefault("skip_confirm", True)
    return DuplicateRemover("unit", [str(root)], use_hash_cache=False, **kwargs)


def _remaining(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


@pytest.fixture
def files_dir(tmp_path):
    # A directory of its own: the autouse fixtures create configs/ in tmp_path.
    root = tmp_path / "files"
    root.mkdir()
    return root


@pytest.fixture
def creation_order(monkeypatch):
    """Make files count as created in the order given."""
    def apply(paths):
        times = {path: index for index, path in enumerate(paths)}
        monkeypatch.setattr(duplicate_remover.os.path, "getctime", times.__getitem__)
    return apply


@pytest.mark.parametrize(
    "older, newer, kept",
    [
        ("a8f3e9b2c4d1.jpg", "holiday.jpg", "holiday.jpg"),
        ("a8f3e9b2c4d1.jpg", "holiday (1).jpg", "holiday (1).jpg"),
        ("a8f3e9b2c4d1 (1).jpg", "a8f3e9b2c4d1.jpg", "a8f3e9b2c4d1.jpg"),
        ("holiday.jpg", "beach.jpg", "holiday.jpg"),
        ("holiday (1).jpg", "holiday.jpg", "holiday.jpg"),
        # A date is not an ID.
        ("report_2024-01-15.pdf", "1.pdf", "report_2024-01-15.pdf"),
        ("IMG_20240115_123456.jpg", "copy.jpg", "IMG_20240115_123456.jpg"),
    ],
)
def test_id_names_lose_before_the_date_is_considered(files_dir, creation_order, older, newer, kept):
    paths = _write(files_dir, older, newer)
    creation_order(paths)
    remover = _remover(files_dir)
    for file_list in (paths, paths[::-1]):
        assert os.path.basename(remover.select_best_duplicate(file_list)) == kept


def test_match_name_keeps_one_file_per_name(files_dir):
    _write(files_dir, "report.pdf", "sub/Report (1).PDF", "other.pdf", "sub/other.pdf", "single.pdf")
    _remover(files_dir, match_name=True).run()
    remaining = _remaining(files_dir)
    assert len(remaining) == 3
    assert "report.pdf" in remaining
    assert "single.pdf" in remaining


def test_match_dir_keeps_one_file_per_directory(files_dir):
    _write(files_dir, "a/x.txt", "a/y.txt", "b/x.txt", "b/y.txt", "c/z.txt")
    _remover(files_dir, match_dir=True).run()
    assert sorted(name.split("/")[0] for name in _remaining(files_dir)) == ["a", "b", "c"]


def test_options_reach_the_remover_from_yaml():
    from refacdir.batch import BatchArgs, BatchJob

    base = {"name": "x", "source_dirs": ["C:/tmp/a"]}
    job = BatchJob(BatchArgs())
    default = job.construct_duplicate_remover(base)
    assert (default.match_dir, default.match_name, default.use_trash) == (False, False, False)
    chosen = job.construct_duplicate_remover(
        {**base, "match_dir": True, "match_name": True, "use_trash": True}
    )
    assert (chosen.match_dir, chosen.match_name, chosen.use_trash) == (True, True, True)


def test_use_trash_does_not_delete(files_dir, monkeypatch):
    _write(files_dir, "report.txt", "report (1).txt")
    trashed = []
    monkeypatch.setitem(sys.modules, "send2trash", types.SimpleNamespace(send2trash=trashed.append))
    _remover(files_dir, use_trash=True).run()
    assert [os.path.basename(p) for p in trashed] == ["report (1).txt"]
    assert len(_remaining(files_dir)) == 2


def test_a_trash_failure_leaves_the_file(files_dir, monkeypatch):
    _write(files_dir, "report.txt", "report (1).txt")

    def fail(_path):
        raise OSError("no trash")

    monkeypatch.setitem(sys.modules, "send2trash", types.SimpleNamespace(send2trash=fail))
    _remover(files_dir, use_trash=True).run()
    assert len(_remaining(files_dir)) == 2


def test_directory_options_do_not_match_a_longer_sibling_name(files_dir):
    keep, delete = _write(files_dir, "old_photos/a.jpg", "old/a.jpg")
    remover = _remover(files_dir, preferred_delete_dirs=["old"], exclude_dirs=["old"])
    assert remover.is_preferred_delete_file(delete)
    assert not remover.is_preferred_delete_file(keep)
    assert remover.is_excluded(delete)
    assert not remover.is_excluded(keep)


def test_overlapping_source_dirs_do_not_make_a_file_its_own_duplicate(files_dir):
    _write(files_dir, "sub/a.txt")
    remover = DuplicateRemover(
        "unit", [str(files_dir), str(files_dir / "sub")], skip_confirm=True, use_hash_cache=False
    )
    assert remover.find_duplicates() is False


def test_review_payload_counts_names_per_file(files_dir):
    _write(files_dir, "report.txt", "report (1).txt", "zz (1).txt")
    remover = _remover(files_dir)
    remover.find_duplicates()
    payload = remover.build_review_payload()
    assert (payload["obvious_count"], payload["non_obvious_count"]) == (1, 1)
    (group,) = payload["groups"]
    assert group["obvious"] is False
    assert [os.path.basename(f) for f in group["different_name_files"]] == ["zz (1).txt"]


@pytest.mark.parametrize("second, warns", [("zz (1).txt", True), ("report (1).txt", False)])
def test_one_by_one_warns_only_about_a_different_filename(files_dir, monkeypatch, second, warns):
    _write(files_dir, "report.txt", second)
    messages = []

    def decline(_app_actions, _title, message, details=None):
        messages.append(message)
        return False

    monkeypatch.setattr(duplicate_remover, "confirm_action", decline)
    remover = _remover(files_dir)
    remover.find_duplicates()
    remover.handle_duplicates(testing=False, skip_confirm=False)
    (message,) = messages
    warning = duplicate_remover._(
        "Warning: the filename differs from the kept file for: {0}"
    ).format(second)
    assert (warning in message) is warns
    assert len(_remaining(files_dir)) == 2


def test_prompt_can_remove_only_matching_filenames(files_dir, monkeypatch):
    _write(files_dir, "report.txt", "report (1).txt", "zz (1).txt")
    question = duplicate_remover._(
        "Remove only the {0} duplicate(s) whose filename matches the kept file?"
    ).format(1)
    monkeypatch.setattr(
        duplicate_remover, "confirm_action",
        lambda _app_actions, _title, message, details=None: message == question,
    )
    _remover(files_dir, skip_confirm=False).run()
    assert _remaining(files_dir) == ["report.txt", "zz (1).txt"]
