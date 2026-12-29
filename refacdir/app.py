"""The windowed app: starts it, or checks a build with ``--smoke-test``."""
import os
import signal
import sys
import threading
import traceback

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from refacdir.ui.main_window import MainWindow
from refacdir.ui.qt_message_log import install_qt_message_handler, qt_message_reaches_logging
from lib.app_paths import resource_path
from refacdir.utils.build_maintenance import start_build_maintenance
from refacdir.utils.crash_log import enable_fault_log
from refacdir.utils.package_files import package_path
from lib.logger import setup_logger
from refacdir.utils.unpack_cleanup import UNPACK_DIR_PREFIX
from refacdir.utils.version import describe

logger = setup_logger('ui')

# Held here so that both live until the interpreter exits. As locals of main()
# they would be released while it unwinds, possibly the application first, and Qt
# can crash on a widget that outlives its application.
_qt_app = None
_window = None


def _start_mcp_server(window):
    """Start the MCP server on a daemon thread, if configured.

    The session is resolved fresh on every tool call rather than captured here:
    the window can be closed while this thread is still alive, and a captured
    reference would go on answering for something that no longer exists.
    """
    from refacdir.server.mcp_server import MCPServerExtension
    from refacdir.ui.mcp_session import QtMainWindowMCPSession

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


def main() -> None:
    global _qt_app, _window
    if "--smoke-test" in sys.argv[1:]:
        sys.exit(_smoke_test(expect_oqs="--expect-oqs" in sys.argv[1:]))
    logger.info(describe())
    try:
        logger.info(f"Fault log: {enable_fault_log()}")
    except OSError as e:
        logger.error(f"Could not open the fault log: {e}")
    install_qt_message_handler()
    try:
        # Set up signal handlers for graceful shutdown
        def graceful_shutdown(signum, frame):
            logger.info("Caught signal, shutting down gracefully...")
            # Closing the window saves settings and quits the event loop.
            if _window is not None:
                _window.close()
            else:
                QApplication.quit()

        signal.signal(signal.SIGINT, graceful_shutdown)
        signal.signal(signal.SIGTERM, graceful_shutdown)
        
        # Create and run application
        _qt_app = QApplication([])
        _icon_path = package_path("ui", "assets", "refacdir_icon.svg")
        if os.path.exists(_icon_path):
            _qt_app.setWindowIcon(QIcon(_icon_path))
        _window = MainWindow()
        # Closing the main window ends the app, even if another top-level
        # window (config editor, batch history) would keep the loop alive.
        _window.closed_signal.connect(_qt_app.quit)
        _window.show()
        _start_mcp_server(_window)
        start_build_maintenance(UNPACK_DIR_PREFIX, on_drift=_window.source_drift_signal.emit)
        exit_code = _qt_app.exec()
        logger.info("Event loop finished; exiting")
        _exit_process(exit_code)
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()