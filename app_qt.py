from copy import deepcopy
import logging
import os
import signal
import sys
import threading
import traceback

from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QCheckBox, QProgressBar, QFrame, QSpinBox,
    QMessageBox, QScrollArea, QSizePolicy, QTextEdit, QFileDialog, QLineEdit, QGridLayout, QStyle
)
from PySide6.QtCore import Qt, QTimer, Signal, Slot, QThread
from PySide6.QtGui import QFont, QPalette, QColor, QIcon

from run import main
from refacdir.server.refacdir_server import RefacDirServer
from refacdir.batch import BatchArgs
from refacdir.config import config as _config
from refacdir.job_queue import JobQueue
from refacdir.lib.multi_display import SmartMainWindow
from refacdir.running_tasks_registry import start_thread, periodic, RecurringActionConfig
from refacdir.utils.app_info_cache import app_info_cache
from refacdir.utils.app_paths import package_path, resource_path
from refacdir.utils.logger import setup_logger
from refacdir.utils.translations import _, localized_str
from refacdir.utils.utils import Utils
from refacdir.utils.build_maintenance import start_build_maintenance
from refacdir.utils.crash_log import enable_fault_log
from refacdir.utils.unpack_cleanup import UNPACK_DIR_PREFIX
from refacdir.utils.version import describe
from refacdir.ui import (
    AppActions,
    ThemeManager,
    ThemeColors,
    ToastNotification,
    TestResultsWindow,
    BatchHistoryWindow,
    FramelessWindowMixin,
    CustomTitleBar,
    WindowResizeHandler,
    ConfigEditorWindow,
    run_duplicate_review_dialog,
)
from refacdir.ui.inactivity_shutdown import DEFAULT_INACTIVITY_TIMEOUT_MINUTES, InactivityShutdown
from refacdir.ui.log_panel import LogPanel
from refacdir.ui.path_replace_dialog import PathReplaceDialog
from refacdir.ui.qt_message_log import install_qt_message_handler, qt_message_reaches_logging

# Set up logger for UI
logger = setup_logger('ui')

# Debounce window for persisting UI + config checkbox state to app_info_cache.
_UI_SETTINGS_STORE_DEBOUNCE_MS = 400

class ProgressListener:
    def __init__(self, update_func):
        self.update_func = update_func

    def update(self, context, percent_complete):
        self.update_func(context, percent_complete)

    def update_status(self, status):
        self.update_func(None, None, status)


