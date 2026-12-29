"""Backend for servers with an OpenAI-compatible /v1/chat/completions:
Basalt, llama.cpp's llama-server, LM Studio, vLLM and Ollama's /v1."""

from __future__ import annotations

import json
import threading
from typing import Iterator, List, Optional

from extensions.llm.backends.base import HealthStatus, to_data_url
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
    PART_VIDEO,
    ROLE_SYSTEM,
    BackendCapabilities,
    BackendEvent,
    Delta,
    Final,
    GenerationRequest,
    Message,
    TokenLogprob,
    Usage,
)
from refacdir.utils.logger import setup_logger
from refacdir.utils.translations import _

logger = setup_logger("llm.openai_compat")

# Fallbacks for request fields that not every compatible server or model
# accepts, tried in this order after HTTP 400/422 while the payload still
# carries the step's field. Each step stays in force once a request with it
# succeeds:
#   sampling        drop temperature (newer reasoning models reject it)
#   json_schema     send JSON mode instead of a schema
#   json_object     drop response_format
#   logprobs        drop logprobs, top_logprobs
#   reasoning       drop reasoning_effort
#   stream_options  drop stream_options
#   max_tokens      send max_completion_tokens (OpenAI's o-series rejects max_tokens)
FALLBACK_STEPS = (
    ("sampling", ("temperature",)),
    ("json_schema", ("response_format",)),
    ("json_object", ("response_format",)),
    ("logprobs", ("logprobs", "top_logprobs")),
    ("reasoning", ("reasoning_effort",)),
    ("stream_options", ("stream_options",)),
    ("max_tokens", ("max_tokens",)),
)
# Name of the response schema sent with json_schema; servers require one.
SCHEMA_NAME = "response"

# Reasoning arrives in one of these delta/message fields, depending on the server.
REASONING_FIELDS = ("reasoning_content", "reasoning")

# Header that keeps a conversation on one server slot (Basalt, llama.cpp).
SESSION_HEADER = "x-session-id"

# The API has no field naming the server software; the owned_by value that
# each one puts on the entries of /v1/models is the closest thing. It is a
# convention of each server, not part of the API, so a release can change it.
SERVER_SOFTWARE_BY_OWNER = {
    "vllm": "vLLM",
    "llamacpp": "llama.cpp",
    "organization_owner": "LM Studio",
    "library": "Ollama",
    "openai": "OpenAI",
}


def _content(message: Message):
    """A plain string for text-only messages, which every server accepts;
    a list of typed parts when the message carries media."""
    if not message.has_media:
        return message.text
    if message.role == ROLE_SYSTEM:
        raise ValueError("A system message cannot carry media")
    parts = []
    for part in message.parts:
        if part.kind == PART_TEXT:
            if part.text:
                parts.append({"type": "text", "text": part.text})
        elif part.kind == PART_IMAGE:
            parts.append({"type": "image_url", "image_url": {"url": to_data_url(part)}})
        elif part.kind == PART_VIDEO:
            parts.append({"type": "video_url", "video_url": {"url": to_data_url(part)}})
        elif part.kind == PART_DOCUMENT:
            raise LLMUnavailable(_("This LLM backend does not accept documents"))
        else:
            raise LLMUnavailable(_("This LLM backend does not accept audio"))
    return parts


def _parse_logprobs(choice: dict) -> List[TokenLogprob]:
    content = (choice.get("logprobs") or {}).get("content") or []
    out = []
    for item in content:
        if not isinstance(item, dict) or "token" not in item:
            continue
        top = [
            (alt.get("token", ""), float(alt.get("logprob", float("-inf"))))
            for alt in item.get("top_logprobs") or []
            if isinstance(alt, dict)
        ]
        out.append(TokenLogprob(item["token"], float(item.get("logprob", float("-inf"))), top))
    return out


def _parse_usage(data: dict) -> Optional[Usage]:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    return Usage(usage.get("prompt_tokens"), usage.get("completion_tokens"))


