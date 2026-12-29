"""Backend selection by LLMSettings.backend."""

from __future__ import annotations

from typing import Optional

from extensions.llm.backends.base import Backend, HealthStatus
from extensions.llm.errors import LLMUnavailable
from extensions.llm.settings import (
    BACKEND_ANTHROPIC,
    BACKEND_OLLAMA,
    BACKEND_OPENAI_COMPATIBLE,
    BACKEND_SYSTEMONE,
    LLMSettings,
)
from extensions.llm.transport import Opener
from refacdir.utils.translations import _

__all__ = ["Backend", "HealthStatus", "create_backend"]


def create_backend(settings: LLMSettings, opener: Optional[Opener] = None) -> Backend:
    if settings.backend == BACKEND_OPENAI_COMPATIBLE:
        from extensions.llm.backends.openai_compat import OpenAICompatibleBackend
        return OpenAICompatibleBackend(settings, opener)
    if settings.backend == BACKEND_OLLAMA:
        from extensions.llm.backends.ollama import OllamaBackend
        return OllamaBackend(settings, opener)
    if settings.backend == BACKEND_SYSTEMONE:
        from extensions.llm.backends.systemone import SystemOneBackend
        return SystemOneBackend(settings, opener)
    if settings.backend == BACKEND_ANTHROPIC:
        from extensions.llm.backends.anthropic import AnthropicBackend
        return AnthropicBackend(settings, opener)
    raise LLMUnavailable(_("The LLM backend \"{0}\" is not available yet").format(settings.backend))