class MainWindow(FramelessWindowMixin, SmartMainWindow):
    """Main application window with custom title bar"""
    
    # Define signals for progress updates and cross-thread alert
    progress_text_signal = Signal(str)
    progress_bar_update_signal = Signal(float)
    progress_bar_reset_signal = Signal()
    alert_signal = Signal(str, str, str)  # title, message, kind
    refresh_configs_signal = Signal()
    review_duplicates_signal = Signal(object, object)
    confirm_signal = Signal(object, object)
    mcp_call_signal = Signal(object)
    # A build's startup check found its source checkout has changed; carries the detail.
    source_drift_signal = Signal(str)
    # Emitted once the window has accepted its close; __main__ quits the app on it.
    closed_signal = Signal()
    
    def __init__(self):
        # Initialize SmartMainWindow with geometry persistence using app_info_cache
        super().__init__(restore_geometry=True)
        
        # Set up frameless window with custom title bar
        self.setup_frameless_window(title=_("RefacDir"))
        
        self.batch_args = BatchArgs(recache_configs=False, configs={})
        self.filtered_configs = {}
        self.filter_text = ""
        self._config_checkboxes: dict[str, QCheckBox] = {}
        self._ui_settings_store_timer = QTimer(self)
        self._ui_settings_store_timer.setSingleShot(True)
        self._ui_settings_store_timer.timeout.connect(self.store_ui_settings)
        self.progress_bar = None
        self.job_queue = JobQueue()
        self.server = self.setup_server()
        self.recurring_action_config = RecurringActionConfig()
        self._toast = ToastNotification(screen_anchor=self)
        self._config_editor_window = None
        self._path_replace_dialog = None
        # Flags for runs accepted from the MCP front end, kept by run id so a
        # queued run still carries them when the queue reaches it.
        self._run_overrides = {}
        # BatchArgs of the run in flight, so a cancel can set its cancel_event.
        self._running_batch_args = None
        self._batch_history_window = None
        self.is_dark_theme = True

        app_actions = {
            "toast": self.toast,
            "alert": self.alert,
            "progress_text": self.progress_text,
            "progress_bar_update": self.progress_bar_update,
            "progress_bar_reset": self.progress_bar_reset,
            "refresh_configs": self.refresh_configs,
            "review_duplicates": self.review_duplicates,
            "confirm": self.confirm,
            "get_batch_args": lambda: self.batch_args,
        }
        self.app_actions = AppActions(app_actions)
        # Runs started over MCP never ask in the window: they were approved, or
        # not, by the MCP client before starting.
        self._mcp_run_app_actions = AppActions(app_actions | {"confirm": self._decline_for_mcp_run})
        
        # Connect signals to slots
        self.progress_text_signal.connect(self._progress_text)
        self.progress_bar_update_signal.connect(self._progress_bar_update)
        self.progress_bar_reset_signal.connect(self._progress_bar_reset)
        self.alert_signal.connect(self._show_alert)
        self.refresh_configs_signal.connect(self._refresh_configs)
        self.review_duplicates_signal.connect(self._handle_review_duplicates_request)
        self.confirm_signal.connect(self._handle_confirm_request)
        self.mcp_call_signal.connect(self._handle_mcp_call)
        self.source_drift_signal.connect(self._notify_source_drift)
        
        self.setup_ui()
        self.setup_connections()
        self.load_configs()
        self._inactivity_shutdown = InactivityShutdown(self)
        
        # Restore UI settings from app_info_cache
        self.restore_ui_settings()
        
        # Restore window geometry after UI is set up
        if self._restore_geometry:
            self.restore_window_geometry()
        
    def setup_ui(self):
        """Initialize the main UI components"""
        self.setWindowTitle(_("RefacDir"))
        self.resize(1000, 700)  # Slightly larger default size
        self.setMinimumSize(800, 600)
        
        grip_size = getattr(self, '_frameless_grip_size', 8)
        
        # Outer widget for translucent background (needed for rounded corners)
        outer_widget = QWidget()
        outer_widget.setObjectName("transparentOuter")
        outer_widget.setAttribute(Qt.WA_TranslucentBackground)
        self.setCentralWidget(outer_widget)
        outer_layout = QVBoxLayout(outer_widget)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        
        # Main container frame with rounded corners
        self._main_frame = QFrame()
        self._main_frame.setObjectName("mainFrame")
        outer_layout.addWidget(self._main_frame)
        
        root_layout = QVBoxLayout(self._main_frame)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        
        # Add the custom title bar at the top
        title_bar = self.get_title_bar()
        if title_bar:
            root_layout.addWidget(title_bar)
        
        # Content area below title bar
        content_widget = QWidget()
        content_widget.setObjectName("contentArea")
        main_layout = QHBoxLayout(content_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)  # Remove margins for full-width design
        main_layout.setSpacing(0)  # Remove spacing between main sections
        
        # Create sections
        self._create_sidebar(main_layout)
        self._create_main_content(main_layout)
        
        root_layout.addWidget(content_widget)
        
        # Install resize handler for edge resizing (uses event filter, no overlay)
        self._resize_handler = WindowResizeHandler(self, grip_size)
        
        # Apply initial theme (will be overridden by restore_ui_settings if cached)
        self.apply_theme(is_dark=True)
        
    def _create_sidebar(self, parent_layout):
        """Create the sidebar with action buttons and configs"""
        sidebar = QWidget()
        sidebar.setFixedWidth(340)  # Fixed width for labels and config list
        sidebar.setObjectName("sidebar")  # For styling
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(20, 20, 20, 20)
        sidebar_layout.setSpacing(15)
        
        # Logo/Title section
        title_section = QWidget()
        title_layout = QVBoxLayout(title_section)
        title_layout.setContentsMargins(0, 0, 0, 20)
        
        title = QLabel(_("RefacDir"))
        title.setFont(QFont("Helvetica", 16, QFont.Bold))
        title_layout.addWidget(title)
        
        subtitle = QLabel(_("File Management"))
        subtitle.setFont(QFont("Helvetica", 10))
        subtitle.setStyleSheet("color: gray;")
        title_layout.addWidget(subtitle)
        
        sidebar_layout.addWidget(title_section)
        
        # Action buttons in a frame
        actions_frame = QFrame()
        actions_frame.setObjectName("actionsFrame")
        actions_layout = QVBoxLayout(actions_frame)
        actions_layout.setSpacing(10)
        
        self.toggle_theme_btn = QPushButton(_("Toggle Theme"))
        self.toggle_theme_btn.setIcon(self.style().standardIcon(QStyle.SP_DesktopIcon))
        self.toggle_theme_btn.clicked.connect(self.toggle_theme)
        actions_layout.addWidget(self.toggle_theme_btn)
        
        self.test_runner_btn = QPushButton(_("Run tests"))
        self.test_runner_btn.setIcon(self.style().standardIcon(QStyle.SP_FileDialogListView))
        self.test_runner_btn.clicked.connect(self.run_tests)
        actions_layout.addWidget(self.test_runner_btn)
        
        self.run_btn = QPushButton(_("Run Operations"))
        self.run_btn.setIcon(self.style().standardIcon(QStyle.SP_MediaPlay))
        # clicked passes a checked bool, which run() would take as its configs argument.
        self.run_btn.clicked.connect(lambda: self.run())
        actions_layout.addWidget(self.run_btn)

        self.config_editor_btn = QPushButton(_("Edit Configs"))
        self.config_editor_btn.setIcon(self.style().standardIcon(QStyle.SP_FileDialogDetailedView))
        self.config_editor_btn.clicked.connect(self.open_config_editor)
        actions_layout.addWidget(self.config_editor_btn)

        self.path_replace_btn = QPushButton(_("Replace Paths"))
        self.path_replace_btn.setIcon(self.style().standardIcon(QStyle.SP_DirLinkIcon))
        self.path_replace_btn.setToolTip(_("Change or remove a directory path in all config files at once."))
        self.path_replace_btn.clicked.connect(self.open_path_replace)
        actions_layout.addWidget(self.path_replace_btn)

        self.history_btn = QPushButton(_("Job History"))
        self.history_btn.setIcon(self.style().standardIcon(QStyle.SP_BrowserReload))
        self.history_btn.clicked.connect(self.open_batch_history)
        actions_layout.addWidget(self.history_btn)

        # An app setting, kept apart from the per-run Operation Settings.
        idle_row = QHBoxLayout()
        idle_row.addWidget(QLabel(_("Idle shutdown")))
        self.inactivity_timeout_spin = QSpinBox()
        self.inactivity_timeout_spin.setRange(1, 24 * 60)
        self.inactivity_timeout_spin.setSuffix(_(" min"))
        self.inactivity_timeout_spin.setToolTip(_("Close the UI after this many minutes without keyboard or mouse activity."))
        self.inactivity_timeout_spin.valueChanged.connect(self._on_inactivity_timeout_changed)
        idle_row.addWidget(self.inactivity_timeout_spin)
        actions_layout.addLayout(idle_row)
        
        sidebar_layout.addWidget(actions_frame)
        
        # Search box
        search_frame = QFrame()
        search_frame.setObjectName("searchFrame")
        search_layout = QVBoxLayout(search_frame)
        
        search_label = QLabel(_("Search Configurations"))
        search_label.setFont(QFont("Helvetica", 10, QFont.Bold))
        search_layout.addWidget(search_label)
        
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(_("Type to filter..."))
        self.search_input.textChanged.connect(self.filter_configs)
        search_layout.addWidget(self.search_input)
        
        sidebar_layout.addWidget(search_frame)
        
        # Config checkboxes container with title
        config_section = QWidget()
        config_layout = QVBoxLayout(config_section)
        config_layout.setSpacing(10)
        
        config_header = QLabel(_("Available Configurations"))
        config_header.setFont(QFont("Helvetica", 10, QFont.Bold))
        config_layout.addWidget(config_header)
        
        self.config_scroll = QScrollArea()
        self.config_scroll.setWidgetResizable(True)
        self.config_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.config_scroll.setObjectName("configScroll")
        
        config_container = QWidget()
        self.config_layout = QVBoxLayout(config_container)
        self.config_layout.setSpacing(8)
        self.config_scroll.setWidget(config_container)
        
        config_layout.addWidget(self.config_scroll)
        sidebar_layout.addWidget(config_section)
        
        parent_layout.addWidget(sidebar)
        
    def _create_main_content(self, parent_layout):
        """Create the main content area"""
        main_content = QWidget()
        main_content.setObjectName("mainContent")
        main_layout = QVBoxLayout(main_content)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(12)
        
        self._create_header_section(main_layout)
        self._create_options_section(main_layout)
        self._create_progress_section(main_layout)
        self._create_log_section(main_layout)
        
        parent_layout.addWidget(main_content)
        
    def _create_header_section(self, parent_layout):
        """Create the header section with title and description"""
        header = QWidget()
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(2)
        
        title = QLabel(_("File Management Dashboard"))
        title.setFont(QFont("Helvetica", 18, QFont.Bold))
        header_layout.addWidget(title)
        
        description = QLabel(_("Configure and run file management operations with ease. Select configurations from the sidebar and customize options below."))
        description.setWordWrap(True)
        description.setFont(QFont("Helvetica", 9))
        description.setStyleSheet("color: gray;")
        header_layout.addWidget(description)
        
        parent_layout.addWidget(header)
        
    def _create_options_section(self, parent_layout):
        """Create the options section with checkboxes"""
        options_frame = QFrame()
        options_frame.setObjectName("optionsFrame")
        options_frame.setFrameStyle(QFrame.StyledPanel)
        options_layout = QVBoxLayout(options_frame)
        options_layout.setSpacing(8)
        
        options_title = QLabel(_("Operation Settings"))
        options_title.setFont(QFont("Helvetica", 12, QFont.Bold))
        options_layout.addWidget(options_title)
        
        # Configuration options in a grid
        options_grid = QGridLayout()
        options_grid.setHorizontalSpacing(15)
        options_grid.setVerticalSpacing(6)
        
        self.recur_check = QCheckBox(_("Recur Selected Actions"))
        self.recur_check.stateChanged.connect(self.set_recurring_action)
        options_grid.addWidget(self.recur_check, 0, 0)
        
        self.test_check = QCheckBox(_("Test Mode"))
        self.test_check.stateChanged.connect(lambda: self.schedule_store_ui_settings())
        options_grid.addWidget(self.test_check, 0, 1)
        
        self.skip_confirm_check = QCheckBox(_("Skip Confirmations"))
        self.skip_confirm_check.stateChanged.connect(lambda: self.schedule_store_ui_settings())
        options_grid.addWidget(self.skip_confirm_check, 1, 0)
        
        self.only_observers_check = QCheckBox(_("Only Observers"))
        self.only_observers_check.stateChanged.connect(lambda: self.schedule_store_ui_settings())
        options_grid.addWidget(self.only_observers_check, 1, 1)

        self.persist_definition_caches_check = QCheckBox(
            _("Persist YAML definition caches between batch runs")
        )
        self.persist_definition_caches_check.setToolTip(
            _(
                "Unchecked (default): at each run, clear filename_mapping_functions and "
                "filetype_definitions registries before loading configs in this run. "
                "Checked: keep definitions from earlier runs in this session (legacy)."
            )
        )
        self.persist_definition_caches_check.stateChanged.connect(
            lambda: self.schedule_store_ui_settings()
        )
        options_grid.addWidget(self.persist_definition_caches_check, 2, 0)

        self.skip_missing_locations_check = QCheckBox(
            _("Run actions even if some directories are missing")
        )
        self.skip_missing_locations_check.setToolTip(
            _(
                "Applies to renamer and trash remover mappings. Checked: a mapping skips "
                "directories that are not found and runs on the others. It still fails if "
                "none of its directories are found. Unchecked (default): a missing directory "
                "fails the whole mapping."
            )
        )
        self.skip_missing_locations_check.stateChanged.connect(
            lambda: self.schedule_store_ui_settings()
        )
        options_grid.addWidget(self.skip_missing_locations_check, 2, 1)

        options_layout.addLayout(options_grid)
        parent_layout.addWidget(options_frame)
        
    def _create_progress_section(self, parent_layout):
        """One row: the status text, and the progress bar while a run reports progress."""
        progress_frame = QFrame()
        progress_frame.setObjectName("progressFrame")
        progress_frame.setFrameStyle(QFrame.StyledPanel)
        progress_layout = QHBoxLayout(progress_frame)
        progress_layout.setSpacing(12)
        
        progress_title = QLabel(_("Operation Status"))
        progress_title.setFont(QFont("Helvetica", 10, QFont.Bold))
        progress_layout.addWidget(progress_title)
        
        self.status_label = QLabel(_("Ready"))
        self.status_label.setFont(QFont("Helvetica", 10))
        progress_layout.addWidget(self.status_label, 1)
        
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setFixedWidth(200)
        progress_layout.addWidget(self.progress_bar)
        
        parent_layout.addWidget(progress_frame)

    def _create_log_section(self, parent_layout):
        """The live log view, taking the height the sections above leave."""
        self.log_panel = LogPanel()
        self.log_panel.level_changed.connect(lambda _level: self.schedule_store_ui_settings())
        parent_layout.addWidget(self.log_panel, 1)
        self.log_panel.attach()
        
    def apply_theme(self, is_dark: bool):
        """Apply the selected theme to the application"""
        self.is_dark_theme = is_dark
        radius = getattr(self, '_frameless_corner_radius', 10)
        # ThemeManager handles all styling including title bar and rounded corners
        ThemeManager.apply_theme(QApplication.instance(), is_dark, corner_radius=radius)
        # Apply theme to custom title bar
        self.apply_frameless_theme(is_dark)

    def toggle_theme(self):
        """Toggle between light and dark themes"""
        self.apply_theme(not self.is_dark_theme)
        self.toast(
            _("Theme switched to dark.") if self.is_dark_theme else _("Theme switched to light.")
        )
        self.schedule_store_ui_settings()

    def setup_connections(self):
        """Set up signal/slot connections"""
        # TODO: Implement signal connections
        
    def load_configs(self):
        """Load initial configurations"""
        self.batch_args.setup_configs(recache=False)
        self.filtered_configs = deepcopy(self.batch_args.configs)
        self.sync_config_widgets()
        self._apply_config_filter_visibility()

    @staticmethod
    def _config_matches_filter(path: str, text: str) -> bool:
        text = text.strip()
        if not text:
            return True
        basename = os.path.basename(os.path.normpath(path))
        return text.lower() in basename.lower()

    @staticmethod
    def _config_display_name(path: str) -> str:
        return os.path.basename(os.path.normpath(path))

    def _update_filtered_configs(self, text: str) -> None:
        if not text.strip():
            self.filtered_configs = deepcopy(self.batch_args.configs)
        else:
            self.filtered_configs = {
                path: self.batch_args.configs[path]
                for path in self.batch_args.configs
                if self._config_matches_filter(path, text)
            }

    def _apply_config_filter_visibility(self) -> None:
        for path, checkbox in self._config_checkboxes.items():
            checkbox.setVisible(self._config_matches_filter(path, self.filter_text))

    def sync_config_widgets(self):
        """Ensure one stable checkbox per config; add/remove only when configs change."""
        for path in list(self._config_checkboxes):
            if path not in self.batch_args.configs:
                checkbox = self._config_checkboxes.pop(path)
                self.config_layout.removeWidget(checkbox)
                checkbox.deleteLater()

        sorted_paths = sorted(self.batch_args.configs)
        for index, config in enumerate(sorted_paths):
            will_run = self.batch_args.configs[config]
            checkbox = self._config_checkboxes.get(config)
            if checkbox is None:
                checkbox = QCheckBox(self._config_display_name(config))
                checkbox.setToolTip(config)
                checkbox.stateChanged.connect(
                    lambda state, c=config: self.toggle_config(c, state)
                )
                self._config_checkboxes[config] = checkbox
            else:
                layout_index = self.config_layout.indexOf(checkbox)
                if layout_index != index:
                    self.config_layout.removeWidget(checkbox)
                    self.config_layout.insertWidget(index, checkbox)

            checkbox.blockSignals(True)
            checkbox.setChecked(will_run if will_run is not None else False)
            checkbox.blockSignals(False)

            if self.config_layout.indexOf(checkbox) < 0:
                self.config_layout.insertWidget(index, checkbox)

    def add_config_widgets(self):
        """Backward-compatible alias: sync widgets then apply the current filter."""
        self.sync_config_widgets()
        self._apply_config_filter_visibility()
        
    def setup_server(self):
        """Initialize the server component"""
        server = RefacDirServer(self.server_run_callback)
        try:
            Utils.start_thread(server.start)
            logger.info("Server started successfully")
            return server
        except Exception as e:
            logger.error(f"Failed to start server: {e}")
        return None
        
    def server_run_callback(self, args):
        """Handle server callbacks"""
        if len(args) > 0:
            logger.info(f"Server callback received with args: {args}")
            self.update()
        self.run()
        return {}

    def filter_configs(self, text: str):
        """Filter configurations based on search text (show/hide existing checkboxes)."""
        self.filter_text = text
        self._update_filtered_configs(text)
        self._apply_config_filter_visibility()

    def toggle_config(self, config: str, state: int):
        """Handle config checkbox state changes"""
        if config in self.filtered_configs:
            will_run = Qt.CheckState(state) == Qt.CheckState.Checked
            self.filtered_configs[config] = will_run
            self.batch_args.update_config_state(config, will_run)
            BatchArgs.write_will_run_to_file(config, will_run)
            logger.info(f"Config {config} set to {will_run}")
            self.schedule_store_ui_settings()

    def run(self, configs: dict = None):
        """Run the selected operations, or only *configs* when given."""
        run_id = JobQueue.new_run_id()
        if configs is not None:
            self._run_overrides[run_id] = {"configs": dict(configs)}
        if self.job_queue.job_running or self.progress_bar.isVisible():
            try:
                self.job_queue.add(run_id)
                logger.info(f"Batch run queued (already running): {run_id}")
            except Exception as exc:
                self._run_overrides.pop(run_id, None)
                self.alert(_("Queue full"), localized_str(exc), "error")
                return run_id
            return run_id

        self._start_batch_run(run_id)
        return run_id

    def _start_batch_run(self, run_id: str = None):
        """Start a batch run (or continue draining the job queue)."""
        run_id = self.job_queue.begin(run_id)
        overrides = self._run_overrides.pop(run_id, {})

        run_args = BatchArgs(
            recache_configs=False,
            configs=dict(overrides.get("configs", self.filtered_configs)),
        )
        run_args.test = overrides.get("test", self.test_check.isChecked())
        run_args.skip_confirm = overrides.get("skip_confirm", self.skip_confirm_check.isChecked())
        run_args.only_observers = overrides.get("only_observers", self.only_observers_check.isChecked())
        run_args.persist_definition_caches_across_batch_runs = (
            self.persist_definition_caches_check.isChecked()
        )
        run_args.skip_missing_locations = self.skip_missing_locations_check.isChecked()
        run_args.duplicate_policy = overrides.get("duplicate_policy")
        run_args.app_actions = self._mcp_run_app_actions if overrides.get("mcp") else self.app_actions
        self._running_batch_args = run_args

        # Show progress bar
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.status_label.setText(_("Running operations..."))
        self._inactivity_shutdown.pause()

        # Run operations in background
        def run_async():
            try:
                main(run_args)
            except Exception as e:
                self.alert(_("Error"), localized_str(e), "error")
                self.status_label.setText(_("Operation failed"))
            finally:
                QTimer.singleShot(0, self._finish_batch_run)

        Utils.start_thread(run_async)

    def _finish_batch_run(self):
        """Reset UI state after a background batch run (main thread)."""
        self._running_batch_args = None
        self.job_queue.finish()
        self.status_label.setText(_("Ready"))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self._inactivity_shutdown.resume()

        next_run_id = self.job_queue.take()
        if next_run_id is not None:
            QTimer.singleShot(0, lambda: self._start_batch_run(next_run_id))

    # ------------------------------------------------------------------
    # Entry points for the MCP front end
    # ------------------------------------------------------------------
    def run_on_gui_thread(self, func, timeout: float = 30.0):
        """Run *func* on the GUI thread and return what it returned.

        The MCP server answers on its own thread, and most of what a session
        reaches here is window state. Same shape as review_duplicates: hand the
        work over by signal and wait on an Event.

        The timeout is the difference. That callback waits forever because a
        person is expected to answer it; this one can be blocked behind a modal
        dialog the user has open, and a client waiting on a socket deserves a
        failure rather than a call that never returns.
        """
        if QThread.currentThread() is QApplication.instance().thread():
            return func()

        context = {"func": func, "event": threading.Event(), "result": None, "error": None}
        self.mcp_call_signal.emit(context)
        if not context["event"].wait(timeout):
            raise TimeoutError(
                f"the interface did not answer within {timeout:g}s; it may be "
                "waiting on a dialog"
            )
        if context["error"] is not None:
            raise context["error"]
        return context["result"]

    def _handle_mcp_call(self, context: dict):
        """Run one marshalled call on the GUI thread."""
        try:
            context["result"] = context["func"]()
        except Exception as exc:
            context["error"] = exc
        finally:
            context["event"].set()

    def start_mcp_run(self, test: bool, only_observers: bool, duplicate_policy: str = "cancel") -> str:
        """Accept a run from the MCP front end and return its id. GUI thread only.

        Confirmation is forced off: the MCP client approved the run before
        starting it. An action whose YAML insists on confirming is declined
        rather than asked about in the window.
        """
        run_id = JobQueue.new_run_id()
        self._run_overrides[run_id] = {
            "test": bool(test),
            "only_observers": bool(only_observers),
            "skip_confirm": True,
            "duplicate_policy": duplicate_policy,
            "mcp": True,
        }
        if self.job_queue.job_running or self.progress_bar.isVisible():
            try:
                self.job_queue.add(run_id)
            except Exception:
                del self._run_overrides[run_id]
                raise
            logger.info(f"MCP batch run queued: {run_id}")
            return run_id
        self._start_batch_run(run_id)
        return run_id

    def cancel_batch_runs(self) -> dict:
        """Drop every queued run and ask the one in flight to stop. GUI thread only.

        The running batch stops at its next config, action or mapping; the
        mapping in progress finishes first.
        """
        status = self.job_queue.status()
        self.job_queue.cancel()
        # Every remaining entry belongs to a queued run; a started one had its
        # flags popped when it began.
        self._run_overrides.clear()
        cancelled_running = None
        if self._running_batch_args is not None:
            self._running_batch_args.cancel_event.set()
            cancelled_running = status["running_id"]
            logger.info(f"Cancellation requested for batch run {cancelled_running}")
        return {"cancelled_queued": status["queued"], "cancelled_running": cancelled_running}
        
    def _on_inactivity_timeout_changed(self, minutes: int):
        """Apply idle shutdown timeout from the operation settings control."""
        self._inactivity_shutdown.set_timeout_minutes(minutes)
        self.schedule_store_ui_settings()

    def set_recurring_action(self, state: int):
        """Handle recurring action checkbox state changes"""
        self.recurring_action_config.set(Qt.CheckState(state) == Qt.CheckState.Checked)
        if self.recurring_action_config.is_running:
            self.skip_confirm_check.setChecked(True)
            start_thread(self.run_recurring_actions)
        self.schedule_store_ui_settings()
            
    @periodic("recurring_action_config")
    async def run_recurring_actions(self, **kwargs):
        self.run()
        
    def run_tests(self):
        """Open the in-app pytest runner (tests start when the user runs them there)."""
        test_window = TestResultsWindow(self)
        test_window.show()

    def open_config_editor(self):
        """Open (or focus) the config editor window."""
        if self._config_editor_window is None:
            self._config_editor_window = ConfigEditorWindow(
                parent=self,
                app_actions=self.app_actions,
            )
            self._config_editor_window.config_saved.connect(self._on_config_saved)
        # If the sidebar filter narrows to one config, load it directly in editor.
        if len(self.filtered_configs) == 1:
            selected_config = next(iter(self.filtered_configs.keys()))
            self._config_editor_window.load_config(selected_config)
        self._config_editor_window.show()
        self._config_editor_window.raise_()
        self._config_editor_window.activateWindow()

    def open_path_replace(self):
        """Open (or focus) the Replace Paths dialog."""
        if self._path_replace_dialog is None:
            self._path_replace_dialog = PathReplaceDialog(
                self,
                is_run_active=lambda: self.job_queue.job_running or self.progress_bar.isVisible(),
                unsaved_configs=self._configs_with_unsaved_edits,
                on_applied=self._on_paths_replaced,
            )
        self._path_replace_dialog.show()
        self._path_replace_dialog.raise_()
        self._path_replace_dialog.activateWindow()

    def _configs_with_unsaved_edits(self) -> set:
        editor = self._config_editor_window
        if editor is not None and editor.current_config_path and editor.has_unsaved_changes():
            return {editor.current_config_path}
        return set()

    def _on_paths_replaced(self, changed: list):
        """Reload config state, and the open editor unless it has unsaved edits."""
        self._refresh_configs()
        editor = self._config_editor_window
        if editor is not None and editor.current_config_path and not editor.has_unsaved_changes():
            editor.reload_current_config()

    def open_batch_history(self):
        """Open (or focus) the batch job history window."""
        if self._batch_history_window is None:
            self._batch_history_window = BatchHistoryWindow(parent=self)
        self._batch_history_window.show()
        self._batch_history_window.raise_()
        self._batch_history_window.activateWindow()

    def _on_config_saved(self, config_path: str):
        """Notify the user after a config save (refresh already ran via editor reload)."""
        logger.info(f"Config saved from editor: {config_path}")
        self.toast(_("Config saved: {0}").format(config_path))

    def refresh_configs(self):
        """Thread-safe config refresh callback for app actions."""
        if QThread.currentThread() is QApplication.instance().thread():
            self._refresh_configs()
        else:
            self.refresh_configs_signal.emit()

    def _refresh_configs(self):
        """Reload batch config states and refresh config list UI."""
        try:
            current = dict(self.batch_args.configs)
            self.batch_args.setup_configs(recache=True)
            merged = dict(self.batch_args.configs)
            # Keep the user's in-session selection for configs that already existed;
            # newly discovered configs keep the default from setup_configs.
            for path in merged:
                if path in current:
                    merged[path] = current[path]
            self.batch_args.configs = merged
            self.sync_config_widgets()
            self._update_filtered_configs(self.filter_text)
            self._apply_config_filter_visibility()
            logger.info("Config list refreshed.")
        except Exception as exc:
            logger.error(f"Failed refreshing configs: {exc}")

    def review_duplicates(self, payload: dict):
        """Thread-safe duplicate review callback for backend operations."""
        if QThread.currentThread() is QApplication.instance().thread():
            return self._show_duplicate_review(payload)

        context = {
            "event": threading.Event(),
            "result": {"action": "cancel", "files": []},
        }
        self.review_duplicates_signal.emit(payload, context)
        context["event"].wait()
        return context["result"]

    def _handle_review_duplicates_request(self, payload: dict, context: dict):
        """Handle duplicate review request on UI thread."""
        try:
            context["result"] = self._show_duplicate_review(payload)
        except Exception as exc:
            logger.error(f"Duplicate review UI failed: {exc}")
            context["result"] = {"action": "cancel", "files": []}
        finally:
            context["event"].set()

    def confirm(self, title: str, message: str, details=None, acknowledgement=None) -> bool:
        """Ask the person to confirm an action. Thread-safe: from the batch
        worker thread it marshals to the GUI thread and waits for the answer."""
        request = {
            "title": title,
            "message": message,
            "details": details,
            "acknowledgement": acknowledgement,
        }
        if QThread.currentThread() is QApplication.instance().thread():
            return self._show_confirm_dialog(request)

        self.progress_text(_("Waiting for confirmation: {0}").format(title))
        context = {"event": threading.Event(), "result": False}
        self.confirm_signal.emit(request, context)
        context["event"].wait()
        return context["result"]

    def _handle_confirm_request(self, request: dict, context: dict):
        """Show a confirmation requested from the worker thread (GUI thread)."""
        try:
            context["result"] = self._show_confirm_dialog(request)
        except Exception as exc:
            logger.error(f"Confirmation dialog failed: {exc}")
            context["result"] = False
        finally:
            context["event"].set()

    def _show_confirm_dialog(self, request: dict) -> bool:
        """Yes/No, defaulting to No; closing the dialog answers No. With an
        acknowledgement, Yes stays disabled until its checkbox is ticked."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(request["title"])
        box.setText(request["message"])
        if request["details"]:
            box.setDetailedText(request["details"])
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        box.setEscapeButton(QMessageBox.No)
        if request["acknowledgement"]:
            yes_button = box.button(QMessageBox.Yes)
            yes_button.setEnabled(False)
            checkbox = QCheckBox(request["acknowledgement"])
            checkbox.toggled.connect(yes_button.setEnabled)
            box.setCheckBox(checkbox)
        box.exec()
        return box.clickedButton() is box.button(QMessageBox.Yes)

    def _decline_for_mcp_run(self, title: str, message: str, details=None, acknowledgement=None) -> bool:
        logger.info(f'Declined confirmation "{title}" for an MCP run: MCP runs do not ask in the window')
        return False

    def _show_duplicate_review(self, payload: dict) -> dict:
        if payload.get("total_duplicate_files", 0) == 0:
            return {"action": "cancel", "files": []}
        return run_duplicate_review_dialog(self, payload)
        
    def run_config(self, config: str):
        """Run one config, leaving the filtered selection unchanged.

        Returns the run id, or None if nothing was started.
        """
        if config not in self.batch_args.configs:
            self.alert(_("Error"), _("Config not found: {0}").format(config), "error")
            return
        # run_config_file skips a YAML that says will_run: false, so an
        # unchecked config would be a silent no-op.
        if not self.batch_args.configs[config]:
            self.alert(
                _("Config not enabled"),
                _("Check {0} to run it.").format(self._config_display_name(config)),
                "warning",
            )
            return
        return self.run(configs={config: True})

    def toast(self, message: str):
        """Show a toast notification"""
        self._toast.show_message(message)

    def _notify_source_drift(self, detail: str):
        """Tell the user this build no longer matches its source checkout
        (slot for source_drift_signal). *detail* is already in the log."""
        self._toast.show_message(
            _("This build differs from its source checkout. Details are in the log."), duration=8000,
        )

    def alert(self, title: str, message: str, kind: str = "info"):
        """Show an alert dialog (thread-safe: marshals to main thread if needed)."""
        if kind not in ("error", "warning", "info"):
            raise ValueError("Unsupported alert kind.")
        logger.info(f"Alert - Title: \"{title}\" Message: {message}")
        if QThread.currentThread() is QApplication.instance().thread():
            self._show_alert(title, message, kind)
        else:
            self.alert_signal.emit(title, message, kind)

    def _show_alert(self, title: str, message: str, kind: str):
        """Show an alert dialog on the main thread (slot for alert_signal)."""
        if kind == "error":
            QMessageBox.critical(self, title, message)
        elif kind == "warning":
            QMessageBox.warning(self, title, message)
        else:
            QMessageBox.information(self, title, message)
        
    def restore_ui_settings(self):
        """Restore UI settings from app_info_cache"""
        try:
            # Restore theme preference
            cached_theme = app_info_cache.get_ui_theme(default=True)
            if cached_theme != self.is_dark_theme:
                self.apply_theme(cached_theme)
            
            # Restore operation settings (checkboxes)
            operation_settings = app_info_cache.get_operation_settings()
            self.recur_check.setChecked(operation_settings.get('recur', False))
            self.test_check.setChecked(operation_settings.get('test_mode', False))
            self.skip_confirm_check.setChecked(operation_settings.get('skip_confirm', False))
            self.only_observers_check.setChecked(operation_settings.get('only_observers', False))
            self.persist_definition_caches_check.setChecked(
                operation_settings.get('persist_definition_caches_across_batch_runs', False)
            )
            # 'skip_missing_renamer_locations' is the key from when the option
            # covered renamers only.
            self.skip_missing_locations_check.setChecked(
                operation_settings.get(
                    'skip_missing_locations',
                    operation_settings.get('skip_missing_renamer_locations', False),
                )
            )
            timeout_minutes = operation_settings.get(
                'inactivity_shutdown_timeout_minutes',
                DEFAULT_INACTIVITY_TIMEOUT_MINUTES,
            )
            self.inactivity_timeout_spin.blockSignals(True)
            self.inactivity_timeout_spin.setValue(timeout_minutes)
            self.inactivity_timeout_spin.blockSignals(False)
            self._inactivity_shutdown.set_timeout_minutes(timeout_minutes)
            self.log_panel.set_level(operation_settings.get('log_panel_level', logging.INFO))
            
            # Restore selected configurations
            cached_configs = app_info_cache.get_selected_configs()
            if cached_configs:
                # Update configs dict with cached selections
                for config_path, enabled in cached_configs.items():
                    if config_path in self.batch_args.configs:
                        self.batch_args.configs[config_path] = enabled
                        self.filtered_configs[config_path] = enabled
                        BatchArgs.write_will_run_to_file(config_path, enabled)
                self.sync_config_widgets()
                self._apply_config_filter_visibility()
            
            # Restore search filter text (optional - might be annoying)
            # Uncomment if you want to restore search text:
            # cached_filter = app_info_cache.get_search_filter()
            # if cached_filter:
            #     self.filter_text = cached_filter
            #     self.search_input.setText(cached_filter)
            #     self.filter_configs(cached_filter)
            
            logger.debug("UI settings restored from app_info_cache")
        except Exception as e:
            logger.error(f"Error restoring UI settings: {e}")
    
    def schedule_store_ui_settings(self):
        """Debounce persisting UI settings and config checkbox state to the cache."""
        self._ui_settings_store_timer.start(_UI_SETTINGS_STORE_DEBOUNCE_MS)

    def flush_store_ui_settings(self):
        """Persist UI settings immediately (e.g. on window close)."""
        if self._ui_settings_store_timer.isActive():
            self._ui_settings_store_timer.stop()
        self.store_ui_settings()

    def store_ui_settings(self):
        """Snapshot current UI state into app_info_cache and write to disk."""
        try:
            # Save theme preference
            app_info_cache.set_ui_theme(self.is_dark_theme)
            
            # Save operation settings
            operation_settings = {
                'recur': self.recur_check.isChecked(),
                'test_mode': self.test_check.isChecked(),
                'skip_confirm': self.skip_confirm_check.isChecked(),
                'only_observers': self.only_observers_check.isChecked(),
                'persist_definition_caches_across_batch_runs': self.persist_definition_caches_check.isChecked(),
                'skip_missing_locations': self.skip_missing_locations_check.isChecked(),
                'inactivity_shutdown_timeout_minutes': self.inactivity_timeout_spin.value(),
                'log_panel_level': self.log_panel.level(),
            }
            app_info_cache.set_operation_settings(operation_settings)
            
            # Save all config states so explicit off-selections survive restarts
            app_info_cache.set_selected_configs(dict(self.batch_args.configs))
            
            # Save search filter text (optional)
            # app_info_cache.set_search_filter(self.filter_text)
            
            # Persist to disk (handles credential errors gracefully)
            app_info_cache.store()
            
            logger.debug("UI settings saved to app_info_cache")
        except Exception as e:
            # Log but don't raise - UI settings save failures shouldn't crash the app
            error_str = str(e)
            error_repr = repr(e)
            
            # Check for Windows Credential Manager errors
            is_cred_error = (
                'CredRead' in error_str or 
                'CredRead' in error_repr or
                'Element not found' in error_str or 
                '1168' in error_str or
                (isinstance(e, tuple) and len(e) >= 2 and 'CredRead' in str(e[1]))
            )
            
            if is_cred_error:
                logger.debug(f"Credential manager error saving UI settings (likely first run): {e}")
            else:
                logger.error(f"Error saving UI settings: {e}")
    
    def closeEvent(self, event):
        """Handle window close event"""
        self._inactivity_shutdown.stop()
        self.flush_store_ui_settings()
        self.log_panel.detach()
        
        if self.server is not None:
            try:
                self.server.stop()
                logger.info("Server stopped successfully")
            except Exception as e:
                logger.error(f"Error stopping server: {e}")
        # Call parent closeEvent to save window geometry
        super().closeEvent(event)
        if event.isAccepted():
            self.closed_signal.emit()

    def keyPressEvent(self, event):
        """Handle keyboard events"""
        # Handle Shift+R for running operations
        if event.key() == Qt.Key_R and event.modifiers() & Qt.ShiftModifier:
            self.run()
            return
            
        # Handle Enter for running filtered config
        if event.key() == Qt.Key_Return or event.key() == Qt.Key_Enter:
            if self.filter_text.strip():
                if len(self.filtered_configs) == 1:
                    config = next(iter(self.filtered_configs))
                    self.run_config(config)
                else:
                    self.run()
            return
            
        # Handle Backspace for filtering
        if event.key() == Qt.Key_Backspace:
            if self.filter_text:
                self.filter_text = self.filter_text[:-1]
                self.filter_configs(self.filter_text)
            return
            
        # Handle regular text input for filtering
        if event.text():
            self.filter_text += event.text()
            self.filter_configs(self.filter_text)
    

    def progress_text(self, text: str):
        """Update the progress status text (thread-safe)"""
        self.progress_text_signal.emit(text)
        
    def _progress_text(self, text: str):
        """Handle progress text update on main thread"""
        self.status_label.setText(text)
        
    def progress_bar_update(self, context: str, percent_complete: float):
        """Update the progress bar with completion percentage (thread-safe)"""
        self.progress_bar_update_signal.emit(percent_complete)
        
    def _progress_bar_update(self, percent_complete: float):
        """Handle progress bar update on main thread"""
        if not self.progress_bar.isVisible():
            self.progress_bar.setVisible(True)
        self.progress_bar.setValue(int(percent_complete * 100))
        
    def progress_bar_reset(self):
        """Reset the progress bar and hide it (thread-safe)"""
        self.progress_bar_reset_signal.emit()
        
    def _progress_bar_reset(self):
        """Handle progress bar reset on main thread"""
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.status_label.setText(_("Ready"))


def _start_mcp_server(window):
    """Start the MCP server on a daemon thread, if configured.

    The session is resolved fresh on every tool call rather than captured here:
    the window can be closed while this thread is still alive, and a captured
    reference would go on answering for something that no longer exists.
    """
    from refacdir.server.mcp_server import MCPServerExtension
    from refacdir.ui.mcp_session_qt import QtMainWindowMCPSession

    def resolve_session():
        return QtMainWindowMCPSession(window) if window is not None else None

    threading.Thread(
        target=MCPServerExtension(session_resolver=resolve_session).start,
        daemon=True, name="mcp-server",
    ).start()


def _smoke_test(expect_oqs: bool = False) -> int:
    """Check that a build can start, without opening a window. Returns an exit code."""
    from PySide6.QtGui import QImageReader
    from refacdir.utils.smoke_test import SmokeTest

    smoke = SmokeTest()
    smoke.check_common(expect_oqs=expect_oqs)
    smoke.check_fault_log()
    # _start_mcp_server serves from the window when mcp_server_port is set.
    smoke.check_mcp()

    # The in-app test runner needs pytest, pytest-qt and the test tree.
    smoke.check_import("pytest", "pytest")
    smoke.check_import("pytest-qt", "pytestqt")
    smoke.check("test tree", os.path.isfile(resource_path("test", "conftest.py")))
    smoke.check("pytest.ini", os.path.isfile(resource_path("pytest.ini")))

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    install_qt_message_handler()
    qt_app = QApplication([])
    reader = QImageReader(package_path("ui", "assets", "refacdir_icon.svg"))
    can_read = reader.canRead()
    smoke.check("window icon (SVG image plugin)", can_read, "" if can_read else reader.errorString())
    with smoke.guarded("Qt messages logged"):
        smoke.check("Qt messages logged", qt_message_reaches_logging())
    qt_app.quit()
    return smoke.result()


def _exit_process(exit_code: int) -> None:
    """Exit once the event loop has finished, after flushing the filename
    pattern cache. The window's close has already stored the UI settings, and
    each batch stores its history when it finishes."""
    from refacdir.utils.persistent_pattern_cache import persistent_pattern_cache

    try:
        persistent_pattern_cache.flush()
    except Exception as e:
        logger.error(f"Could not flush the filename pattern cache on exit: {e}")
    sys.exit(exit_code)


if __name__ == "__main__":
    if "--smoke-test" in sys.argv[1:]:
        sys.exit(_smoke_test(expect_oqs="--expect-oqs" in sys.argv[1:]))
    logger.info(describe())
    try:
        logger.info(f"Fault log: {enable_fault_log()}")
    except OSError as e:
        logger.error(f"Could not open the fault log: {e}")
    install_qt_message_handler()
    window = None
    try:
        # Set up signal handlers for graceful shutdown
        def graceful_shutdown(signum, frame):
            logger.info("Caught signal, shutting down gracefully...")
            # Closing the window saves settings and quits the event loop.
            if window is not None:
                window.close()
            else:
                QApplication.quit()

        signal.signal(signal.SIGINT, graceful_shutdown)
        signal.signal(signal.SIGTERM, graceful_shutdown)
        
        # Create and run application
        app = QApplication([])
        _icon_path = package_path("ui", "assets", "refacdir_icon.svg")
        if os.path.exists(_icon_path):
            app.setWindowIcon(QIcon(_icon_path))
        window = MainWindow()
        # Closing the main window ends the app, even if another top-level
        # window (config editor, batch history) would keep the loop alive.
        window.closed_signal.connect(app.quit)
        window.show()
        _start_mcp_server(window)
        start_build_maintenance(UNPACK_DIR_PREFIX, on_drift=window.source_drift_signal.emit)
        exit_code = app.exec()
        logger.info("Event loop finished; exiting")
        _exit_process(exit_code)
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc() 