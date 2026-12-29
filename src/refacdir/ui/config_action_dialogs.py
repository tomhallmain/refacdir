import copy
import os
import yaml

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from refacdir.batch import ActionType
from refacdir.batch_renamer import BatchRenamer
from lib.multi_display import SmartDialog
from refacdir.llm.config_schema import supported_action_types
from refacdir.trash_remover import protected_directory_reason
from lib.translations import localized_str
from lib.translations import _
from lib.utils import Utils
from .llm_config_chat_dialog import LLMConfigChatDialog
from .renamer_rule_suggester_dialog import RenamerRuleSuggesterDialog


def _default_action_dict(action_type: ActionType) -> dict:
    return {
        "type": action_type.value,
        "mappings": [],
    }


class MappingPropertyRow(QWidget):
    """Row widget for generic mapping key/value editing."""

    def __init__(
        self,
        allowed_keys: list[str],
        key: str = "",
        value=None,
        parent=None,
        plain_value: bool = False,
    ):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.key_combo = QComboBox()
        self.key_combo.setEditable(True)
        self.key_combo.addItems(allowed_keys)
        if key:
            self.key_combo.setCurrentText(key)
        layout.addWidget(self.key_combo, 2)

        self.value_edit = QLineEdit()
        self._plain_value = plain_value
        if value is not None:
            if plain_value:
                self.value_edit.setText(str(value))
            else:
                dumped = yaml.safe_dump(value, sort_keys=False, allow_unicode=True).strip()
                self.value_edit.setText(dumped)
        layout.addWidget(self.value_edit, 5)

        self.remove_btn = QPushButton(_("Remove"))
        layout.addWidget(self.remove_btn)

    def key(self) -> str:
        return self.key_combo.currentText().strip()

    def value(self):
        text = self.value_edit.text().strip()
        if text == "":
            return ""
        if self._plain_value:
            return text
        try:
            return yaml.safe_load(text)
        except Exception:
            return text


