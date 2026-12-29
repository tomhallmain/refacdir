"""SmartMainWindow saves and restores its geometry through the store it is given.

The windows are never shown, so nothing appears on the developer's screen.
"""

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

from lib.multi_display import SmartMainWindow
from lib.position_data import PositionData
from test.ui.conftest import destroy_widget

pytestmark = pytest.mark.ui


class _Store:
    def __init__(self, position=None):
        self.position = position
        self.calls = []

    def get_display_position(self):
        return self.position

    def set_display_position(self, window):
        self.calls.append("position")

    def set_virtual_screen_info(self, window):
        self.calls.append("screen")

    def store(self):
        self.calls.append("store")


def test_saved_geometry_is_restored_and_saved_on_close(qtbot):
    screen = QApplication.primaryScreen().geometry()
    store = _Store(PositionData(x=screen.x() + 40, y=screen.y() + 50, width=420, height=310))
    window = SmartMainWindow(geometry_store=store)

    window.restore_window_geometry()
    geometry = window.geometry()
    window.closeEvent(QCloseEvent())
    calls = list(store.calls)
    destroy_widget(window)

    assert (geometry.x(), geometry.y()) == (screen.x() + 40, screen.y() + 50)
    assert (geometry.width(), geometry.height()) == (420, 310)
    assert calls == ["position", "screen", "store"]


def test_a_window_without_a_store_is_centered(qtbot):
    window = SmartMainWindow()
    window.resize(400, 300)

    window.restore_window_geometry()
    geometry = window.geometry()
    destroy_widget(window)

    screen = QApplication.primaryScreen().geometry()
    assert geometry.x() == screen.x() + (screen.width() - geometry.width()) // 2
    assert geometry.y() == screen.y() + (screen.height() - geometry.height()) // 2
