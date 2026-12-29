"""Backend for Anthropic's Messages API (/v1/messages): Claude models with
their reasoning shown in the chat, PDFs sent as documents, structured output
with a schema and prompt caching.

Current Claude models always think and take no temperature, so neither is
sent; max_tokens has a floor so a short answer is not cut off by the
thinking before it. There are no token probabilities, so yes/no answers
carry no confidence.
"""

from __future__ import annotations

import json
import threading
from typing import Iterator, List, Optional

from extensions.llm.backends.base import HealthStatus, to_base64
from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMResponseException, LLMUnavailable
from extensions.llm.settings import AUTO, LLMSettings
from extensions.llm.transport import (
    HTTPStatusError,
    Opener,
    Transport,
    close_response,
    iter_lines,
    iter_sse_data,
    read_json,
)
from extensions.llm.types import (
    PART_DOCUMENT,
    PART_IMAGE,
    PART_TEXT,
    ROLE_SYSTEM,
    BackendCapabilities,
    BackendEvent,
    Delta,
    Final,
    GenerationRequest,
    Message,
    Usage,
)
from refacdir.utils.logger import setup_logger
from refacdir.utils.translations import _

logger = setup_logger("llm.anthropic")

API_VERSION = "2026-10-21"
# Used when the request sets none; the API requires a value.
DEFAULT_MAX_TOKENS = 16000
# Thinking counts against max_tokens, so even a one-word answer needs room.
MIN_MAX_TOKENS = 1024
MAX_MODELS_LISTED = 1000
PDF_MIME = "application/pdf"

# The API's stop reasons, as the package's finish reasons.
FINISH_REASONS = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length"}
# reasoning_effort values without a Claude counterpart.
EFFORTS = {"none": "low", "minimal": "low"}


def _content(message: Message):
    if not message.has_media:
        return message.text
    blocks = []
    for part in message.parts:
        if part.kind == PART_TEXT:
            if part.text:
                blocks.append({"type": "text", "text": part.text})
        elif part.kind == PART_IMAGE:
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": part.mime_type, "data": to_base64(part)}})
        elif part.kind == PART_DOCUMENT and part.mime_type == PDF_MIME:
            blocks.append({"type": "document", "source": {
                "type": "base64", "media_type": PDF_MIME, "data": to_base64(part)}})
        else:
            raise LLMUnavailable(_("This LLM backend does not accept {0}").format(part.kind))
    return blocks


def _usage(input_tokens, output_tokens) -> Optional[Usage]:
    if input_tokens is None and output_tokens is None:
        return None
    return Usage(input_tokens, output_tokens)