class BaseActionDialog(SmartDialog):
    """Shared action editor with mapping list + mapping detail panel."""

    def __init__(self, parent, action_type: ActionType, action_data: dict | None = None):
        super().__init__(
            parent=parent,
            position_parent=parent,
            title=f"Edit {action_type.value} Action",
            geometry="980x700",
            center=True,
        )
        self.setModal(True)
        self._action_type = action_type
        self._result = None
        self._selected_mapping_index = None
        self._mapping_property_rows: list[MappingPropertyRow] = []
        self._ai_draft_dialog = None

        data = copy.deepcopy(action_data) if action_data else _default_action_dict(action_type)
        data["type"] = action_type.value
        self._mappings = data.get("mappings", [])

        self._build_ui()
        self._refresh_mapping_list()

    def hint_text(self) -> str:
        return _("Edit mappings using the list and details panel.")

    def property_key_options(self) -> list[str]:
        # TODO: Derive these options from centralized schemas tied to BatchJob
        # construct_* methods so UI keys stay synchronized with backend fields.
        return []

    def default_mapping(self) -> dict:
        return {"name": f"{self._action_type.value.lower()} mapping"}

    def mapping_summary(self, mapping: dict) -> str:
        name = mapping.get("name", _("(unnamed)"))
        return _("{0} ({1} key(s))").format(name, len(mapping.keys()))

    def _build_ui(self):
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.type_combo = QComboBox()
        self.type_combo.addItem(self._action_type.value)
        self.type_combo.setEnabled(False)
        form.addRow(_("Action Type"), self.type_combo)

        self.hint_label = QLabel(self.hint_text())
        self.hint_label.setWordWrap(True)
        form.addRow(_("Notes"), self.hint_label)
        layout.addLayout(form)

        body_layout = QHBoxLayout()

        left_group = QGroupBox(_("Mappings"))
        left_layout = QVBoxLayout(left_group)
        self.mapping_list = QListWidget()
        self.mapping_list.currentRowChanged.connect(self._on_mapping_selected)
        left_layout.addWidget(self.mapping_list)

        map_btns = QHBoxLayout()
        self.add_mapping_btn = QPushButton(_("Add"))
        self.add_mapping_btn.clicked.connect(self._on_add_mapping)
        map_btns.addWidget(self.add_mapping_btn)
        self.remove_mapping_btn = QPushButton(_("Remove"))
        self.remove_mapping_btn.clicked.connect(self._on_remove_mapping)
        map_btns.addWidget(self.remove_mapping_btn)
        self.ai_draft_btn = QPushButton(_("Draft with AI..."))
        self.ai_draft_btn.clicked.connect(self._open_ai_draft_dialog)
        if self._action_type not in supported_action_types():
            self.ai_draft_btn.setEnabled(False)
            self.ai_draft_btn.setToolTip(
                _("{0} actions aren't supported by the AI drafting feature yet.")
                .format(self._action_type.value)
            )
        map_btns.addWidget(self.ai_draft_btn)
        left_layout.addLayout(map_btns)
        body_layout.addWidget(left_group, 2)

        right_group = QGroupBox(_("Mapping Details"))
        right_layout = QVBoxLayout(right_group)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll_content = QWidget()
        self.scroll.setWidget(self.scroll_content)
        self.detail_layout = QVBoxLayout(self.scroll_content)
        right_layout.addWidget(self.scroll, 1)
        body_layout.addWidget(right_group, 5)

        layout.addLayout(body_layout, 1)

        self._build_mapping_detail_widgets()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _build_mapping_detail_widgets(self):
        self.detail_form = QFormLayout()
        self.name_edit = QLineEdit()
        self.detail_form.addRow(_("Name"), self.name_edit)
        self.detail_layout.addLayout(self.detail_form)

        props_group = QGroupBox(_("Properties"))
        props_layout = QVBoxLayout(props_group)
        self.props_container = QWidget()
        self.props_container_layout = QVBoxLayout(self.props_container)
        self.props_container_layout.setContentsMargins(0, 0, 0, 0)
        props_layout.addWidget(self.props_container)

        add_prop_btn = QPushButton(_("Add Property"))
        add_prop_btn.clicked.connect(self._on_add_property_row)
        props_layout.addWidget(add_prop_btn)
        self.detail_layout.addWidget(props_group)

        detail_buttons = QHBoxLayout()
        self.save_mapping_btn = QPushButton(_("Save Mapping"))
        self.save_mapping_btn.clicked.connect(self._on_save_mapping)
        detail_buttons.addWidget(self.save_mapping_btn)
        detail_buttons.addStretch()
        self.detail_layout.addLayout(detail_buttons)
        self.detail_layout.addStretch()

    def _clear_property_rows(self):
        for row in self._mapping_property_rows:
            row.setParent(None)
            row.deleteLater()
        self._mapping_property_rows = []

    def _on_add_property_row(self, key: str = "", value=None, plain_value: bool = False):
        row = MappingPropertyRow(
            self.property_key_options(),
            key=key,
            value=value,
            parent=self.props_container,
            plain_value=plain_value,
        )
        row.remove_btn.clicked.connect(lambda: self._remove_property_row(row))
        self.props_container_layout.addWidget(row)
        self._mapping_property_rows.append(row)

    def _remove_property_row(self, row: MappingPropertyRow):
        if row in self._mapping_property_rows:
            self._mapping_property_rows.remove(row)
        row.setParent(None)
        row.deleteLater()

    def _refresh_mapping_list(self):
        # Capture the desired index before the clear()/addItem() rebuild below:
        # both can drive the list's currentRow through transient states (e.g.
        # -1 on clear, 0 on the first re-added item), each of which fires
        # currentRowChanged -> _on_mapping_selected and would otherwise
        # clobber self._selected_mapping_index before we get to use it.
        desired_index = self._selected_mapping_index
        self.mapping_list.blockSignals(True)
        self.mapping_list.clear()
        for mapping in self._mappings:
            self.mapping_list.addItem(self.mapping_summary(mapping))
        self.mapping_list.blockSignals(False)
        if self._mappings:
            row = 0 if desired_index is None else min(desired_index, len(self._mappings) - 1)
            self._selected_mapping_index = row
            self.mapping_list.setCurrentRow(row)
        else:
            self._selected_mapping_index = None
            self.name_edit.clear()
            self._clear_property_rows()

    def _on_mapping_selected(self, row: int):
        if row < 0 or row >= len(self._mappings):
            self._selected_mapping_index = None
            return
        self._selected_mapping_index = row
        self._load_mapping_to_editor(self._mappings[row])

    def _load_mapping_to_editor(self, mapping: dict):
        self.name_edit.setText(str(mapping.get("name", "")))
        self._clear_property_rows()
        for key, value in mapping.items():
            if key == "name":
                continue
            self._on_add_property_row(key=key, value=value)

    def _build_mapping_from_editor(self) -> dict:
        mapping = {"name": self.name_edit.text().strip()}
        if mapping["name"] == "":
            raise ValueError(_("Mapping name is required."))

        for row in self._mapping_property_rows:
            key = row.key()
            if key == "":
                continue
            mapping[key] = row.value()
        return mapping

    def _on_save_mapping(self):
        if self._selected_mapping_index is None:
            QMessageBox.information(self, _("Select Mapping"), _("Choose a mapping to save."))
            return
        try:
            updated = self._build_mapping_from_editor()
            self._mappings[self._selected_mapping_index] = updated
            self._refresh_mapping_list()
            self.mapping_list.setCurrentRow(self._selected_mapping_index)
        except Exception as exc:
            QMessageBox.warning(self, _("Invalid Mapping"), str(exc))

    def _on_add_mapping(self):
        self._mappings.append(self.default_mapping())
        self._selected_mapping_index = len(self._mappings) - 1
        self._refresh_mapping_list()
        self.mapping_list.setCurrentRow(self._selected_mapping_index)

    def _on_remove_mapping(self):
        row = self.mapping_list.currentRow()
        if row < 0 or row >= len(self._mappings):
            return
        del self._mappings[row]
        self._selected_mapping_index = None
        self._refresh_mapping_list()

    def _open_ai_draft_dialog(self):
        """
        Open the (non-modal, apply-without-closing) AI drafting dialog for
        this action's type. Kept alive as an instance attribute (same pattern as
        RenamerActionDialog._suggester_dialog) so a background draft can
        still find it and emit into it even if the user has moved focus
        elsewhere in this dialog.
        """
        if self._ai_draft_dialog is None:
            self._ai_draft_dialog = LLMConfigChatDialog(parent=self, action_type=self._action_type)
            self._ai_draft_dialog.action_drafted.connect(self._apply_ai_drafted_action)
        self._ai_draft_dialog.show()
        self._ai_draft_dialog.raise_()
        self._ai_draft_dialog.activateWindow()

    def _apply_ai_drafted_action(self, action_dict: dict):
        """
        Add an AI-drafted action dict as a new mapping — only ever runs in
        response to the user explicitly clicking Apply in
        ``LLMConfigChatDialog``, never automatically. The dict already
        matches this action type's mapping shape (name/function/mappings/
        locations for RENAMER, name/backup_mappings for BACKUP, etc. — it was
        validated by the same ``BatchJob.construct_*`` method a real batch
        run uses, see refacdir/llm/validation.py), so it's inserted as-is,
        the same as a manually-built mapping would be.
        """
        self._mappings.append(action_dict)
        self._selected_mapping_index = len(self._mappings) - 1
        self._refresh_mapping_list()
        self.mapping_list.setCurrentRow(self._selected_mapping_index)

    def _validate_unique_mapping_names(self):
        names = []
        for mapping in self._mappings:
            name = str(mapping.get("name", "")).strip()
            if not name:
                raise ValueError(_("All mappings must have a name."))
            names.append(name)
        if len(set(names)) != len(names):
            raise ValueError(_("Mapping names must be unique within the action."))

    def _on_accept(self):
        try:
            if self._selected_mapping_index is not None:
                # Persist any unsaved detail edits for currently selected mapping.
                self._mappings[self._selected_mapping_index] = self._build_mapping_from_editor()
            self._validate_unique_mapping_names()
            self._result = {
                "type": self._action_type.value,
                "mappings": self._mappings,
            }
            self.accept()
        except Exception as exc:
            self.hint_label.setText(_("Validation failed: {0}").format(exc))
            self.hint_label.setStyleSheet("color: #f44336;")

    def result_action(self) -> dict | None:
        return self._result


