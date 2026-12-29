"""Cross-thread cancellation of a running generation."""

from __future__ import annotations

import threading
from typing import Callable, List

from extensions.llm.errors import LLMGenerationCancelled


class CancelToken:
    """Set from any thread to stop a generation.

    A backend registers a closer (e.g. closing its open HTTP response) while a
    request is in flight; cancel() calls it so a blocking read returns
    immediately, and the backend checks is_cancelled between stream events.
    A token stays cancelled: use a new one per generation.
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._closers: List[Callable[[], None]] = []

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            closers = list(self._closers)
            self._closers.clear()
        for closer in closers:
            try:
                closer()
            except Exception:
                # The resource may already be closed by the generating thread.
                pass

    def register(self, closer: Callable[[], None]) -> Callable[[], None]:
        """Register *closer* to run on cancel() and return a function that
        unregisters it. If the token is already cancelled, *closer* runs now."""
        with self._lock:
            if not self._event.is_set():
                self._closers.append(closer)

                def unregister() -> None:
                    with self._lock:
                        if closer in self._closers:
                            self._closers.remove(closer)

                return unregister
        try:
            closer()
        except Exception:
            pass
        return lambda: None

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise LLMGenerationCancelled()

    def wait(self, timeout: float) -> bool:
        """Block up to *timeout* seconds; True if cancelled meanwhile."""
        return self._event.wait(timeout)
