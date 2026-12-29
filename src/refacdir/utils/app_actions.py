"""The callback facade the Qt-free packages call back into a front end through.

Lives here rather than under ``refacdir/ui/`` so a caller with no display can import it:
``refacdir/ui/__init__.py`` pulls in PySide6, so any import of a module inside that
package drags Qt in with it. ``refacdir/utils/headless_app_actions.py`` builds
one of these with no GUI behind it.
"""
from typing import Callable, Dict, Any

class AppActions:
    REQUIRED_ACTIONS = {
        "toast",
        "alert",
        "progress_text",
        "progress_bar_update",
        "progress_bar_reset",
        "refresh_configs",
        "review_duplicates",
        "confirm",
        "get_batch_args",
    }
    
    def __init__(self, actions: Dict[str, Callable[..., Any]]):
        missing = self.REQUIRED_ACTIONS - set(actions.keys())
        if missing:
            raise ValueError(f"Missing required actions: {missing}")
        self._actions = actions
    
    def __getattr__(self, name):
        if name in self._actions:
            return self._actions[name]
        raise AttributeError(f"Action '{name}' not found")
