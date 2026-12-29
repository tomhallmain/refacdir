from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)
from PySide6.QtCore import Qt

from lib.multi_display import SmartDialog
from lib.translations import _


class DuplicateDetailsDialog(SmartDialog):
    """Detailed duplicate selection dialog."""

    def __init__(self, parent, groups: list[dict], title: str):
        super().__init__(
            parent=parent,
            position_parent=parent,
            title=title,
            geometry="980x680",
            center=True,
        )
        self.setModal(True)
        self._selected_files = []
        self._groups = groups
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        self.info = QLabel(_("Uncheck any files you do not want to remove."))
        self.info.setWordWrap(True)
        layout.addWidget(self.info)

        different_count = sum(len(g.get("different_name_files", [])) for g in self._groups)
        self.name_warning = QLabel(
            _("Warning: {0} file(s) marked below have a different filename than the file kept.").format(different_count)
        )
        self.name_warning.setWordWrap(True)
        self.name_warning.setVisible(different_count > 0)
        layout.addWidget(self.name_warning)

        self.list_widget = QListWidget()
        for group_idx, group in enumerate(self._groups, start=1):
            keep_file = group.get("keep_file", "")
            obvious = group.get("obvious", False)
            if obvious:
                header_text = _("[Group {0}] Keep: {1} | Obvious: Yes").format(group_idx, keep_file)
            else:
                header_text = _("[Group {0}] Keep: {1} | Obvious: No").format(group_idx, keep_file)
            header = QListWidgetItem(header_text)
            header.setFlags(Qt.NoItemFlags)
            self.list_widget.addItem(header)
            different_name_files = set(group.get("different_name_files", []))
            for file_path in group.get("remove_files", []):
                if file_path in different_name_files:
                    item_text = _("  ⚠ different filename: remove -> {0}").format(file_path)
                else:
                    item_text = _("  remove -> {0}").format(file_path)
                item = QListWidgetItem(item_text)
                item.setData(Qt.UserRole, file_path)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked)
                self.list_widget.addItem(item)
        layout.addWidget(self.list_widget, 1)

        button_row = QHBoxLayout()
        self.select_all_btn = QPushButton(_("Select All"))
        self.select_all_btn.clicked.connect(lambda: self._set_all_checks(Qt.Checked))
        button_row.addWidget(self.select_all_btn)
        self.select_none_btn = QPushButton(_("Select None"))
        self.select_none_btn.clicked.connect(lambda: self._set_all_checks(Qt.Unchecked))
        button_row.addWidget(self.select_none_btn)
        button_row.addStretch()
        layout.addLayout(button_row)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _set_all_checks(self, state: Qt.CheckState):
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            file_path = item.data(Qt.UserRole)
            if file_path:
                item.setCheckState(state)

    def _on_accept(self):
        selected = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            file_path = item.data(Qt.UserRole)
            if file_path and item.checkState() == Qt.Checked:
                selected.append(file_path)
        self._selected_files = selected
        self.accept()

    def selected_files(self) -> list[str]:
        return self._selected_files


class DuplicateSummaryDialog(SmartDialog):
    """Summary-first duplicate confirmation dialog."""

    def __init__(self, parent, payload: dict):
        super().__init__(
            parent=parent,
            position_parent=parent,
            title=_("Duplicate Removal Review"),
            geometry="760x360",
            center=True,
        )
        self.setModal(True)
        self.payload = payload
        self.result_payload = {"action": "cancel", "files": []}
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        total = self.payload.get("total_duplicate_files", 0)
        obvious = self.payload.get("obvious_count", 0)
        non_obvious = self.payload.get("non_obvious_count", 0)

        if total == 0:
            message = _("No duplicates found.")
        elif non_obvious == 0:
            message = _(
                "Do you want to remove all ({0}) duplicate files?\n"
                "All duplicates appear to be valid."
            ).format(total)
        else:
            message = _(
                "Found {0} duplicate files.\n"
                "- {1} are index-obvious duplicates.\n"
                "- {2} are non-obvious by filename."
            ).format(total, obvious, non_obvious)

        label = QLabel(message)
        label.setWordWrap(True)
        layout.addWidget(label)

        button_row = QHBoxLayout()
        remove_all_btn = QPushButton(_("Remove All ({0})").format(total))
        remove_all_btn.clicked.connect(self._on_remove_all)
        button_row.addWidget(remove_all_btn)

        if obvious > 0 and non_obvious > 0:
            self.remove_matching_btn = QPushButton(_("Remove Matching Filenames Only ({0})").format(obvious))
            self.remove_matching_btn.clicked.connect(self._on_remove_matching)
            button_row.addWidget(self.remove_matching_btn)

        review_all_btn = QPushButton(_("Review All ({0})").format(total))
        review_all_btn.clicked.connect(self._on_review_all)
        button_row.addWidget(review_all_btn)

        if non_obvious > 0:
            review_non_obvious_btn = QPushButton(_("Review Non-Obvious ({0})").format(non_obvious))
            review_non_obvious_btn.clicked.connect(self._on_review_non_obvious)
            button_row.addWidget(review_non_obvious_btn)

        button_row.addStretch()
        layout.addLayout(button_row)

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _all_removals(self) -> list[str]:
        files = []
        for group in self.payload.get("groups", []):
            files.extend(group.get("remove_files", []))
        return files

    def _on_remove_all(self):
        self.result_payload = {"action": "remove_all", "files": self._all_removals()}
        self.accept()

    def _on_remove_matching(self):
        files = []
        for group in self.payload.get("groups", []):
            different = set(group.get("different_name_files", []))
            files.extend(f for f in group.get("remove_files", []) if f not in different)
        self.result_payload = {"action": "remove_selected", "files": files}
        self.accept()

    def _on_review_all(self):
        groups = self.payload.get("groups", [])
        dlg = DuplicateDetailsDialog(self, groups, _("Review All Duplicate Files"))
        if dlg.exec() == QDialog.Accepted:
            self.result_payload = {"action": "remove_selected", "files": dlg.selected_files()}
            self.accept()

    def _on_review_non_obvious(self):
        groups = [
            {**g, "remove_files": g.get("different_name_files", [])}
            for g in self.payload.get("groups", []) if not g.get("obvious", False)
        ]
        dlg = DuplicateDetailsDialog(self, groups, _("Review Non-Obvious Duplicate Files"))
        if dlg.exec() == QDialog.Accepted:
            self.result_payload = {"action": "remove_selected", "files": dlg.selected_files()}
            self.accept()


def run_duplicate_review_dialog(parent, payload: dict) -> dict:
    dlg = DuplicateSummaryDialog(parent, payload)
    if dlg.exec() == QDialog.Accepted:
        return dlg.result_payload
    return {"action": "cancel", "files": []}