def _reasoning(obj: dict) -> str:
    for name in REASONING_FIELDS:
        value = obj.get(name)
        if isinstance(value, str) and value:
            return value
    return ""


class OpenAICompatibleBackend:
    name = "openai_compatible"

    def __init__(self, settings: LLMSettings, opener: Optional[Opener] = None) -> None:
        self._settings = settings
        self._transport = Transport(settings.resolved_base_url, settings.api_key, opener, settings.user_agent)
        self._fallbacks: set = set()
        self._lock = threading.Lock()

    @property
    def capabilities(self) -> BackendCapabilities:
        s = self._settings
        fallbacks = self._fallbacks
        return BackendCapabilities(
            streaming=True,
            json_mode="json_object" not in fallbacks,
            system_role=True,
            # Unknown until a request fails, so auto assumes support; for
            # video only on a local server, since hosted APIs take no video.
            vision=s.supports_vision if s.supports_vision != AUTO else True,
            video=s.supports_video if s.supports_video != AUTO else not s.is_remote,
            documents=False,
            separate_reasoning=True,
            reasoning_effort="reasoning" not in fallbacks,
            logprobs="logprobs" not in fallbacks,
            list_models=True,
        )

    def build_payload(self, req: GenerationRequest, model: str, stream: bool) -> dict:
        payload = {
            "model": model,
            "messages": [{"role": m.role, "content": _content(m)} for m in req.messages],
            "stream": stream,
        }
        fallbacks = self._fallbacks
        if req.max_tokens is not None:
            key = "max_completion_tokens" if "max_tokens" in fallbacks else "max_tokens"
            payload[key] = req.max_tokens
        if req.temperature is not None and "sampling" not in fallbacks:
            payload["temperature"] = req.temperature
        if stream and "stream_options" not in fallbacks:
            payload["stream_options"] = {"include_usage": True}
        if "json_object" not in fallbacks:
            if req.json_schema is not None and "json_schema" not in fallbacks:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": SCHEMA_NAME, "strict": True, "schema": req.json_schema},
                }
            elif req.json_mode or req.json_schema is not None:
                payload["response_format"] = {"type": "json_object"}
        if req.reasoning_effort and "reasoning" not in fallbacks:
            payload["reasoning_effort"] = req.reasoning_effort
        if req.top_logprobs is not None and "logprobs" not in fallbacks:
            payload["logprobs"] = True
            if req.top_logprobs > 0:
                payload["top_logprobs"] = req.top_logprobs
        return payload

    def _step_applies(self, step: str, fields, payload: dict) -> bool:
        if step in self._fallbacks or not any(f in payload for f in fields):
            return False
        if step == "json_schema":
            return payload["response_format"].get("type") == "json_schema"
        return True

    def _open(self, req: GenerationRequest, model: str, stream: bool, timeout: float, cancel: CancelToken):
        # Only local servers use it; it would let a hosted API link a chat's requests.
        send_session = req.session_id and not self._settings.is_remote
        headers = {SESSION_HEADER: req.session_id} if send_session else None
        url = self._transport.url("chat/completions")
        payload = self.build_payload(req, model, stream)
        try:
            return self._transport.open(url, payload, timeout=timeout, headers=headers, cancel=cancel)
        except HTTPStatusError as e:
            if e.status not in (400, 422):
                raise
            first_error = e
        # The 400 may have another cause (an unreadable image, say), so a
        # step stays in force only once a request with it succeeds.
        applied = []
        for step, fields in FALLBACK_STEPS:
            if not self._step_applies(step, fields, payload):
                continue
            with self._lock:
                self._fallbacks.add(step)
            applied.append(step)
            payload = self.build_payload(req, model, stream)
            try:
                response = self._transport.open(
                    url, payload, timeout=timeout, headers=headers, cancel=cancel
                )
            except HTTPStatusError:
                continue
            logger.warning(
                "The LLM server at %s rejected some request fields; adjusted: %s",
                self._transport.base_url, ", ".join(applied),
            )
            return response
        with self._lock:
            self._fallbacks.difference_update(applied)
        raise first_error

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
        data = read_json(response, self._transport.url("chat/completions"))
        choices = data.get("choices") or []
        if not choices:
            raise LLMResponseException(_("The LLM response contains no choices"))
        choice = choices[0]
        message = choice.get("message") or {}
        yield Delta(
            text=message.get("content") or "",
            reasoning=_reasoning(message),
            logprobs=_parse_logprobs(choice),
        )
        yield Final(choice.get("finish_reason"), _parse_usage(data), data)

    def _read_stream(self, response, cancel: CancelToken, timeout: float) -> Iterator[BackendEvent]:
        finish_reason = None
        usage = None
        last = None
        for data in iter_sse_data(iter_lines(response, cancel, timeout)):
            if data.strip() == "[DONE]":
                break
            try:
                event = json.loads(data)
            except ValueError as e:
                raise LLMResponseException(
                    _("The LLM server sent a stream event that is not JSON: {0}").format(e)
                ) from e
            if not isinstance(event, dict):
                continue
            if "error" in event:
                raise LLMResponseException(
                    _("The LLM server reported an error: {0}").format(event["error"])
                )
            last = event
            usage = _parse_usage(event) or usage
            for choice in event.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                text = delta.get("content") or ""
                reasoning = _reasoning(delta)
                logprobs = _parse_logprobs(choice)
                if text or reasoning or logprobs:
                    yield Delta(text=text, reasoning=reasoning, logprobs=logprobs)
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
        yield Final(finish_reason, usage, last)

    def _model_entries(self, timeout: float) -> List[dict]:
        data = self._transport.get_json("models", timeout=timeout)
        models = data.get("data") if isinstance(data, dict) else None
        return [m for m in models or [] if isinstance(m, dict) and m.get("id")]

    def list_models(self, *, timeout: float) -> List[str]:
        return [m["id"] for m in self._model_entries(timeout)]

    def server_software(self, *, timeout: float) -> str:
        """Name of the server software, guessed from the owned_by values of
        /v1/models; empty when they are unknown or disagree."""
        owners = {m.get("owned_by") for m in self._model_entries(timeout)}
        names = {SERVER_SOFTWARE_BY_OWNER.get(o) for o in owners if isinstance(o, str)}
        if len(owners) == 1 and len(names) == 1:
            return names.pop() or ""
        return ""

    def _server_root(self) -> str:
        base = self._transport.base_url
        return base[: -len("/v1")] if base.endswith("/v1") else base

    def health(self, *, timeout: float) -> HealthStatus:
        """Basalt's /health reports whether the model is loaded (503 while
        loading). Servers without it are checked through /v1/models."""
        health_url = self._server_root() + "/health"
        try:
            response = self._transport.open(health_url, timeout=timeout)
        except HTTPStatusError as e:
            if e.status == 503:
                return HealthStatus(True, False, e.body)
            if e.status != 404:
                return HealthStatus(True, False, str(e))
            response = None
        except LLMUnavailable as e:
            return HealthStatus(False, False, str(e))
        except LLMResponseException as e:
            return HealthStatus(False, False, str(e))
        if response is not None:
            try:
                body = response.read().decode("utf-8", errors="replace")
            finally:
                close_response(response)
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            if isinstance(data, dict) and "loaded" in data:
                return HealthStatus(True, bool(data["loaded"]), body[:200])
            return HealthStatus(True, True, body[:200])
        try:
            self.list_models(timeout=timeout)
        except LLMUnavailable as e:
            return HealthStatus(False, False, str(e))
        except LLMResponseException as e:
            return HealthStatus(True, False, str(e))
        return HealthStatus(True, True)