class AnthropicBackend:
    name = "anthropic"

    def __init__(self, settings: LLMSettings, opener: Optional[Opener] = None) -> None:
        self._settings = settings
        # The key goes in x-api-key, not the transport's Authorization header.
        self._transport = Transport(settings.resolved_base_url, "", opener, settings.user_agent)
        # Older models reject adaptive thinking and effort; once a request
        # without them succeeds, they are not sent again.
        self._thinking_rejected = False
        self._lock = threading.Lock()

    @property
    def capabilities(self) -> BackendCapabilities:
        s = self._settings
        return BackendCapabilities(
            streaming=True,
            # Structured output needs a schema; plain JSON mode has no counterpart.
            json_mode=False,
            system_role=True,
            vision=s.supports_vision if s.supports_vision != AUTO else True,
            video=False,
            documents=True,
            separate_reasoning=True,
            reasoning_effort=not self._thinking_rejected,
            logprobs=False,
            list_models=True,
        )

    def _headers(self) -> dict:
        return {"x-api-key": self._settings.api_key, "anthropic-version": API_VERSION}

    def build_payload(self, req: GenerationRequest, model: str, stream: bool) -> dict:
        system = "\n\n".join(m.text for m in req.messages if m.role == ROLE_SYSTEM and m.text)
        payload = {
            "model": model,
            "max_tokens": max(req.max_tokens or DEFAULT_MAX_TOKENS, MIN_MAX_TOKENS),
            "messages": [
                {"role": m.role, "content": _content(m)} for m in req.messages if m.role != ROLE_SYSTEM
            ],
            "stream": stream,
            # Caches the conversation so far; a chat resends its images every round.
            "cache_control": {"type": "ephemeral"},
        }
        if system:
            payload["system"] = system
        output_config = {}
        if req.json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": req.json_schema}
        if not self._thinking_rejected:
            payload["thinking"] = {"type": "adaptive", "display": "summarized"}
            if req.reasoning_effort:
                output_config["effort"] = EFFORTS.get(req.reasoning_effort, req.reasoning_effort)
        if output_config:
            payload["output_config"] = output_config
        return payload

    def _open(self, req: GenerationRequest, model: str, stream: bool, timeout: float, cancel: CancelToken):
        url = self._transport.url("messages")
        try:
            return self._transport.open(url, self.build_payload(req, model, stream),
                                        timeout=timeout, headers=self._headers(), cancel=cancel)
        except HTTPStatusError as e:
            if e.status != 400 or self._thinking_rejected:
                raise
            first_error = e
        with self._lock:
            self._thinking_rejected = True
        try:
            response = self._transport.open(url, self.build_payload(req, model, stream),
                                            timeout=timeout, headers=self._headers(), cancel=cancel)
        except HTTPStatusError:
            with self._lock:
                self._thinking_rejected = False
            raise first_error
        logger.warning("The model %s rejected adaptive thinking; sending requests without it", model)
        return response

    def generate(
        self,
        req: GenerationRequest,
        *,
        model: str,
        stream: bool,
        timeout: float,
        cancel: CancelToken,
    ) -> Iterator[BackendEvent]:
        response = self._open(req, model, stream, timeout, cancel)
        try:
            if stream:
                yield from self._read_stream(response, cancel, timeout)
            else:
                yield from self._read_buffered(response)
        finally:
            close_response(response)

    def _read_buffered(self, response) -> Iterator[BackendEvent]:
        data = read_json(response, self._transport.url("messages"))
        text, reasoning = [], []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text.append(block.get("text") or "")
            elif block.get("type") == "thinking":
                reasoning.append(block.get("thinking") or "")
        yield Delta(text="".join(text), reasoning="".join(reasoning))
        usage = data.get("usage") or {}
        stop = data.get("stop_reason")
        yield Final(FINISH_REASONS.get(stop, stop),
                    _usage(usage.get("input_tokens"), usage.get("output_tokens")), data)

    def _read_stream(self, response, cancel: CancelToken, timeout: float) -> Iterator[BackendEvent]:
        stop = None
        input_tokens = output_tokens = None
        last = None
        for data in iter_sse_data(iter_lines(response, cancel, timeout)):
            try:
                event = json.loads(data)
            except ValueError as e:
                raise LLMResponseException(
                    _("The LLM server sent a stream event that is not JSON: {0}").format(e)
                ) from e
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "error":
                raise LLMResponseException(
                    _("The LLM server reported an error: {0}").format(event.get("error"))
                )
            last = event
            if kind == "message_start":
                input_tokens = ((event.get("message") or {}).get("usage") or {}).get("input_tokens")
            elif kind == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    yield Delta(text=delta["text"])
                elif delta.get("type") == "thinking_delta" and delta.get("thinking"):
                    yield Delta(reasoning=delta["thinking"])
            elif kind == "message_delta":
                stop = (event.get("delta") or {}).get("stop_reason") or stop
                output_tokens = (event.get("usage") or {}).get("output_tokens", output_tokens)
            elif kind == "message_stop":
                break
        yield Final(FINISH_REASONS.get(stop, stop), _usage(input_tokens, output_tokens), last)

    def list_models(self, *, timeout: float) -> List[str]:
        url = self._transport.url(f"models?limit={MAX_MODELS_LISTED}")
        response = self._transport.open(url, timeout=timeout, headers=self._headers())
        try:
            data = read_json(response, url)
        finally:
            close_response(response)
        models = data.get("data") if isinstance(data, dict) else None
        return [m["id"] for m in models or [] if isinstance(m, dict) and m.get("id")]

    def health(self, *, timeout: float) -> HealthStatus:
        try:
            self.list_models(timeout=timeout)
        except HTTPStatusError as e:
            return HealthStatus(True, False, str(e))
        except LLMUnavailable as e:
            return HealthStatus(False, False, str(e))
        except LLMResponseException as e:
            return HealthStatus(True, False, str(e))
        return HealthStatus(True, True)