class BackupActionDialog(BaseActionDialog):
    def hint_text(self) -> str:
        return _("Backup mappings may include backup_mappings list and options.")

    def property_key_options(self) -> list[str]:
        # TODO: Sync this list with BatchJob.construct_backup schema metadata.
        return [
            "warn_duplicates",
            "overwrite",
            "test",
            "skip_confirm",
            "backup_mappings",
        ]


class RenamerActionDialog(BaseActionDialog):
    """Structured renamer mapping editor with nested rename rules."""

    def hint_text(self) -> str:
        return _("Each mapping defines function, locations, rename rules, and optional flags.")

    def default_mapping(self) -> dict:
        return {
            "name": _("New renamer mapping"),
            "function": "rename_by_ctime",
            "locations": [{"root": "{{USER_HOME}}\\Downloads"}],
            "mappings": [],
            "recursive": True,
            "make_dirs": True,
            "find_unused_filenames": False,
        }

    def mapping_summary(self, mapping: dict) -> str:
        name = mapping.get("name", "(unnamed)")
        rules = len(mapping.get("mappings", []))
        locations = len(mapping.get("locations", []))
        status = "" if mapping.get("will_run", True) else " [disabled]"
        return f"{name}{status} ({rules} rule(s), {locations} location(s))"

    def _build_mapping_detail_widgets(self):
        self.detail_form = QFormLayout()
        self.name_edit = QLineEdit()
        self.detail_form.addRow(_("Name"), self.name_edit)

        self.function_combo = QComboBox()
        self.function_combo.setEditable(True)
        self.function_combo.addItems(["rename_by_ctime", "rename_by_mtime", "rename_by_name_hash", "move_files"])
        self.detail_form.addRow(_("Function"), self.function_combo)
        self.detail_layout.addLayout(self.detail_form)

        options_group = QGroupBox(_("Options"))
        options_layout = QGridLayout(options_group)
        self.recursive_check = QCheckBox("recursive")
        self.will_run_check = QCheckBox("will_run")
        self.test_check = QCheckBox("test")
        self.skip_confirm_check = QCheckBox("skip_confirm")
        self.make_dirs_check = QCheckBox("make_dirs")
        self.find_unused_check = QCheckBox("find_unused_filenames")
        options_layout.addWidget(self.recursive_check, 0, 0)
        options_layout.addWidget(self.will_run_check, 0, 1)
        options_layout.addWidget(self.test_check, 1, 0)
        options_layout.addWidget(self.skip_confirm_check, 1, 1)
        options_layout.addWidget(self.make_dirs_check, 2, 0)
        options_layout.addWidget(self.find_unused_check, 2, 1)
        self.detail_layout.addWidget(options_group)

        locations_group = QGroupBox(_("Locations (one root path per line)"))
        locations_layout = QVBoxLayout(locations_group)
        self.locations_editor = QTextEdit()
        self.locations_editor.setMinimumHeight(110)
        locations_layout.addWidget(self.locations_editor)
        self.detail_layout.addWidget(locations_group)

        rules_group = QGroupBox(_("Rename Rules"))
        rules_layout = QVBoxLayout(rules_group)
        self.rules_list = QListWidget()
        self.rules_list.currentRowChanged.connect(self._on_rule_selected)
        rules_layout.addWidget(self.rules_list)

        rule_btn_row = QHBoxLayout()
        self.upsert_rule_btn = QPushButton(_("Add / Update Rule"))
        self.upsert_rule_btn.clicked.connect(self._on_upsert_rule)
        rule_btn_row.addWidget(self.upsert_rule_btn)
        self.remove_rule_btn = QPushButton(_("Remove Rule"))
        self.remove_rule_btn.clicked.connect(self._on_remove_rule)
        rule_btn_row.addWidget(self.remove_rule_btn)
        self.new_rule_btn = QPushButton(_("New Rule Draft"))
        self.new_rule_btn.clicked.connect(self._on_new_rule_draft)
        rule_btn_row.addWidget(self.new_rule_btn)
        self.suggest_rules_btn = QPushButton(_("Suggest Rules..."))
        self.suggest_rules_btn.clicked.connect(self._open_rule_suggester)
        rule_btn_row.addWidget(self.suggest_rules_btn)
        rules_layout.addLayout(rule_btn_row)

        rule_editor_form = QFormLayout()
        self.rule_search_edit = QLineEdit()
        self.rule_search_edit.setPlaceholderText(_("pattern or comma-separated patterns"))
        rule_editor_form.addRow("search_patterns", self.rule_search_edit)
        self.rule_exclude_edit = QTextEdit()
        self.rule_exclude_edit.setPlaceholderText(_("optional; one glob per line"))
        self.rule_exclude_edit.setMinimumHeight(70)
        rule_editor_form.addRow("exclude_patterns", self.rule_exclude_edit)
        self.rule_chain_check = QCheckBox(
            _('also match OS/browser duplicate-download copies, e.g. "name (1).ext"')
        )
        rule_editor_form.addRow("chain_parenthetical_indices", self.rule_chain_check)
        self.rule_tag_edit = QLineEdit()
        self.rule_tag_edit.setPlaceholderText("rename_tag")
        rule_editor_form.addRow("rename_tag", self.rule_tag_edit)
        rules_layout.addLayout(rule_editor_form)

        self.detail_layout.addWidget(rules_group, 1)

        detail_buttons = QHBoxLayout()
        self.save_mapping_btn = QPushButton(_("Save Mapping"))
        self.save_mapping_btn.clicked.connect(self._on_save_mapping)
        detail_buttons.addWidget(self.save_mapping_btn)
        detail_buttons.addStretch()
        self.detail_layout.addLayout(detail_buttons)

        self._rules: list[dict] = []
        self._selected_rule_index = None
        self._suggester_dialog = None
        self._loaded_mapping_keys = set()

    def _load_mapping_to_editor(self, mapping: dict):
        self._loaded_mapping_keys = set(mapping.keys())
        self.name_edit.setText(str(mapping.get("name", "")))
        self.function_combo.setCurrentText(str(mapping.get("function", "rename_by_ctime")))

        self.recursive_check.setChecked(bool(mapping.get("recursive", True)))
        self.will_run_check.setChecked(bool(mapping.get("will_run", True)))
        self.test_check.setChecked(bool(mapping.get("test", False)))
        self.skip_confirm_check.setChecked(bool(mapping.get("skip_confirm", False)))
        self.make_dirs_check.setChecked(bool(mapping.get("make_dirs", True)))
        self.find_unused_check.setChecked(bool(mapping.get("find_unused_filenames", False)))

        roots = []
        for location in mapping.get("locations", []):
            if isinstance(location, dict) and "root" in location:
                roots.append(str(location["root"]))
            elif isinstance(location, str):
                roots.append(location)
        self.locations_editor.setPlainText("\n".join(roots))

        self._rules = copy.deepcopy(mapping.get("mappings", []))
        self._refresh_rules_list()

    def _build_mapping_from_editor(self) -> dict:
        name = self.name_edit.text().strip()
        if not name:
            raise ValueError(_("Mapping name is required."))

        locations = []
        for line in self.locations_editor.toPlainText().splitlines():
            root = line.strip()
            if root:
                locations.append({"root": root})

        if not locations:
            raise ValueError(_("At least one location root is required."))

        if self._selected_rule_index is not None and 0 <= self._selected_rule_index < len(self._rules):
            # Persist active rule edits if user changed fields but forgot save.
            self._rules[self._selected_rule_index] = self._build_rule_from_editor()

        if not self._rules:
            raise ValueError(_("At least one rename rule is required."))

        mapping = {
            "name": name,
            "function": self.function_combo.currentText().strip() or "rename_by_ctime",
            "mappings": self._rules,
            "locations": locations,
            "recursive": self.recursive_check.isChecked(),
            "make_dirs": self.make_dirs_check.isChecked(),
            "find_unused_filenames": self.find_unused_check.isChecked(),
        }

        # Preserve global behavior for test/skip_confirm when unset.
        # If key existed in loaded mapping, keep explicit value.
        # Otherwise, only write when checked True (explicit override).
        will_run_checked = self.will_run_check.isChecked()
        test_checked = self.test_check.isChecked()
        skip_checked = self.skip_confirm_check.isChecked()

        if "will_run" in self._loaded_mapping_keys or not will_run_checked:
            mapping["will_run"] = will_run_checked
        if "test" in self._loaded_mapping_keys or test_checked:
            mapping["test"] = test_checked
        if "skip_confirm" in self._loaded_mapping_keys or skip_checked:
            mapping["skip_confirm"] = skip_checked

        return mapping

    def _refresh_rules_list(self):
        self.rules_list.clear()
        for idx, rule in enumerate(self._rules):
            patterns = rule.get("search_patterns", "")
            if isinstance(patterns, list):
                pattern_preview = _("{0} pattern(s)").format(len(patterns))
            else:
                pattern_preview = str(patterns)[:35]
            tag = str(rule.get("rename_tag", "")) or _("(auto per-pattern)")
            excludes = rule.get("exclude_patterns", [])
            if isinstance(excludes, str):
                excludes = [excludes]
            annotations = []
            if excludes:
                annotations.append(_("{0} exclude(s)").format(len(excludes)))
            if rule.get("chain_parenthetical_indices"):
                annotations.append(_("chained"))
            label = f"{idx + 1}. {tag} <- {pattern_preview}"
            if annotations:
                label += ", " + ", ".join(annotations)
            self.rules_list.addItem(label)
        if self._rules:
            row = 0 if self._selected_rule_index is None else min(self._selected_rule_index, len(self._rules) - 1)
            self.rules_list.setCurrentRow(row)
        else:
            self._selected_rule_index = None
            self.rule_search_edit.clear()
            self.rule_tag_edit.clear()
            self.rule_exclude_edit.clear()
            self.rule_chain_check.setChecked(False)

    def _on_rule_selected(self, row: int):
        if row < 0 or row >= len(self._rules):
            self._selected_rule_index = None
            return
        self._selected_rule_index = row
        rule = self._rules[row]
        patterns = rule.get("search_patterns", "")
        if isinstance(patterns, list):
            self.rule_search_edit.setText(", ".join(str(p) for p in patterns))
        else:
            self.rule_search_edit.setText(str(patterns))
        self.rule_tag_edit.setText(str(rule.get("rename_tag", "")))
        excludes = rule.get("exclude_patterns", "")
        if isinstance(excludes, list):
            self.rule_exclude_edit.setPlainText("\n".join(str(p) for p in excludes))
        elif excludes:
            self.rule_exclude_edit.setPlainText(str(excludes))
        else:
            self.rule_exclude_edit.clear()
        self.rule_chain_check.setChecked(bool(rule.get("chain_parenthetical_indices", False)))

    def _on_new_rule_draft(self):
        self._selected_rule_index = None
        self.rules_list.clearSelection()
        self.rule_search_edit.clear()
        self.rule_tag_edit.clear()
        self.rule_exclude_edit.clear()
        self.rule_chain_check.setChecked(False)

    def _build_rule_from_editor(self) -> dict:
        patterns_text = self.rule_search_edit.text().strip()
        if not patterns_text:
            raise ValueError(_("search_patterns is required."))
        rename_tag = self.rule_tag_edit.text().strip()

        if "," in patterns_text:
            patterns = [part.strip() for part in patterns_text.split(",") if part.strip()]
        else:
            patterns = patterns_text

        if not rename_tag and not BatchRenamer.rename_tag_is_optional(
            self.function_combo.currentText().strip()
        ):
            # Blank is only valid when every pattern is a plain literal string:
            # FilenameMappingDefinition.construct_mappings then auto-derives a
            # tag per pattern (see its rename_tag docstring). A "{{...}}"
            # template/custom-function reference has no literal to derive
            # from, so that still requires an explicit tag here rather than
            # failing later when the batch actually runs.
            pattern_list = patterns if isinstance(patterns, list) else [patterns]
            if any("{{" in p for p in pattern_list):
                raise ValueError(
                    _(
                        "rename_tag is required when a search pattern uses a "
                        '"{{...}}" template or custom function reference.'
                    )
                )

        exclude_lines = [
            line.strip()
            for line in self.rule_exclude_edit.toPlainText().splitlines()
            if line.strip()
        ]

        rule = {
            "search_patterns": patterns,
        }
        if rename_tag:
            rule["rename_tag"] = rename_tag
        if exclude_lines:
            rule["exclude_patterns"] = exclude_lines
        if self.rule_chain_check.isChecked():
            rule["chain_parenthetical_indices"] = True
        return rule

    def _on_upsert_rule(self):
        try:
            built = self._build_rule_from_editor()
            if self._selected_rule_index is None:
                self._rules.append(built)
                self._selected_rule_index = len(self._rules) - 1
            else:
                self._rules[self._selected_rule_index] = built
            self._refresh_rules_list()
            self.rules_list.setCurrentRow(self._selected_rule_index)
        except Exception as exc:
            QMessageBox.warning(self, _("Invalid Rule"), str(exc))

    def _on_remove_rule(self):
        row = self.rules_list.currentRow()
        if row < 0 or row >= len(self._rules):
            return
        del self._rules[row]
        self._selected_rule_index = None
        self._refresh_rules_list()

    def _resolve_initial_suggester_directory(self) -> str:
        lines = [line.strip() for line in self.locations_editor.toPlainText().splitlines() if line.strip()]
        if not lines:
            return os.path.expanduser("~")
        root = lines[0]
        root = root.replace("{{USER_HOME}}", os.path.expanduser("~"))
        return root

    def _open_rule_suggester(self):
        initial_dir = self._resolve_initial_suggester_directory()
        if self._suggester_dialog is None:
            self._suggester_dialog = RenamerRuleSuggesterDialog(
                parent=self,
                initial_directory=initial_dir,
            )
            self._suggester_dialog.setModal(False)
            self._suggester_dialog.rule_applied.connect(self._apply_suggested_rule)
        else:
            self._suggester_dialog.set_directory(initial_dir)

        self._suggester_dialog.show()
        self._suggester_dialog.raise_()
        self._suggester_dialog.activateWindow()

    def _apply_suggested_rule(self, payload: dict):
        """
        Apply a picked suggestion to the rule currently being edited.

        Only ever runs in response to the user explicitly selecting a suggestion
        and clicking OK in the suggester dialog — never automatically. Only
        fills ``rename_tag`` (and checks ``chain_parenthetical_indices``) when
        not already set, so it can't clobber something the user already chose;
        the (mapping-level) function applies to every rule, so it is set only for
        a suggestion that requires one, and only while the mapping has no rules.
        """
        pattern = str(payload.get("search_patterns", "")).strip()
        if not pattern:
            return
        current = self.rule_search_edit.text().strip()
        if not current:
            self.rule_search_edit.setText(pattern)
        else:
            existing = [part.strip() for part in current.split(",") if part.strip()]
            if pattern not in existing:
                self.rule_search_edit.setText(f"{current}, {pattern}")

        rename_tag = str(payload.get("rename_tag", "")).strip()
        if rename_tag and not self.rule_tag_edit.text().strip():
            self.rule_tag_edit.setText(rename_tag)

        if payload.get("function") and not self._rules:
            self.function_combo.setCurrentText(payload["function"])

        if payload.get("chain_parenthetical_indices") and not self.rule_chain_check.isChecked():
            self.rule_chain_check.setChecked(True)


