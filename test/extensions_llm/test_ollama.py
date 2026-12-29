"""Tests for extensions/llm/backends/ollama.py, against canned responses in
Ollama's /api/chat format."""

import json
import urllib.error

import pytest

from extensions.llm.backends import create_backend
from extensions.llm.backends.ollama import OllamaBackend
from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMResponseException, LLMUnavailable
from extensions.llm.settings import LLMSettings
from extensions.llm.transport import HTTPStatusError
from extensions.llm.types import ContentPart, Delta, Final, GenerationRequest, Message
from test.extensions_llm.fakes import FakeOpener, FakeResponse, http_error, json_response

URL = "http://127.0.0.1:11434/api/chat"


def _backend(*items, **settings):
    opener = FakeOpener(*items)
    return OllamaBackend(LLMSettings(backend="ollama", **settings), opener), opener


def _run(backend, req, stream=False):
    return list(backend.generate(req, model="m", stream=stream, timeout=5, cancel=CancelToken()))


def _ndjson(*objs):
    return FakeResponse("".join(json.dumps(o) + "\n" for o in objs))


def test_create_backend_picks_ollama():
    assert isinstance(create_backend(LLMSettings(backend="ollama")), OllamaBackend)


def test_payload():
    backend, _ = _backend()
    image = ContentPart.of_image(b"abc", "image/png")
    req = GenerationRequest(
        [Message.system("s"), Message.user("q", image)],
        max_tokens=8,
        temperature=0,
        json_mode=True,
        reasoning_effort="none",
    )
    payload = backend.build_payload(req, "llava", stream=False)
    assert payload["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "q", "images": ["YWJj"]},
    ]
    assert payload["options"] == {"num_predict": 8, "temperature": 0}
    assert payload["format"] == "json"
    assert payload["think"] is False
    assert payload["stream"] is False


def test_reasoning_effort_other_than_none_turns_thinking_on():
    backend, _ = _backend()
    payload = backend.build_payload(GenerationRequest([Message.user("q")], reasoning_effort="high"), "m", True)
    assert payload["think"] is True
    assert "options" not in payload


def test_video_is_refused():
    backend, _ = _backend()
    video = ContentPart.of_video("video/mp4", data=b"x")
    with pytest.raises(LLMUnavailable):
        backend.build_payload(GenerationRequest([Message.user("q", video)]), "m", False)


def test_capabilities():
    backend, _ = _backend(supports_video=True, supports_vision=False)
    caps = backend.capabilities
    assert not caps.video
    assert not caps.vision
    assert caps.json_mode
    assert caps.logprobs


def test_buffered_response():
    backend, opener = _backend(json_response({
        "message": {"role": "assistant", "content": "Yes", "thinking": "hm"},
        "done": True, "done_reason": "stop", "prompt_eval_count": 3, "eval_count": 1,
    }))
    delta, final = _run(backend, GenerationRequest([Message.user("q")]))
    assert (delta.text, delta.reasoning) == ("Yes", "hm")
    assert final.finish_reason == "stop"
    assert final.usage.completion_tokens == 1
    assert opener.requests[0].full_url == URL


def test_stream():
    response = _ndjson(
        {"message": {"content": "", "thinking": "let me see"}, "done": False},
        {"message": {"content": "A "}, "done": False},
        {"message": {"content": "cat."}, "done": False},
        {"message": {"content": ""}, "done": True, "done_reason": "stop", "eval_count": 3},
    )
    backend, _ = _backend(response)
    events = _run(backend, GenerationRequest([Message.user("q")]), stream=True)
    deltas = [e for e in events if isinstance(e, Delta)]
    assert deltas[0].reasoning == "let me see"
    assert "".join(d.text for d in deltas) == "A cat."
    assert isinstance(events[-1], Final) and events[-1].finish_reason == "stop"
    assert response.closed


def test_stream_error_line():
    backend, _ = _backend(_ndjson({"error": "model crashed"}))
    with pytest.raises(LLMResponseException):
        _run(backend, GenerationRequest([Message.user("q")]), stream=True)


def test_rejected_think_is_dropped_and_remembered():
    ok = json_response({"message": {"content": "ok"}, "done": True})
    backend, opener = _backend(http_error(URL, 400, '{"error": "\\"m\\" does not support thinking"}'), ok)
    _run(backend, GenerationRequest([Message.user("q")], reasoning_effort="none"))
    assert "think" in opener.payload(0)
    assert "think" not in opener.payload(1)
    assert not backend.capabilities.reasoning_effort


