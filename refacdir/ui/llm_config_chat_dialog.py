"""
"Chat with LLM to define configs" dialog.

Non-modal, "apply without closing" — the same pattern as
``RenamerRuleSuggesterDialog``: the user can draft, review, and apply more
than one action in a single session without the dialog closing itself.
Nothing is written to the real batch config until the user explicitly clicks
Apply; the draft/validate/retry loop already forces every
successful draft into its safest dry-run state before it ever
reaches this dialog, and Apply only ever emits a signal — this dialog never
touches a config file directly.

Runs the draft + preview work (a real LLM call can take seconds to
minutes) on a background thread, using the same ``threading.Thread`` +
Qt-signal pattern already used by ``refacdir/ui/test_results_window.py``, so the UI
never freezes while waiting on the model. Qt signals are safe to emit from a
non-GUI thread; the connected slot below still runs on the GUI thread.

The server and model come from config.json, edited in ``LLMSettingsDialog``,
which this dialog opens.
"""

import json
import threading

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from refacdir.batch import ActionType
from refacdir.lib.multi_display import SmartDialog
from refacdir.utils.translations import _, localized_str

from refacdir.llm.config_schema import supported_action_types
from refacdir.llm.conversation import DEFAULT_MAX_ATTEMPTS, draft_action
from refacdir.llm.client import LLM, LLMUnavailable
from refacdir.llm.preview import preview_action
from refacdir.llm.settings import llm_settings_from_config
from .llm_settings_dialog import LLMSettingsDialog, backend_label


class _DraftWorkerSignals(QObject):
    """Marshal background-thread results back onto the GUI thread."""
    finished = Signal(object, object)  # (DraftResult, PreviewResult-or-None)
    failed = Signal(str)
    progress = Signal(str)


