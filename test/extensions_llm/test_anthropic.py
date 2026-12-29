"""Tests for the Anthropic Messages API backend
(extensions/llm/backends/anthropic.py)."""

import pytest

from extensions.llm import ContentPart, GenerationRequest, LLMSettings, LLMUnavailable, Message
from extensions.llm.backends import create_backend
from extensions.llm.backends.anthropic import MIN_MAX_TOKENS, AnthropicBackend
from extensions.llm.cancel import CancelToken
from extensions.llm.transport import HTTPStatusError
from extensions.llm.types import Delta, Final
from test.extensions_llm.fakes import FakeOpener, http_error, json_response, sse_response

URL = "https://api.anthropic.com/v1/messages"


def _backend(*items, **settings):
    opener = FakeOpener(*items)
    settings.setdefault("backend", "anthropic")
    settings.setdefault("api_key", "sk-test")
    return AnthropicBackend(LLMSettings(**settings), opener), opener


def _run(backend, req, stream=False):
    return list(backend.generate(req, model="claude-opus-5-5", stream=stream, timeout=5, cancel=CancelToken()))


def _message(text="yes", thinking="", stop="end_turn"):
    content = [{"type": "thinking", "thinking": thinking}] if thinking else []
    content.append({"type": "text", "text": text})
    return json_response({"content": content, "stop_reason": stop,
                          "usage": {"input_tokens": 10, "output_tokens": 2}})


def test_created_by_name_with_the_hosted_default_url():
    backend = create_backend(LLMSettings(backend="anthropic"))
    assert isinstance(backend, AnthropicBackend)
    assert LLMSettings(backend="anthropic").is_remote


def test_payload_and_headers():
    backend, opener = _backend(_message())
    req = GenerationRequest(
        [Message.system("Answer yes or no."), Message.user("q", ContentPart.of_image(b"png", "image/png"))],
        max_tokens=16, temperature=0, reasoning_effort="none",
    )
    _run(backend, req)
    payload = opener.payload()
    assert opener.requests[0].full_url == URL
    assert opener.header("x-api-key") == "sk-test"
    assert opener.header("anthropic-version")
    assert opener.header("authorization") is None
    assert payload["system"] == "Answer yes or no."
    assert [m["role"] for m in payload["messages"]] == ["user"]
    image = payload["messages"][0]["content"][1]
    assert image["type"] == "image" and image["source"]["media_type"] == "image/png"
    assert payload["max_tokens"] == MIN_MAX_TOKENS
    assert "temperature" not in payload
    assert payload["thinking"]["type"] == "adaptive"
    assert payload["output_config"] == {"effort": "low"}


def test_pdf_goes_as_a_document_and_schema_as_structured_output():
    backend, opener = _backend(_message("{}"))
    schema = {"type": "object"}
    req = GenerationRequest([Message.user("q", ContentPart.of_document("application/pdf", data=b"%PDF"))],
                            json_schema=schema)
    _run(backend, req)
    payload = opener.payload()
    assert payload["messages"][0]["content"][1]["type"] == "document"
    assert payload["output_config"]["format"] == {"type": "json_schema", "schema": schema}


def test_buffered_response():
    backend, _ = _backend(_message("yes", thinking="Looks like a cat.", stop="max_tokens"))
    events = _run(backend, GenerationRequest([Message.user("q")]))
    assert events[0] == Delta(text="yes", reasoning="Looks like a cat.")
    final = events[-1]
    assert isinstance(final, Final) and final.finish_reason == "length"
    assert (final.usage.prompt_tokens, final.usage.completion_tokens) == (10, 2)


def test_stream():
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 7}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Hm."}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hel"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "lo"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 3}},
        {"type": "message_stop"},
    ]
    backend, _ = _backend(sse_response(*events, done=False))
    out = _run(backend, GenerationRequest([Message.user("q")]), stream=True)
    assert out[:3] == [Delta(reasoning="Hm."), Delta(text="Hel"), Delta(text="lo")]
    assert out[-1].finish_reason == "stop"
    assert (out[-1].usage.prompt_tokens, out[-1].usage.completion_tokens) == (7, 3)


def test_stream_error_event():
    backend, _ = _backend(sse_response({"type": "error", "error": {"type": "overloaded_error"}}, done=False))
    with pytest.raises(Exception, match="overloaded"):
        _run(backend, GenerationRequest([Message.user("q")]), stream=True)


def test_rejected_thinking_is_dropped_and_remembered():
    backend, opener = _backend(http_error(URL, 400, "adaptive thinking is not supported"), _message(), _message())
    _run(backend, GenerationRequest([Message.user("q")], reasoning_effort="low"))
    assert "thinking" not in opener.payload(1) and "output_config" not in opener.payload(1)
    _run(backend, GenerationRequest([Message.user("q")]))
    assert len(opener.requests) == 3 and "thinking" not in opener.payload(2)
    assert not backend.capabilities.reasoning_effort


def test_thinking_kept_when_the_retry_fails_too():
    backend, opener = _backend(http_error(URL, 400, "bad image"), http_error(URL, 400, "bad image"))
    with pytest.raises(HTTPStatusError):
        _run(backend, GenerationRequest([Message.user("q")]))
    assert "thinking" in backend.build_payload(GenerationRequest([Message.user("q")]), "m", False)


def test_video_and_audio_are_refused():
    caps = _backend()[0].capabilities
    assert not caps.video and not caps.audio and not caps.logprobs and caps.documents
    backend, _ = _backend()
    with pytest.raises(LLMUnavailable):
        backend.build_payload(GenerationRequest([Message.user("q", ContentPart.of_document("text/html", data=b""))]),
                              "m", False)


def test_list_models_and_health():
    models = {"data": [{"id": "claude-opus-5-5"}, {"id": "claude-haiku-5-5"}]}
    backend, opener = _backend(json_response(models), json_response(models))
    assert backend.list_models(timeout=5) == ["claude-opus-5-5", "claude-haiku-5-5"]
    assert opener.header("x-api-key") == "sk-test"
    assert backend.health(timeout=5).ready
    backend, _ = _backend(http_error("https://api.anthropic.com/v1/models", 401, "invalid x-api-key"))
    status = backend.health(timeout=5)
    assert status.reachable and not status.ready


def test_user_agent_names_the_application():
    backend, opener = _backend(_message(), user_agent="Spracherwerb")
    _run(backend, GenerationRequest([Message.user("q")]))
    assert opener.header("user-agent") == "Spracherwerb"
