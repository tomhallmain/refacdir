"""
Tests for refacdir/llm/safety.py — forcing every LLM-drafted action into its
safest dry-run/confirmation state.
"""

import pytest

from refacdir.batch import ActionType
from refacdir.llm.config_schema import supported_action_types
from refacdir.llm.safety import apply_safety_defaults


@pytest.mark.parametrize(
    "action_type",
    [
        ActionType.RENAMER, ActionType.BACKUP, ActionType.DIRECTORY_FLATTENER,
        ActionType.NAMED_SUBDIR_COLLECTOR, ActionType.ARCHIVE_EXTRACTOR,
        ActionType.TRASH_REMOVER,
    ],
)
def test_forces_test_true_regardless_of_draft_value(action_type):
    result = apply_safety_defaults(action_type, {"name": "x", "test": False})
    assert result["test"] is True


@pytest.mark.parametrize(
    "action_type",
    [
        ActionType.RENAMER, ActionType.BACKUP, ActionType.DIRECTORY_FLATTENER,
        ActionType.NAMED_SUBDIR_COLLECTOR, ActionType.ARCHIVE_EXTRACTOR,
        ActionType.TRASH_REMOVER,
    ],
)
def test_forces_test_true_when_absent_from_draft(action_type):
    result = apply_safety_defaults(action_type, {"name": "x"})
    assert result["test"] is True


def test_duplicate_remover_forces_dry_run_and_confirmation():
    result = apply_safety_defaults(
        ActionType.DUPLICATE_REMOVER, {"name": "x", "skip_confirm": True, "test": False}
    )
    assert result["skip_confirm"] is False
    assert result["test"] is True


def test_trash_remover_forces_dry_run_and_confirmation():
    result = apply_safety_defaults(
        ActionType.TRASH_REMOVER, {"name": "x", "skip_confirm": True, "test": False}
    )
    assert result["skip_confirm"] is False
    assert result["test"] is True


def test_directory_observer_is_returned_unchanged():
    original = {"name": "x", "extra_dirs": ["/some/path"]}
    result = apply_safety_defaults(ActionType.DIRECTORY_OBSERVER, original)
    assert result == original


def test_returns_a_copy_not_the_original_dict():
    original = {"name": "x"}
    result = apply_safety_defaults(ActionType.RENAMER, original)
    assert result is not original
    assert "test" not in original


def test_raises_for_image_categorizer():
    with pytest.raises(ValueError):
        apply_safety_defaults(ActionType.IMAGE_CATEGORIZER, {"name": "x"})


def test_every_draftable_action_type_that_changes_files_is_forced_to_a_dry_run():
    """Catches an action type opened to drafting without an entry in the safety defaults."""
    for action_type in supported_action_types():
        if action_type != ActionType.DIRECTORY_OBSERVER:  # Only reports.
            assert apply_safety_defaults(action_type, {"test": False})["test"] is True, action_type
