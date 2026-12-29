"""
Tests for ``BackupMapping.preview_changes()`` — a read-only summary of what
``backup()`` would do, built from the hash tables ``setup()`` already
collects. Added for the LLM config-chat feature's match/affected-file
preview, but it's a general-purpose addition
to BackupMapping, not LLM-specific itself — these tests exercise it directly,
independent of anything in refacdir/llm/.
"""

import pytest

from refacdir.backup.backup_mapping import BackupMapping
from refacdir.backup.backup_modes import BackupMode


def test_preview_new_source_files_are_to_add_or_update(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "a.txt").write_text("hello", encoding="utf-8")

    mapping = BackupMapping(name="m", source_dir=str(source), target_dir=str(target))
    mapping.setup()

    changes = mapping.preview_changes()
    assert len(changes["to_add_or_update"]) == 1
    assert changes["to_add_or_update"][0].endswith("a.txt")
    assert changes["to_remove_stale"] == []


def test_preview_unchanged_file_is_not_listed(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "a.txt").write_text("hello", encoding="utf-8")
    (target / "a.txt").write_text("hello", encoding="utf-8")

    mapping = BackupMapping(name="m", source_dir=str(source), target_dir=str(target))
    mapping.setup()

    changes = mapping.preview_changes()
    assert changes["to_add_or_update"] == []


def test_preview_changed_content_is_to_add_or_update(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "a.txt").write_text("new content", encoding="utf-8")
    (target / "a.txt").write_text("old content", encoding="utf-8")

    mapping = BackupMapping(name="m", source_dir=str(source), target_dir=str(target))
    mapping.setup()

    changes = mapping.preview_changes()
    assert len(changes["to_add_or_update"]) == 1
    assert changes["to_add_or_update"][0].endswith("a.txt")


def test_preview_stale_target_file_only_flagged_in_mirror_mode(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (target / "stale.txt").write_text("orphaned", encoding="utf-8")

    push_mapping = BackupMapping(
        name="push", source_dir=str(source), target_dir=str(target), mode=BackupMode.PUSH,
    )
    push_mapping.setup()
    assert push_mapping.preview_changes()["to_remove_stale"] == []

    mirror_mapping = BackupMapping(
        name="mirror", source_dir=str(source), target_dir=str(target), mode=BackupMode.MIRROR,
    )
    mirror_mapping.setup()
    stale = mirror_mapping.preview_changes()["to_remove_stale"]
    assert len(stale) == 1
    assert stale[0].endswith("stale.txt")


def test_preview_does_not_touch_disk(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "a.txt").write_text("hello", encoding="utf-8")
    (target / "stale.txt").write_text("orphaned", encoding="utf-8")

    mapping = BackupMapping(
        name="m", source_dir=str(source), target_dir=str(target), mode=BackupMode.MIRROR,
    )
    mapping.setup()
    mapping.preview_changes()

    assert not (target / "a.txt").exists()
    assert (target / "stale.txt").exists()


def _files(directory):
    """{path: content} of the user's files, without the backup's own metadata."""
    return {
        str(p): p.read_text(encoding="utf-8")
        for p in directory.rglob("*")
        if p.is_file() and p.suffix in (".txt", ".doc")
    }


@pytest.mark.parametrize("mode", [BackupMode.PUSH, BackupMode.PUSH_AND_REMOVE, BackupMode.MIRROR])
def test_preview_matches_what_the_backup_does(tmp_path, mode):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "new.txt").write_text("new", encoding="utf-8")
    (source / "changed.txt").write_text("after", encoding="utf-8")
    (source / "same.txt").write_text("same", encoding="utf-8")
    (source / "other.doc").write_text("not backed up", encoding="utf-8")
    (target / "changed.txt").write_text("before", encoding="utf-8")
    (target / "same.txt").write_text("same", encoding="utf-8")
    (target / "stale.txt").write_text("stale", encoding="utf-8")
    (target / "stale.doc").write_text("another file type", encoding="utf-8")

    mapping = BackupMapping(
        name="m", source_dir=str(source), target_dir=str(target), file_types=[".txt"], mode=mode,
    )
    mapping.setup()
    preview = mapping.preview_changes()
    source_before, target_before = _files(source), _files(target)
    mapping.backup(test=False)
    source_after, target_after = _files(source), _files(target)

    assert mapping.failures == []
    changed = {path for path, content in target_after.items() if target_before.get(path) != content}
    assert set(preview["to_add_or_update"]) == changed
    assert set(preview["to_remove_stale"]) == target_before.keys() - target_after.keys()
    assert set(preview["to_remove_from_source"]) == source_before.keys() - source_after.keys()


@pytest.mark.parametrize("mode", [BackupMode.MIRROR, BackupMode.MIRROR_DUPLICATES])
def test_mirror_leaves_other_file_types_in_the_target_alone(tmp_path, mode):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.mkdir()
    (target / "old").mkdir(parents=True)
    (source / "keep.txt").write_text("keep", encoding="utf-8")
    (target / "old" / "stale.txt").write_text("stale", encoding="utf-8")
    (target / "old" / "other.doc").write_text("another file type", encoding="utf-8")

    mapping = BackupMapping(
        name="m", source_dir=str(source), target_dir=str(target), file_types=[".txt"], mode=mode,
    )
    mapping.setup()
    assert mapping.preview_changes()["to_remove_stale"] == [str(target / "old" / "stale.txt")]
    mapping.backup(test=False)

    assert mapping.failures == []
    assert (target / "keep.txt").exists()
    assert not (target / "old" / "stale.txt").exists()
    assert (target / "old" / "other.doc").exists()