class LLMConfigChatDialog(SmartDialog):
    """
    Draft one complete action (for a single, fixed ``action_type``) from a
    plain-language description, via the draft/validate/retry loop, then
    preview what it would touch before the user applies it.

    Emits ``action_drafted`` with the validated action dict only when the
    user explicitly clicks Apply — never automatically. The dialog stays
    open afterward (same "apply without closing" principle as
    ``RenamerRuleSuggesterDialog``) so the user can describe and apply
    another action without reopening it.
    """

    action_drafted = Signal(dict)

    def __init__(self, parent=None, action_type: ActionType = None):
        super().__init__(
            parent=parent,
            position_parent=parent,
            title=_("Draft {0} Action with AI").format(action_type.value),
            geometry="820x720",
            center=True,
        )
        self.setModal(False)
        self._action_type = action_type
        self._draft_result = None
        self._preview_result = None
        self._supported = action_type in supported_action_types()
        self._signals = _DraftWorkerSignals()
        self._signals.finished.connect(self._on_worker_finished)
        self._signals.failed.connect(self._on_worker_failed)
        self._signals.progress.connect(self._on_worker_progress)

        layout = QVBoxLayout(self)

        intro_text = _(
            "Describe the {0} action you want in plain language. Nothing is "
            "written to the config until you click Apply below."
        ).format(action_type.value)
        if not self._supported:
            intro_text = _(
                "{0} actions aren't supported by the AI drafting feature yet."
            ).format(action_type.value)
        intro = QLabel(intro_text)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.description_edit = QTextEdit()
        self.description_edit.setPlaceholderText(
            _('e.g. "Move every screenshot in Downloads into a Screenshots folder"')
        )
        self.description_edit.setMinimumHeight(80)
        self.description_edit.setEnabled(self._supported)
        layout.addWidget(self.description_edit)

        model_row = QHBoxLayout()
        self.server_label = QLabel()
        self.server_label.setWordWrap(True)
        model_row.addWidget(self.server_label, 1)
        self.settings_btn = QPushButton(_("LLM Settings..."))
        self.settings_btn.clicked.connect(self._on_settings_clicked)
        model_row.addWidget(self.settings_btn)
        layout.addLayout(model_row)
        self._update_server_label()

        self.draft_btn = QPushButton(_("Draft"))
        self.draft_btn.setEnabled(self._supported)
        self.draft_btn.clicked.connect(self._on_draft_clicked)
        layout.addWidget(self.draft_btn)

        self.progress_label = QLabel()
        self.progress_label.setWordWrap(True)
        layout.addWidget(self.progress_label)

        conversation_group = QGroupBox(_("Conversation"))
        conversation_layout = QVBoxLayout(conversation_group)
        self.conversation_log = QTextEdit()
        self.conversation_log.setReadOnly(True)
        conversation_layout.addWidget(self.conversation_log)
        layout.addWidget(conversation_group, 1)

        draft_group = QGroupBox(_("Current Draft"))
        draft_layout = QVBoxLayout(draft_group)
        self.draft_view = QTextEdit()
        self.draft_view.setReadOnly(True)
        draft_layout.addWidget(self.draft_view)
        layout.addWidget(draft_group, 1)

        preview_group = QGroupBox(_("Preview (what this would touch)"))
        preview_layout = QVBoxLayout(preview_group)
        self.preview_view = QTextEdit()
        self.preview_view.setReadOnly(True)
        preview_layout.addWidget(self.preview_view)
        layout.addWidget(preview_group, 1)

        button_row = QHBoxLayout()
        self.apply_btn = QPushButton(_("Apply"))
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._on_apply_clicked)
        button_row.addWidget(self.apply_btn)
        button_row.addStretch()
        close_btn = QPushButton(_("Close"))
        close_btn.clicked.connect(self.close)
        button_row.addWidget(close_btn)
        layout.addLayout(button_row)

    # -- Server -----------------------------------------------------------------

    def _on_settings_clicked(self):
        LLMSettingsDialog(self).exec()
        self._update_server_label()

    def _update_server_label(self):
        try:
            # The label needs no API key, and reading it is slow.
            settings = llm_settings_from_config(api_key="")
        except LLMUnavailable as exc:
            self.server_label.setText(str(exc))
            return
        text = _("Server: {0}, {1}\nModel: {2}").format(
            backend_label(settings.backend), settings.resolved_base_url,
            settings.model or _("first model the server lists"),
        )
        if settings.is_remote:
            text += "\n" + _(
                "This server is on another machine: your description, including any paths in it, is sent there."
            )
        self.server_label.setText(text)

    # -- Draft ----------------------------------------------------------------

    def _on_draft_clicked(self):
        if not self._supported:
            return
        description = self.description_edit.toPlainText().strip()
        if not description:
            QMessageBox.information(self, _("Description Required"), _("Describe the action you want first."))
            return

        self.draft_btn.setEnabled(False)
        self.apply_btn.setEnabled(False)
        self._draft_result = None
        self._preview_result = None
        self.conversation_log.append(f"> {description}")
        self.draft_view.clear()
        self.preview_view.clear()

        signals = self._signals

        def run_worker():
            try:
                draft_result, preview_result = self._run_draft(description)
                signals.finished.emit(draft_result, preview_result)
            except Exception as exc:
                signals.failed.emit(localized_str(exc))

        threading.Thread(target=run_worker, daemon=True).start()

    def _run_draft(self, description: str):
        """
        The actual draft + preview work — synchronous, no
        thread/signal involvement, so it's directly testable without any
        threading/timing concerns. Called from a background thread by
        ``_on_draft_clicked``; returns ``(DraftResult, PreviewResult-or-None)``
        or raises.
        """
        self._signals.progress.emit(_("Waiting for the model..."))
        draft_result = draft_action(description, self._action_type, LLM(), max_attempts=DEFAULT_MAX_ATTEMPTS)
        preview_result = None
        if draft_result.success:
            self._signals.progress.emit(_("Preparing the preview..."))
            preview_result = preview_action(
                self._action_type,
                draft_result.action_dict,
                progress=lambda text: self._signals.progress.emit(_("Preparing the preview: {0}").format(text)),
            )
        return draft_result, preview_result

    def _on_worker_progress(self, text: str):
        self.progress_label.setText(text)

    def _on_worker_finished(self, draft_result, preview_result):
        self.progress_label.clear()
        self.draft_btn.setEnabled(True)
        self._draft_result = draft_result
        self._preview_result = preview_result

        for idx, attempt in enumerate(draft_result.attempts, start=1):
            if attempt.parse_error:
                self.conversation_log.append(
                    _("Attempt {0}: parse error — {1}").format(idx, localized_str(attempt.parse_error))
                )
            elif attempt.validation is not None and not attempt.validation.valid:
                self.conversation_log.append(
                    _("Attempt {0}: validation failed — {1}").format(idx, attempt.validation.localized_error_summary())
                )
            else:
                self.conversation_log.append(_("Attempt {0}: OK").format(idx))

        if draft_result.success:
            self.draft_view.setPlainText(json.dumps(draft_result.action_dict, indent=2))
            if draft_result.warnings:
                self.conversation_log.append(_("Warnings: {0}").format("; ".join(localized_str(w) for w in draft_result.warnings)))
            if preview_result is not None:
                if preview_result.available:
                    self.preview_view.setPlainText(
                        preview_result.summary + "\n\n" + json.dumps(preview_result.details, indent=2, default=str)
                    )
                else:
                    self.preview_view.setPlainText(_("Preview unavailable: {0}").format(localized_str(preview_result.reason)))
            self.apply_btn.setEnabled(True)
        else:
            self.conversation_log.append(
                _("Failed after {0} attempt(s): {1}").format(
                    draft_result.attempt_count, draft_result.localized_last_error_summary()
                )
            )

    def _on_worker_failed(self, message: str):
        self.progress_label.clear()
        self.draft_btn.setEnabled(True)
        self.conversation_log.append(_("Error: {0}").format(message))

    # -- Apply ------------------------------------------------------------------

    def _on_apply_clicked(self):
        if self._draft_result is None or not self._draft_result.success:
            QMessageBox.information(self, _("No Draft"), _("Draft an action first."))
            return
        # Apply without closing, matching RenamerRuleSuggesterDialog — the
        # user may want to describe and apply another action next.
        self.action_drafted.emit(self._draft_result.action_dict)
        self.conversation_log.append(_("Applied."))
        self.apply_btn.setEnabled(False)
        self._draft_result = None
        self._preview_result = None