class DuplicateRemoverActionDialog(BaseActionDialog):
    def hint_text(self) -> str:
        return _("Duplicate remover mappings usually contain source dirs and exclusion settings.")

    def property_key_options(self) -> list[str]:
        # TODO: Sync this list with BatchJob.construct_duplicate_remover metadata.
        return [
            "source_dirs",
            "select_for_folder_depth",
            "match_dir",
            "match_name",
            "use_trash",
            "use_hash_cache",
            "recursive",
            "exclude_dirs",
            "preferred_delete_dirs",
        ]


class DirectoryObserverActionDialog(BaseActionDialog):
    def hint_text(self) -> str:
        return _("Directory observer mappings usually contain sortable/extra/parent dirs and file_types.")

    def property_key_options(self) -> list[str]:
        # TODO: Sync this list with BatchJob.construct_directory_observer metadata.
        return [
            "sortable_dirs",
            "extra_dirs",
            "parent_dirs",
            "exclude_dirs",
            "file_types",
        ]


class DirectoryFlattenerActionDialog(BaseActionDialog):
    def hint_text(self) -> str:
        return _("Directory flattener mappings usually include location and search_patterns.")

    def property_key_options(self) -> list[str]:
        # TODO: Sync this list with BatchJob.construct_directory_flattener metadata.
        return [
            "test",
            "search_patterns",
            "location",
            "skip_confirm",
        ]