def test_think_kept_when_retry_fails_too():
    backend, _ = _backend(http_error(URL, 400, "bad"), http_error(URL, 400, "bad"))
    with pytest.raises(HTTPStatusError):
        _run(backend, GenerationRequest([Message.user("q")], reasoning_effort="none"))
    assert backend.capabilities.reasoning_effort


def test_list_models_and_health():
    tags = {"models": [{"name": "llava:13b"}, {"name": "qwen3:8b"}]}
    backend, opener = _backend(json_response(tags), json_response(tags))
    assert backend.list_models(timeout=5) == ["llava:13b", "qwen3:8b"]
    assert opener.requests[0].full_url == "http://127.0.0.1:11434/api/tags"
    assert backend.health(timeout=5).ready


def test_health_unreachable():
    backend, _ = _backend(urllib.error.URLError(ConnectionRefusedError(111, "refused")))
    status = backend.health(timeout=5)
    assert not status.reachable


# -- D4: options of the native API -------------------------------------------------

def test_context_size_keep_alive_and_logprobs_are_sent():
    backend, _ = _backend(context_length=8192, keep_alive="10m")
    payload = backend.build_payload(GenerationRequest([Message.user("q")], top_logprobs=5), "m", False)
    assert payload["options"] == {"num_ctx": 8192}
    assert payload["keep_alive"] == "10m"
    assert (payload["logprobs"], payload["top_logprobs"]) == (True, 5)


def test_defaults_leave_the_server_alone():
    backend, _ = _backend(context_length=0)
    payload = backend.build_payload(GenerationRequest([Message.user("q")]), "m", False)
    assert not {"options", "keep_alive", "logprobs", "top_logprobs"} & set(payload)


@pytest.mark.parametrize("value, sent", [("-1", -1), ("300", 300), ("5m", "5m")])
def test_keep_alive_numbers_go_as_seconds(value, sent):
    backend, _ = _backend(keep_alive=value)
    assert backend.build_payload(GenerationRequest([Message.user("q")]), "m", False)["keep_alive"] == sent


def test_negative_context_size_is_invalid():
    with pytest.raises(ValueError):
        LLMSettings(backend="ollama", context_length=-1)


def test_json_schema_becomes_the_format():
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
    backend, _ = _backend()
    payload = backend.build_payload(
        GenerationRequest([Message.user("q")], json_mode=True, json_schema=schema), "m", False)
    assert payload["format"] == schema


def test_logprobs_are_read_from_the_response():
    backend, _ = _backend(json_response({
        "message": {"content": "Yes"}, "done": True,
        "logprobs": [{"token": "Yes", "logprob": -0.1, "bytes": [89],
                      "top_logprobs": [{"token": "Yes", "logprob": -0.1}, {"token": "No", "logprob": -2.4}]}],
    }))
    delta, _final = _run(backend, GenerationRequest([Message.user("q")], top_logprobs=5))
    assert delta.logprobs[0].token == "Yes"
    assert delta.logprobs[0].top == [("Yes", -0.1), ("No", -2.4)]


def test_think_is_dropped_before_logprobs():
    ok = json_response({"message": {"content": "ok"}, "done": True})
    backend, opener = _backend(http_error(URL, 400, "no thinking"), ok)
    _run(backend, GenerationRequest([Message.user("q")], reasoning_effort="none", top_logprobs=2))
    assert "think" not in opener.payload(1) and opener.payload(1)["logprobs"] is True
    assert not backend.capabilities.reasoning_effort
    assert backend.capabilities.logprobs


def test_logprobs_are_dropped_when_dropping_think_is_not_enough():
    ok = json_response({"message": {"content": "ok"}, "done": True})
    backend, opener = _backend(http_error(URL, 400, "bad"), http_error(URL, 400, "bad"), ok)
    _run(backend, GenerationRequest([Message.user("q")], reasoning_effort="none", top_logprobs=2))
    assert not {"think", "logprobs"} & set(opener.payload(2))
    assert not backend.capabilities.reasoning_effort
    assert not backend.capabilities.logprobs


def test_nothing_is_dropped_when_every_retry_fails():
    backend, _ = _backend(*(http_error(URL, 400, "bad") for _i in range(3)))
    with pytest.raises(HTTPStatusError):
        _run(backend, GenerationRequest([Message.user("q")], reasoning_effort="none", top_logprobs=2))
    assert backend.capabilities.reasoning_effort and backend.capabilities.logprobs

