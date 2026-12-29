"""Settings for the LLM server that drafts actions: backend, address, model,
API key and limits, with a connection test. Saved to config.json, the API key
to the encrypted store."""

import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from extensions.llm import LLMClient, LLMResponseException, LLMSettings, LLMUnavailable
from extensions.llm.settings import (
    BACKEND_ANTHROPIC,
    BACKEND_OLLAMA,
    BACKEND_OPENAI_COMPATIBLE,
    DEFAULT_BASE_URLS,
)
from refacdir.config import config
from refacdir.lib.multi_display import SmartDialog
from refacdir.llm.api_key import get_api_key, set_api_key
from refacdir.llm.settings import DEFAULT_OLLAMA_MODEL, llm_settings_from_config, server_id
from refacdir.utils.translations import _

_DEFAULTS = {
    "llm_backend": BACKEND_OLLAMA,
    "llm_base_url": "",
    "llm_model_name": "",
    "llm_timeout_seconds": 180,
    "llm_context_length": 0,
    "llm_keep_alive": "",
    "llm_daily_request_limit": 0,
}


def backend_label(backend: str) -> str:
    return {
        BACKEND_OLLAMA: _("Ollama"),
        BACKEND_OPENAI_COMPATIBLE: _("OpenAI-compatible (Basalt, llama.cpp, LM Studio, vLLM)"),
        BACKEND_ANTHROPIC: _("Anthropic (Claude, paid)"),
    }.get(backend, backend)


def server_lists_model(models: list, model: str) -> bool:
    """Ollama lists "mistral" as "mistral:latest"; both spellings match."""
    return model in models or f"{model}:latest" in models


def check_server(settings: LLMSettings) -> dict:
    """Ask the server for its state and models; generates no text."""
    client = LLMClient(settings)
    result = {"settings": settings, "health": client.health(use_cache=False), "models": None, "error": ""}
    if result["health"].reachable:
        try:
            result["models"] = client.list_models()
        except LLMResponseException as e:
            result["error"] = str(e)
    return result


class _TestSignals(QObject):
    """Marshal the connection test's result back onto the GUI thread."""
    finished = Signal(object)
    failed = Signal(str)