class ImageCategorizerActionDialog(BaseActionDialog):
    def hint_text(self) -> str:
        return _("Image categorizer mappings include source_dir, categories, and filters.")

    def property_key_options(self) -> list[str]:
        # TODO: Sync this list with BatchJob.construct_image_categorizer metadata.
        return [
            "test",
            "source_dir",
            "file_types",
            "categories",
            "recursive",
            "exclude_dirs",
            "skip_confirm",
        ]


class NamedSubdirCollectorActionDialog(BaseActionDialog):
    def hint_text(self) -> str:
        return _(
            "Collects files from nested folders whose basename is in subdir_names into root/<name>/. "
            "For subdir_names use comma-separated folder names in this dialog (recommended). "
            "root: directory tree to scan. clear_sources: remove emptied nested dirs after moves. "
            "subdir_depth (default 1): only root/<top-level-child>/<label>/; larger values allow more "
            "intermediate folders; -1 means any depth."
        )

    def default_mapping(self) -> dict:
        return {
            "name": _("named_subdir_collector mapping"),
            "root": ".",
            "subdir_names": ["folder_one", "folder_two"],
            "subdir_depth": 1,
        }

    def _build_mapping_from_editor(self) -> dict:
        mapping = super()._build_mapping_from_editor()
        mapping["subdir_names"] = Utils.parse_yamlish_list(mapping.get("subdir_names"))
        if not mapping["subdir_names"]:
            raise ValueError(
                _(
                    "subdir_names is required and must not be empty "
                    "(comma-separated names, or YAML list in the saved file)."
                )
            )
        return mapping

    def _load_mapping_to_editor(self, mapping: dict):
        self.name_edit.setText(str(mapping.get("name", "")))
        self._clear_property_rows()
        for key, value in mapping.items():
            if key == "name":
                continue
            if key == "subdir_names":
                if isinstance(value, list):
                    disp = ", ".join(str(x).strip() for x in value if str(x).strip())
                    self._on_add_property_row(key=key, value=disp, plain_value=True)
                else:
                    self._on_add_property_row(
                        key=key, value=value if value is not None else "", plain_value=True
                    )
            else:
                self._on_add_property_row(key=key, value=value)

    def property_key_options(self) -> list[str]:
        return [
            "root",
            "subdir_names",
            "subdir_depth",
            "clear_sources",
            "test",
            "skip_confirm",
        ]


