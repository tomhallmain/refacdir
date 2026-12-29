"""Builds the LLM settings and the shared client from config.json.

extensions.llm takes its settings as an argument; this module is the one
place that reads the llm_* config keys for it.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Optional, Tuple

from extensions.llm import LLMClient, LLMSettings, LLMUnavailable, reset_shared_state
from extensions.llm.settings import BACKEND_ANTHROPIC, BACKEND_OLLAMA, BACKEND_OPENAI_COMPATIBLE
from refacdir.config import config
from refacdir.llm.api_key import get_api_key
from refacdir.utils.cache_paths import refacdir_cache_dir
from refacdir.utils.translations import _

# The backends that answer text prompts; the package's audio backend does not.
TEXT_BACKENDS = (BACKEND_OLLAMA, BACKEND_OPENAI_COMPATIBLE, BACKEND_ANTHROPIC)

# Used with Ollama when no model is configured. Other servers need not have a
# model of this name; there a blank model means the first one listed.
DEFAULT_OLLAMA_MODEL = "deepseek-r1:14b"

# Failure counts and the history file are kept under this key.
STATE_KEY = "config_draft"

# Names the application to LLM servers, including hosted ones.
USER_AGENT = "RefacDir"

_client_lock = threading.Lock()
_client: Optional[Tuple[LLMSettings, LLMClient]] = None


def server_id(settings: LLMSettings) -> str:
    """Identifies the server an API key belongs to."""
    return f"{settings.backend} {settings.resolved_base_url}"


def llm_settings_from_config(config_obj=None, **overrides) -> LLMSettings:
    """*overrides* replace single LLMSettings fields. The API key follows from
    the resulting server unless it is overridden too.

    Raises LLMUnavailable for invalid values."""
    c = config if config_obj is None else config_obj
    values = dict(
        backend=c.llm_backend,
        base_url=c.llm_base_url or None,
        model=c.llm_model_name,
        timeout_seconds=c.llm_timeout_seconds,
        thinking_model=c.llm_thinking_model,
        context_length=c.llm_context_length,
        keep_alive=c.llm_keep_alive,
        daily_request_limit=c.llm_daily_request_limit,
        track_prompts_and_responses=c.llm_track_prompts_and_responses,
        history_dir=refacdir_cache_dir(),
        state_key=STATE_KEY,
        user_agent=USER_AGENT,
    )
    values.update(overrides)
    try:
        settings = LLMSettings(**values)
        if settings.backend not in TEXT_BACKENDS:
            raise ValueError(f"Backend {settings.backend!r} does not answer text prompts")
    except (TypeError, ValueError) as e:
        raise LLMUnavailable(_("The LLM configuration is invalid: {0}").format(e)) from e
    if settings.backend == BACKEND_OLLAMA and not settings.model:
        settings = replace(settings, model=DEFAULT_OLLAMA_MODEL)
    if "api_key" not in overrides:
        settings = replace(settings, api_key=get_api_key(server_id(settings)))
    return settings


def get_llm_client() -> LLMClient:
    """The shared client, rebuilt when the configured settings change.

    Raises LLMUnavailable when the configuration is invalid."""
    global _client
    settings = llm_settings_from_config()
    with _client_lock:
        if _client is not None:
            if _client[0] == settings:
                return _client[1]
            # Failure counts and health belong to the old server or model.
            reset_shared_state()
        client = LLMClient(settings)
        _client = (settings, client)
        return client


def clear_llm_client() -> None:
    """Forget the shared client and the failure counts and health it gathered."""
    global _client
    with _client_lock:
        _client = None
    reset_shared_state()
