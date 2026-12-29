"""The LLM server's API key, kept in the encrypted password store.

The key is stored together with the server it was entered for and handed out
for that server only, so editing the server address, in the settings dialog or
in config.json, never sends one server's key to another.
"""

from __future__ import annotations

import json
import threading
from typing import Optional, Tuple

from refacdir.utils.constants import AppInfo
from refacdir.utils.logger import setup_logger

logger = setup_logger("llm_api_key")

_PASSWORD_ID = "llm_api_key"

_lock = threading.Lock()
# (server, key) as stored, ("", "") when there is none; None before the first
# read. Decrypting is slow and every request asks for the key.
_cached: Optional[Tuple[str, str]] = None


def _read_store() -> Tuple[str, str]:
    from refacdir.utils.encryptor import retrieve_encrypted_password

    stored = retrieve_encrypted_password(AppInfo.SERVICE_NAME, AppInfo.APP_IDENTIFIER, _PASSWORD_ID)
    if not stored:
        return "", ""
    try:
        data = json.loads(stored)
        return str(data["server"]), str(data["key"])
    except (ValueError, KeyError, TypeError):
        logger.error("The stored LLM API key is unreadable; enter it again in the LLM settings")
        return "", ""


def get_api_key(server: str) -> str:
    """The key stored for *server*; empty if there is none or it belongs to
    another server."""
    global _cached
    with _lock:
        if _cached is None:
            _cached = _read_store()
        stored_server, key = _cached
    return key if stored_server == server else ""


def set_api_key(server: str, key: str) -> bool:
    """Store *key* for *server*, replacing any stored key; an empty *key*
    deletes it. False if the store could not be written."""
    global _cached
    from refacdir.utils.encryptor import delete_stored_password, store_encrypted_password

    key = key.strip()
    with _lock:
        try:
            if key:
                value = json.dumps({"server": server, "key": key})
                if not store_encrypted_password(
                        AppInfo.SERVICE_NAME, AppInfo.APP_IDENTIFIER, _PASSWORD_ID, value):
                    return False
            elif (_cached or _read_store()) != ("", ""):
                delete_stored_password(AppInfo.SERVICE_NAME, AppInfo.APP_IDENTIFIER, _PASSWORD_ID)
        except Exception as e:
            logger.error(f"Could not update the stored LLM API key: {e}")
            return False
        _cached = (server, key) if key else ("", "")
        return True


def forget_cached_api_key() -> None:
    """Read the store again on the next request."""
    global _cached
    with _lock:
        _cached = None