class LLMSettingsDialog(SmartDialog):
    """Accepted once the settings are saved; they apply to the next draft."""

    def __init__(self, parent=None):
        super().__init__(
            parent=parent,
            position_parent=parent,
            title=_("LLM Settings"),
            geometry="640x520",
            center=True,
        )
        self._signals = _TestSignals()
        self._signals.finished.connect(self._on_test_finished)
        self._signals.failed.connect(self._on_test_failed)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.backend_combo = QComboBox()
        for backend in (BACKEND_OLLAMA, BACKEND_OPENAI_COMPATIBLE, BACKEND_ANTHROPIC):
            self.backend_combo.addItem(backend_label(backend), backend)
        form.addRow(_("Backend"), self.backend_combo)

        self.base_url_edit = QLineEdit()
        form.addRow(_("Server URL (blank = default)"), self.base_url_edit)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        form.addRow(_("Model"), self.model_combo)

        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(_("API key"), self.api_key_edit)
        self.remove_key_check = QCheckBox(_("Delete the stored API key"))
        form.addRow("", self.remove_key_check)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(5, 3600)
        self.timeout_spin.setSuffix(_(" s"))
        self.timeout_spin.setToolTip(_("Models that reason before answering get at least 300 seconds."))
        form.addRow(_("Timeout"), self.timeout_spin)

        self.context_spin = QSpinBox()
        self.context_spin.setRange(0, 2_000_000)
        self.context_spin.setSingleStep(1024)
        self.context_spin.setSpecialValueText(_("Model default"))
        self.context_spin.setToolTip(_("Context size in tokens. Raise it if responses are cut off."))
        form.addRow(_("Context size (Ollama)"), self.context_spin)

        self.keep_alive_edit = QLineEdit()
        self.keep_alive_edit.setPlaceholderText(_("e.g. 10m, or -1 to keep the model loaded"))
        form.addRow(_("Keep model loaded (Ollama)"), self.keep_alive_edit)

        self.daily_limit_spin = QSpinBox()
        self.daily_limit_spin.setRange(0, 100_000)
        self.daily_limit_spin.setSpecialValueText(_("No limit"))
        self.daily_limit_spin.setToolTip(_("Applies to servers on other machines only."))
        form.addRow(_("Requests per day"), self.daily_limit_spin)
        layout.addLayout(form)

        self.remote_label = QLabel(_(
            "This server is on another machine: descriptions, including any paths in them, are sent there."
        ))
        self.remote_label.setWordWrap(True)
        layout.addWidget(self.remote_label)

        self.test_btn = QPushButton(_("Test Connection"))
        self.test_btn.clicked.connect(self._on_test_clicked)
        layout.addWidget(self.test_btn)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        layout.addStretch()

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel | QDialogButtonBox.RestoreDefaults
        )
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(lambda: self._load(_DEFAULTS))
        layout.addWidget(buttons)

        self._load({key: getattr(config, key) for key in _DEFAULTS})
        self.backend_combo.currentIndexChanged.connect(self._on_server_changed)
        self.base_url_edit.textChanged.connect(self._on_server_changed)

    # -- Fields -----------------------------------------------------------------

    def _load(self, values: dict):
        index = self.backend_combo.findData(values["llm_backend"].strip().lower())
        self.backend_combo.setCurrentIndex(max(index, 0))
        self.base_url_edit.setText(values["llm_base_url"])
        self.model_combo.setEditText(values["llm_model_name"])
        self.timeout_spin.setValue(int(values["llm_timeout_seconds"]))
        self.context_spin.setValue(values["llm_context_length"])
        self.keep_alive_edit.setText(values["llm_keep_alive"])
        self.daily_limit_spin.setValue(values["llm_daily_request_limit"])
        self._on_server_changed()

    def _values(self) -> dict:
        return {
            "llm_backend": self.backend_combo.currentData(),
            "llm_base_url": self.base_url_edit.text().strip(),
            "llm_model_name": self.model_combo.currentText().strip(),
            "llm_timeout_seconds": self.timeout_spin.value(),
            "llm_context_length": self.context_spin.value(),
            "llm_keep_alive": self.keep_alive_edit.text().strip(),
            "llm_daily_request_limit": self.daily_limit_spin.value(),
        }

    def _entered_settings(self, api_key: str = "") -> LLMSettings:
        """The fields as settings. Raises LLMUnavailable for invalid values."""
        values = self._values()
        return llm_settings_from_config(
            backend=values["llm_backend"],
            base_url=values["llm_base_url"] or None,
            model=values["llm_model_name"],
            timeout_seconds=values["llm_timeout_seconds"],
            context_length=values["llm_context_length"],
            keep_alive=values["llm_keep_alive"],
            daily_request_limit=values["llm_daily_request_limit"],
            api_key=api_key,
        )

    def _on_server_changed(self, *_args):
        backend = self.backend_combo.currentData()
        is_ollama = backend == BACKEND_OLLAMA
        self.base_url_edit.setPlaceholderText(DEFAULT_BASE_URLS[backend])
        self.model_combo.lineEdit().setPlaceholderText(
            DEFAULT_OLLAMA_MODEL if is_ollama else _("blank = first model the server lists")
        )
        self.context_spin.setEnabled(is_ollama)
        self.keep_alive_edit.setEnabled(is_ollama)

        # Only the server matters here, so an invalid value elsewhere in
        # config.json does not keep the dialog from opening.
        settings = LLMSettings(backend=backend, base_url=self.base_url_edit.text())
        self.daily_limit_spin.setEnabled(settings.is_remote)
        self.remote_label.setVisible(settings.is_remote)
        has_key = bool(get_api_key(server_id(settings)))
        self.api_key_edit.setPlaceholderText(
            _("stored for this server; blank keeps it") if has_key else _("none stored for this server")
        )
        self.remove_key_check.setEnabled(has_key)
        if not has_key:
            self.remove_key_check.setChecked(False)

    # -- Connection test --------------------------------------------------------

    def _on_test_clicked(self):
        """Test the server in the fields, saved or not."""
        try:
            settings = self._entered_settings()
            api_key = self.api_key_edit.text().strip() or get_api_key(server_id(settings))
            settings = self._entered_settings(api_key)
        except LLMUnavailable as e:
            self.status_label.setText(str(e))
            return
        self.test_btn.setEnabled(False)
        self.status_label.setText(_("Testing {0}...").format(settings.resolved_base_url))
        signals = self._signals

        def run_worker():
            try:
                signal, value = signals.finished, check_server(settings)
            except Exception as e:
                signal, value = signals.failed, str(e)
            try:
                signal.emit(value)
            except RuntimeError:
                pass  # The dialog was destroyed meanwhile.

        threading.Thread(target=run_worker, name="llm-settings-test", daemon=True).start()

    def _on_test_failed(self, message: str):
        self.test_btn.setEnabled(True)
        self.status_label.setText(_("Test failed: {0}").format(message))

    def _on_test_finished(self, result: dict):
        self.test_btn.setEnabled(True)
        health, models, settings = result["health"], result["models"], result["settings"]
        if not health.reachable:
            self.status_label.setText(_("Not reachable: {0}").format(health.detail))
            return
        lines = [_("Reachable.") if health.ready else _("Reachable, but not ready: {0}").format(health.detail)]
        if models is None:
            if health.ready:
                lines.append(_("Could not list models: {0}").format(result["error"]))
        elif not models:
            lines.append(_("The server lists no models."))
        else:
            current = self.model_combo.currentText()
            self.model_combo.clear()
            self.model_combo.addItems(models)
            self.model_combo.setEditText(current)
            lines.append(_("Models: {0}").format(", ".join(models)))
            if settings.model and not server_lists_model(models, settings.model):
                lines.append(_("The model \"{0}\" is not among them.").format(settings.model))
        self.status_label.setText("\n".join(lines))

    # -- Save -------------------------------------------------------------------

    def _on_save(self):
        try:
            settings = self._entered_settings()
            config.save_values(self._values())
        except (LLMUnavailable, OSError, ValueError) as e:
            QMessageBox.warning(self, _("LLM Settings"), _("The settings were not saved: {0}").format(e))
            return
        server = server_id(settings)
        new_key = self.api_key_edit.text().strip()
        # A key stored for another server is deleted along with the change.
        if new_key or self.remove_key_check.isChecked() or not get_api_key(server):
            if not set_api_key(server, new_key):
                QMessageBox.warning(
                    self, _("LLM Settings"),
                    _("The settings were saved, but the stored API key could not be changed."),
                )
                return
        self.accept()
