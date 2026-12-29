"""Requests sent per server: counted for the session and per day, with an
optional daily limit for servers on other machines (paid APIs).

For servers on other machines the daily counts are kept in a small JSON
file in the history directory, so a limit holds across restarts. Counts for
local servers, and all counts without a history directory, last for the
session only.
"""

from __future__ import annotations

import datetime
import json
import os
import threading
from typing import Callable, Dict, Optional, Tuple

from extensions.llm.errors import LLMUnavailable
from extensions.llm.settings import LLMSettings, is_remote_url
from refacdir.utils.logger import setup_logger
from refacdir.utils.translations import _

logger = setup_logger("llm.usage")

USAGE_FILE_NAME = "llm_usage.json"

_lock = threading.Lock()
_session: Dict[str, int] = {}
# Loaded per history directory: {day: {base_url: count}}, today only.
_daily: Dict[str, Dict[str, Dict[str, int]]] = {}
# Replaced in tests.
today: Callable[[], str] = lambda: datetime.date.today().isoformat()  # noqa: E731


def _path(history_dir: Optional[str]) -> Optional[str]:
    return os.path.join(history_dir, USAGE_FILE_NAME) if history_dir else None


def _day_counts(history_dir: Optional[str], day: str) -> Dict[str, int]:
    """Called with _lock held."""
    key = history_dir or ""
    loaded = _daily.get(key)
    if loaded is None or day not in loaded:
        counts: Dict[str, int] = {}
        path = _path(history_dir)
        if path and os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                stored = data.get(day) if isinstance(data, dict) else None
                if isinstance(stored, dict):
                    counts = {k: int(v) for k, v in stored.items() if isinstance(v, int)}
            except (OSError, ValueError) as e:
                logger.debug("Could not read %s: %s", path, e)
        loaded = {day: counts}
        _daily[key] = loaded
    return loaded[day]


def _save(history_dir: Optional[str], day: str, counts: Dict[str, int]) -> None:
    """Called with _lock held. Keeps today only."""
    path = _path(history_dir)
    if not path:
        return
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({day: counts}, f)
        os.replace(tmp, path)
    except OSError as e:
        logger.debug("Could not write %s: %s", path, e)


def counts(settings: LLMSettings) -> Tuple[int, int]:
    """(requests this session, requests today) to the settings' server."""
    url = settings.resolved_base_url
    with _lock:
        return _session.get(url, 0), _day_counts(settings.history_dir, today()).get(url, 0)


def record_request(settings: LLMSettings) -> None:
    """Count one request to the settings' server, first checking the daily
    limit. Raises LLMUnavailable once a server on another machine has had
    settings.daily_request_limit requests today."""
    url = settings.resolved_base_url
    day = today()
    with _lock:
        day_counts = _day_counts(settings.history_dir, day)
        used = day_counts.get(url, 0)
        limit = settings.daily_request_limit
        if limit and settings.is_remote and used >= limit:
            raise LLMUnavailable(
                _("The daily limit of {0} LLM requests to {1} is reached").format(limit, url)
            )
        day_counts[url] = used + 1
        _session[url] = _session.get(url, 0) + 1
        if settings.is_remote:
            remote = {u: n for u, n in day_counts.items() if is_remote_url(u)}
            _save(settings.history_dir, day, remote)


def reset_usage() -> None:
    """Forget the in-memory counts (tests)."""
    with _lock:
        _session.clear()
        _daily.clear()
