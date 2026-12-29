"""Filename warnings and the matching-filenames button in the duplicate review dialogs."""

import pytest
from PySide6.QtCore import Qt

from refacdir.ui.duplicate_review_dialogs import DuplicateDetailsDialog, DuplicateSummaryDialog

pytestmark = pytest.mark.ui

_GROUP = {
    "keep_file": "/d/report.txt",
    "remove_files": ["/d/report (1).txt", "/d/zz.txt"],
    "different_name_files": ["/d/zz.txt"],
    "obvious": False,
}
_PAYLOAD = {"total_duplicate_files": 2, "obvious_count": 1, "non_obvious_count": 1, "groups": [_GROUP]}


def test_details_dialog_marks_only_files_with_a_different_name(qtbot):
    dialog = DuplicateDetailsDialog(None, [_GROUP], "t")
    qtbot.addWidget(dialog)
    items = [dialog.list_widget.item(i) for i in range(dialog.list_widget.count())]
    marked = [i.data(Qt.UserRole) for i in items if "\u26a0" in i.text()]
    assert marked == ["/d/zz.txt"]
    assert not dialog.name_warning.isHidden()


def test_details_dialog_has_no_warning_when_all_names_match(qtbot):
    group = {**_GROUP, "remove_files": ["/d/report (1).txt"], "different_name_files": [], "obvious": True}
    dialog = DuplicateDetailsDialog(None, [group], "t")
    qtbot.addWidget(dialog)
    assert dialog.name_warning.isHidden()


def test_remove_matching_selects_only_matching_filenames(qtbot):
    dialog = DuplicateSummaryDialog(None, _PAYLOAD)
    qtbot.addWidget(dialog)
    dialog.remove_matching_btn.click()
    assert dialog.result_payload == {"action": "remove_selected", "files": ["/d/report (1).txt"]}