class ArchiveExtractorActionDialog(BaseActionDialog):
    def hint_text(self) -> str:
        return _(
            "Extracts ZIP archives matching pattern under search_dir into target_dir. "
            "target_dir is created if missing and always skipped while searching, so extracted "
            "files are never re-ingested; it cannot be search_dir or a parent of it. "
            "preserve_structure: keep each archive's folders under target_dir/<archive stem>/ "
            "(default off writes everything flat, tagging a collision with the archive's name). "
            "delete_sources (default on): trash an archive once all of its members extracted; "
            "set it false to keep the archives."
        )

    def default_mapping(self) -> dict:
        return {
            "name": _("archive_extractor mapping"),
            "search_dir": ".",
            "target_dir": "./extracted",
            "pattern": "*.zip",
            "delete_sources": True,
        }

    def property_key_options(self) -> list[str]:
        return [
            "search_dir",
            "target_dir",
            "pattern",
            "recursive",
            "normalise",
            "preserve_structure",
            "delete_sources",
            "test",
            "skip_confirm",
        ]


class TrashRemoverActionDialog(BaseActionDialog):
    def hint_text(self) -> str:
        return _(
            "Empties each directory in directories: its contents are removed, the directory "
            "itself is kept. delete_mode: permanent (default) or system_trash. "
            "remove_subdirectories (default on), older_than_days, patterns (e.g. [\"*.tmp\"]), "
            "max_entries / max_total_size (e.g. 5GB) limit what a run may remove. "
            "empty_system_trash: also empty the operating system's trash. Drive roots, the home "
            "directory, system directories and this application's own directories are refused."
        )

    def default_mapping(self) -> dict:
        return {
            "name": _("trash_remover mapping"),
            "directories": [],
            "test": True,
        }

    def property_key_options(self) -> list[str]:
        return [
            "directories",
            "delete_mode",
            "remove_subdirectories",
            "older_than_days",
            "patterns",
            "empty_system_trash",
            "max_entries",
            "max_total_size",
            "will_run",
            "test",
            "skip_confirm",
        ]

    def _build_mapping_detail_widgets(self):
        super()._build_mapping_detail_widgets()
        add_dir_btn = QPushButton(_("Add Directory..."))
        add_dir_btn.clicked.connect(self._on_add_directory)
        # After the Properties group, before the Save Mapping row.
        self.detail_layout.insertWidget(2, add_dir_btn)

    def _directories_row(self) -> MappingPropertyRow:
        for row in self._mapping_property_rows:
            if row.key() == "directories":
                return row
        self._on_add_property_row(key="directories", value=[])
        return self._mapping_property_rows[-1]

    def _on_add_directory(self):
        selected = QFileDialog.getExistingDirectory(self, _("Select Directory"))
        if not selected:
            return
        reason = protected_directory_reason(selected)
        if reason is not None:
            QMessageBox.warning(self, _("Directory Not Allowed"), localized_str(reason))
            return
        row = self._directories_row()
        directories = row.value()
        if not isinstance(directories, list):
            directories = [directories] if directories else []
        if selected not in directories:
            directories.append(selected)
        row.value_edit.setText(yaml.safe_dump(directories, default_flow_style=True, allow_unicode=True).strip())

    def _build_mapping_from_editor(self) -> dict:
        mapping = super()._build_mapping_from_editor()
        directories = mapping.get("directories") or []
        if not isinstance(directories, list):
            directories = [directories]
        for entry in directories:
            root = entry.get("root") if isinstance(entry, dict) else entry
            reason = protected_directory_reason(root)
            if reason is not None:
                raise ValueError(localized_str(reason))
        return mapping


def create_action_dialog(parent, action_type: ActionType, action_data: dict | None = None) -> BaseActionDialog:
    dialog_map = {
        ActionType.BACKUP: BackupActionDialog,
        ActionType.RENAMER: RenamerActionDialog,
        ActionType.DUPLICATE_REMOVER: DuplicateRemoverActionDialog,
        ActionType.DIRECTORY_OBSERVER: DirectoryObserverActionDialog,
        ActionType.DIRECTORY_FLATTENER: DirectoryFlattenerActionDialog,
        ActionType.IMAGE_CATEGORIZER: ImageCategorizerActionDialog,
        ActionType.NAMED_SUBDIR_COLLECTOR: NamedSubdirCollectorActionDialog,
        ActionType.ARCHIVE_EXTRACTOR: ArchiveExtractorActionDialog,
        ActionType.TRASH_REMOVER: TrashRemoverActionDialog,
    }
    dialog_cls = dialog_map.get(action_type, BaseActionDialog)
    return dialog_cls(parent=parent, action_type=action_type, action_data=action_data)
