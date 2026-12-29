"""Backend for Ollama's native /api/chat. Its OpenAI-compatible /v1 lacks
token probabilities, the context size (num_ctx), keep_alive and JSON-schema
output, which this API has."""

from __future__ import annotations

import json
import threading
from typing import Iterator, List, Optional, Tuple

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
    read_json,
)
from extensions.llm.types import (
    PART_IMAGE,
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

logger = setup_logger("llm.ollama")

# Optional request fields, in the order they are dropped when Ollama rejects
# a request with them (older versions, models without reasoning): the
# request is retried without the first group still sent, then without the
# next. A group dropped by a retry that succeeds stays off.
OPTIONAL_GROUPS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("think", ("think",)),
    ("logprobs", ("logprobs", "top_logprobs")),
)


def _message(message: Message) -> dict:
    out = {"role": message.role, "content": message.text}
    media = message.media_parts
    if media:
        if message.role == ROLE_SYSTEM:
            raise ValueError("A system message cannot carry media")
        if any(p.kind != PART_IMAGE for p in media):
            raise LLMUnavailable(_("Ollama accepts images only, not video or documents"))
        out["images"] = [to_base64(p) for p in media]
    return out


def _usage(data: dict) -> Optional[Usage]:
    if "prompt_eval_count" not in data and "eval_count" not in data:
        return None
    return Usage(data.get("prompt_eval_count"), data.get("eval_count"))


def _logprobs(data: dict) -> List[TokenLogprob]:
    out = []
    for item in data.get("logprobs") or []:
        if not isinstance(item, dict) or "token" not in item:
            continue
        top = [
            (alt.get("token", ""), float(alt.get("logprob", float("-inf"))))
            for alt in item.get("top_logprobs") or []
            if isinstance(alt, dict)
        ]
        out.append(TokenLogprob(item["token"], float(item.get("logprob", float("-inf"))), top))
    return out


def _delta(data: dict) -> Optional[Delta]:
    message = data.get("message") or {}
    text = message.get("content") or ""
    reasoning = message.get("thinking") or ""
    logprobs = _logprobs(data)
    if not (text or reasoning or logprobs):
        return None
    return Delta(text=text, reasoning=reasoning, logprobs=logprobs)


def _keep_alive(value: str):
    """Ollama takes a duration ("10m") or a number of seconds (-1: keep the
    model loaded, 0: unload it after the request)."""
    try:
        return int(value)
    except ValueError:
        return value


class OllamaBackend:
    name = "ollama"

    def __init__(self, settings: LLMSettings, opener: Optional[Opener] = None) -> None:
        self._settings = settings
        self._transport = Transport(settings.resolved_base_url, settings.api_key, opener, settings.user_agent)
        self._rejected: set = set()
        self._lock = threading.Lock()

    @property
    def capabilities(self) -> BackendCapabilities:
        s = self._settings
        return BackendCapabilities(
            streaming=True,
            json_mode=True,
            system_role=True,
            vision=s.supports_vision if s.supports_vision != AUTO else True,
            video=False,
            documents=False,
            separate_reasoning=True,
            reasoning_effort="think" not in self._rejected,
            logprobs="logprobs" not in self._rejected,
            list_models=True,
        )

    def build_payload(self, req: GenerationRequest, model: str, stream: bool) -> dict:
        payload = {
            "model": model,
            "messages": [_message(m) for m in req.messages],
            "stream": stream,
        }
        options = {}
        if req.max_tokens is not None:
            options["num_predict"] = req.max_tokens
        if req.temperature is not None:
            options["temperature"] = req.temperature
        if self._settings.context_length:
            options["num_ctx"] = self._settings.context_length
        if options:
            payload["options"] = options
        if req.json_schema is not None:
            payload["format"] = req.json_schema
        elif req.json_mode:
            payload["format"] = "json"
        if self._settings.keep_alive:
            payload["keep_alive"] = _keep_alive(self._settings.keep_alive)
        if req.reasoning_effort and "think" not in self._rejected:
            payload["think"] = req.reasoning_effort != "none"
        if req.top_logprobs is not None and "logprobs" not in self._rejected:
            payload["logprobs"] = True
            if req.top_logprobs > 0:
                payload["top_logprobs"] = req.top_logprobs
        return payload

    def _open(self, req: GenerationRequest, model: str, stream: bool, timeout: float, cancel: CancelToken):
        url = self._transport.url("api/chat")
        payload = self.build_payload(req, model, stream)
        try:
            return self._transport.open(url, payload, timeout=timeout, cancel=cancel)
        except HTTPStatusError as e:
            if e.status not in (400, 422):
                raise
            first_error = e
        # The 400 may have another cause (an unreadable image, say), so a
        # group counts as rejected only if a request without it succeeds.
        dropped = []
        for group, fields in OPTIONAL_GROUPS:
            if not any(f in payload for f in fields):
                continue
            with self._lock:
                self._rejected.add(group)
            dropped.append(group)
            payload = self.build_payload(req, model, stream)
            try:
                response = self._transport.open(url, payload, timeout=timeout, cancel=cancel)
            except HTTPStatusError:
                continue
            for name in dropped:
                if name == "think":
                    logger.warning(
                        "Ollama at %s rejected the reasoning setting; sending requests without it",
                        self._transport.base_url,
                    )
                else:
                    logger.warning(
                        "Ollama at %s rejected token probabilities; sending requests without them",
                        self._transport.base_url,
                    )
            return response
        with self._lock:
            self._rejected.difference_update(dropped)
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
                data = read_json(response, self._transport.url("api/chat"))
                self._raise_for_error(data)
                delta = _delta(data)
                if delta is not None:
                    yield delta
                yield Final(data.get("done_reason"), _usage(data), data)
        finally:
            close_response(response)

    @staticmethod
    def _raise_for_error(data: dict) -> None:
        if isinstance(data, dict) and data.get("error"):
            raise LLMResponseException(_("Ollama reported an error: {0}").format(data["error"]))

    def _read_stream(self, response, cancel: CancelToken, timeout: float) -> Iterator[BackendEvent]:
        """NDJSON: one object per line, the last with "done": true."""
        for raw in iter_lines(response, cancel, timeout):
            raw = raw.strip()
            if not raw:
                continue
            try:
                data = json.loads(raw.decode("utf-8"))
            except ValueError as e:
                raise LLMResponseException(
                    _("Ollama sent a stream line that is not JSON: {0}").format(e)
                ) from e
            self._raise_for_error(data)
            delta = _delta(data)
            if delta is not None:
                yield delta
            if data.get("done"):
                yield Final(data.get("done_reason"), _usage(data), data)
                return
        yield Final(None, None, None)

    def list_models(self, *, timeout: float) -> List[str]:
        data = self._transport.get_json("api/tags", timeout=timeout)
        models = data.get("models") if isinstance(data, dict) else None
        return [m["name"] for m in models or [] if isinstance(m, dict) and m.get("name")]

    def health(self, *, timeout: float) -> HealthStatus:
        """Ollama loads a model on its first request, so a reachable server
        counts as ready."""
        try:
            models = self.list_models(timeout=timeout)
        except LLMUnavailable as e:
            return HealthStatus(False, False, str(e))
        except LLMResponseException as e:
            return HealthStatus(True, False, str(e))
        return HealthStatus(True, True, ", ".join(models[:5]))
