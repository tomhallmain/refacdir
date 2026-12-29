"""RefacDir's interface to the LLM package: one prompt in, the answer text out."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from extensions.llm import (
    PRIORITY_INTERACTIVE,
    GenerationRequest,
    LLMClient,
    LLMResponseException,
    LLMUnavailable,
    Message,
)
from refacdir.llm.settings import get_llm_client
from refacdir.utils.logger import setup_logger
from refacdir.utils.translations import _

__all__ = ["LLM", "LLMResponseException", "LLMResult", "LLMUnavailable"]

logger = setup_logger("llm")


@dataclass
class LLMResult:
    """*response* is the answer without the model's reasoning. With *truncated*
    it ends at the length limit and can be empty."""

    response: str
    truncated: bool = False


class LLM:
    """The shared client is looked up for each request, so changed settings
    apply to the next one."""

    def __init__(self, client: Optional[LLMClient] = None):
        """*client* replaces the shared client."""
        self._fixed_client = client

    def generate_response(self, query: str, system_prompt: Optional[str] = None) -> LLMResult:
        """Ask *query* and block until the answer is complete.

        Raises LLMUnavailable if the server cannot be used at all, and
        LLMResponseException if this request failed or came back empty."""
        client = self._fixed_client or get_llm_client()
        messages = [Message.system(system_prompt)] if system_prompt else []
        messages.append(Message.user(query))
        logger.info(
            "Asking LLM %s at %s",
            client.settings.model or "(server default)", client.settings.resolved_base_url,
        )
        logger.debug("LLM prompt:\n%s", query)
        result = client.generate(GenerationRequest(messages), priority=PRIORITY_INTERACTIVE)
        if result.is_empty() and not result.truncated:
            raise LLMResponseException(_("The LLM sent an empty response"))
        return LLMResult(result.text, result.truncated)
