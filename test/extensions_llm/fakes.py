"""Test doubles for the LLM package: an HTTP opener that replays canned
responses, and a backend that yields scripted events."""

from __future__ import annotations

import io
import json
import urllib.error
from typing import Callable, Iterable, List, Optional, Union

from extensions.llm.backends.base import HealthStatus
from extensions.llm.types import BackendCapabilities, Delta, Final


class FakeResponse:
    def __init__(self, body: Union[bytes, str], status: int = 200) -> None:
        self._buf = io.BytesIO(body.encode("utf-8") if isinstance(body, str) else body)
        self.status = status
        self.closed = False

    def readline(self) -> bytes:
        if self.closed:
            raise ValueError("I/O operation on closed file")
        return self._buf.readline()

    def read(self) -> bytes:
        return self._buf.read()

    def close(self) -> None:
        self.closed = True


def json_response(obj) -> FakeResponse:
    return FakeResponse(json.dumps(obj))


def sse_response(*events, done: bool = True) -> FakeResponse:
    """An SSE body with one data line per event (dicts are JSON-encoded)."""
    lines = []
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event)
        lines.append(f"data: {data}\n\n")
    if done:
        lines.append("data: [DONE]\n\n")
    return FakeResponse("".join(lines))


def http_error(url: str, code: int, body: str = "") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "error", {}, io.BytesIO(body.encode("utf-8")))


class FakeOpener:
    """Stands in for urllib.request.urlopen. Each call takes the next item:
    a response is returned, an exception raised, a callable called with the
    request."""

    def __init__(self, *items) -> None:
        self.items = list(items)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item) and not isinstance(item, FakeResponse):
            return item(req)
        return item

    def payload(self, index: int = -1) -> dict:
        return json.loads(self.requests[index].data.decode("utf-8"))

    def header(self, name: str, index: int = -1) -> Optional[str]:
        # urllib stores header names capitalized ("X-session-id").
        return self.requests[index].get_header(name.capitalize())


def chat_chunk(content: str = "", reasoning: str = "", finish_reason=None, logprobs=None) -> dict:
    delta = {}
    if content:
        delta["content"] = content
    if reasoning:
        delta["reasoning_content"] = reasoning
    choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
    if logprobs is not None:
        choice["logprobs"] = {"content": logprobs}
    return {"object": "chat.completion.chunk", "choices": [choice]}


class FakeBackend:
    """Yields a scripted list of events per generate() call and records the
    calls. A script item that is an exception is raised in its place."""

    name = "fake"

    def __init__(
        self,
        *scripts: Iterable,
        capabilities: Optional[BackendCapabilities] = None,
        models: Optional[List[str]] = None,
        health: Optional[HealthStatus] = None,
        on_event: Optional[Callable[[], None]] = None,
    ) -> None:
        self.scripts = [list(s) for s in scripts]
        self.capabilities = capabilities or BackendCapabilities(vision=True, video=True)
        self.models = models if models is not None else ["fake-model"]
        self._health = health or HealthStatus(True, True)
        self.calls = []
        self.closed = []
        self.health_calls = 0
        self.on_event = on_event

    def generate(self, req, *, model, stream, timeout, cancel):
        self.calls.append(dict(req=req, model=model, stream=stream, timeout=timeout, cancel=cancel))
        script = self.scripts.pop(0)
        closed = {"value": False}
        self.closed.append(closed)
        try:
            for item in script:
                if isinstance(item, BaseException):
                    raise item
                if self.on_event is not None:
                    self.on_event()
                yield item
        finally:
            closed["value"] = True

    def list_models(self, *, timeout):
        return list(self.models)

    def health(self, *, timeout):
        self.health_calls += 1
        return self._health


def text_script(*texts: str, finish_reason: str = "stop") -> list:
    return [Delta(text=t) for t in texts] + [Final(finish_reason)]
