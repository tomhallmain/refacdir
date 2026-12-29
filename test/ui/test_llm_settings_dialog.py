"""Tests for ``LLMSettingsDialog`` and its use by ``LLMConfigChatDialog``. No server is contacted."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QMessageBox

import refacdir.config as config_module
import refacdir.ui.llm_settings_dialog as settings_dialog_module
from extensions.llm import HealthStatus
from refacdir.batch import ActionType
from refacdir.config import Config
from refacdir.llm.api_key import get_api_key, set_api_key
from refacdir.utils.translations import _
from refacdir.ui.config_editor_window import ConfigEditorWindow
from refacdir.ui.llm_config_chat_dialog import LLMConfigChatDialog
from refacdir.ui.llm_settings_dialog import LLMSettingsDialog, server_lists_model

pytestmark = pytest.mark.ui

_REMOTE_URL = "https://llm.example/v1"
_REMOTE_SERVER = f"openai_compatible {_REMOTE_URL}"


@pytest.fixture
def dialog(qtbot):
    dialog = LLMSettingsDialog()
    qtbot.addWidget(dialog)
    return dialog


def _choose_remote(dialog):
    dialog.backend_combo.setCurrentIndex(dialog.backend_combo.findData("openai_compatible"))
    dialog.base_url_edit.setText(_REMOTE_URL)


def _result(dialog, health, models=None, error=""):
    return {"settings": dialog._entered_settings(), "health": health, "models": models, "error": error}


def test_save_writes_config_and_key(dialog):
    _choose_remote(dialog)
    dialog.model_combo.setEditText("some-model")
    dialog.api_key_edit.setText("secret")
    accepted = []
    dialog.accepted.connect(lambda: accepted.append(1))
    dialog._on_save()

    saved = Config()
    assert (saved.llm_backend, saved.llm_base_url, saved.llm_model_name) == (
        "openai_compatible", _REMOTE_URL, "some-model")
    assert "secret" not in open(saved.config_path, encoding="utf-8").read()
    assert get_api_key(_REMOTE_SERVER) == "secret"
    assert accepted == [1]


def test_changing_the_server_deletes_the_old_key(dialog):
    assert set_api_key(_REMOTE_SERVER, "secret")
    dialog.base_url_edit.setText("http://127.0.0.1:2")
    dialog._on_save()
    assert get_api_key(_REMOTE_SERVER) == ""


def test_blank_key_field_keeps_the_stored_key_unless_removal_is_checked(qtbot):
    assert set_api_key(_REMOTE_SERVER, "secret")
    for remove, expected in ((False, "secret"), (True, "")):
        dialog = LLMSettingsDialog()
        qtbot.addWidget(dialog)
        _choose_remote(dialog)
        dialog.remove_key_check.setChecked(remove)
        dialog._on_save()
        assert get_api_key(_REMOTE_SERVER) == expected


def test_failed_save_is_shown_and_keeps_the_dialog_open(dialog, monkeypatch):
    shown, accepted = [], []
    dialog.accepted.connect(lambda: accepted.append(1))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args))

    def fail(_values):
        raise OSError("disk full")

    monkeypatch.setattr(config_module.config, "save_values", fail)
    dialog._on_save()
    assert len(shown) == 1
    assert accepted == []


def test_dialog_opens_despite_an_invalid_value_it_does_not_show(qtbot):
    config_module.config.llm_thinking_model = "nonsense"
    dialog = LLMSettingsDialog()
    qtbot.addWidget(dialog)
    dialog._on_test_clicked()
    assert dialog.status_label.text()
    assert dialog.test_btn.isEnabled()


def test_fields_follow_the_server(dialog):
    assert dialog.context_spin.isEnabled()
    assert not dialog.daily_limit_spin.isEnabled()
    assert dialog.remote_label.isHidden()
    _choose_remote(dialog)
    assert not dialog.context_spin.isEnabled()
    assert dialog.daily_limit_spin.isEnabled()
    assert not dialog.remote_label.isHidden()


def test_connection_test_offers_models_and_keeps_the_entered_one(dialog):
    dialog.model_combo.setEditText("mine")
    dialog._on_test_finished(_result(dialog, HealthStatus(True, True), models=["a", "b"]))
    assert [dialog.model_combo.itemText(i) for i in range(dialog.model_combo.count())] == ["a", "b"]
    assert dialog.model_combo.currentText() == "mine"
    assert _("The model \"{0}\" is not among them.").format("mine") in dialog.status_label.text()


def test_connection_test_reports_an_unreachable_server(dialog):
    dialog._on_test_finished(_result(dialog, HealthStatus(False, False, "refused")))
    assert dialog.status_label.text() == _("Not reachable: {0}").format("refused")


def test_connection_test_runs_on_a_thread_with_the_entered_key(dialog, qtbot, monkeypatch):
    tested = []

    def fake_check(settings):
        tested.append(settings)
        return _result(dialog, HealthStatus(True, True), models=["a"])

    monkeypatch.setattr(settings_dialog_module, "check_server", fake_check)
    _choose_remote(dialog)
    dialog.api_key_edit.setText("secret")
    with qtbot.waitSignal(dialog._signals.finished, timeout=2000):
        dialog._on_test_clicked()
    assert (tested[0].resolved_base_url, tested[0].api_key) == (_REMOTE_URL, "secret")
    assert dialog.test_btn.isEnabled()


def test_model_matches_with_and_without_latest_tag():
    assert server_lists_model(["mistral:latest"], "mistral")
    assert server_lists_model(["mistral"], "mistral")
    assert not server_lists_model(["mistral:7b"], "mistral")


def test_config_editor_button_opens_the_settings(qtbot, noop_app_actions, monkeypatch):
    opened = []
    monkeypatch.setattr(LLMSettingsDialog, "exec", lambda self: opened.append(self.parent()))
    editor = ConfigEditorWindow(app_actions=noop_app_actions)
    qtbot.addWidget(editor)
    editor.llm_settings_btn.click()
    assert opened == [editor]


def test_draft_dialog_shows_the_configured_server(qtbot):
    config_module.config.llm_model_name = "some-model"
    dialog = LLMConfigChatDialog(action_type=ActionType.RENAMER)
    qtbot.addWidget(dialog)
    assert "http://127.0.0.1:1" in dialog.server_label.text()
    assert "some-model" in dialog.server_label.text()
