"""Tests for extensions/llm/backends/openai_compat.py, against canned
responses in the OpenAI chat-completions format."""

import math

import pytest

from extensions.llm.backends.openai_compat import OpenAICompatibleBackend
from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMResponseException, LLMUnavailable
from extensions.llm.settings import LLMSettings
from extensions.llm.transport import HTTPStatusError
from extensions.llm.types import ContentPart, Delta, Final, GenerationRequest, Message
from test.extensions_llm.fakes import (
    FakeOpener,
    FakeResponse,
    chat_chunk,
    http_error,
    json_response,
    sse_response,
)

URL = "http://127.0.0.1:8080/v1/chat/completions"


def _backend(*items, **settings):
    opener = FakeOpener(*items)
    return OpenAICompatibleBackend(LLMSettings(**settings), opener), opener


def _run(backend, req, stream=False):
    return list(backend.generate(req, model="m", stream=stream, timeout=5, cancel=CancelToken()))


def _image():
    return ContentPart.of_image(b"abc", "image/png")


# -- Payload ----------------------------------------------------------------

def test_text_only_messages_are_plain_strings():
    backend, _ = _backend()
    payload = backend.build_payload(
        GenerationRequest([Message.system("s"), Message.user("q")]), "m", stream=False
    )
    assert payload["messages"] == [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
    assert payload["model"] == "m"
    assert payload["stream"] is False
    assert "stream_options" not in payload


def test_media_message_uses_typed_parts_with_data_urls():
    backend, _ = _backend()
    video = ContentPart.of_video("video/mp4", data=b"vid")
    payload = backend.build_payload(GenerationRequest([Message.user("what?", _image(), video)]), "m", False)
    assert payload["messages"][0]["content"] == [
        {"type": "text", "text": "what?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,YWJj"}},
        {"type": "video_url", "video_url": {"url": "data:video/mp4;base64,dmlk"}},
    ]


def test_video_by_path_is_read_when_sent(tmp_path):
    path = tmp_path / "v.mp4"
    path.write_bytes(b"vid")
    backend, _ = _backend()
    part = ContentPart.of_video("video/mp4", path=str(path))
    payload = backend.build_payload(GenerationRequest([Message.user("", part)]), "m", False)
    assert payload["messages"][0]["content"][0]["video_url"]["url"].endswith("dmlk")


def test_system_message_with_media_is_refused():
    backend, _ = _backend()
    msg = Message("system", [ContentPart.of_text("s"), _image()])
    with pytest.raises(ValueError):
        backend.build_payload(GenerationRequest([msg]), "m", False)


def test_documents_are_refused():
    backend, _ = _backend()
    doc = ContentPart.of_document("application/pdf", data=b"%PDF")
    with pytest.raises(LLMUnavailable):
        backend.build_payload(GenerationRequest([Message.user("q", doc)]), "m", False)


def test_optional_fields():
    backend, _ = _backend()
    req = GenerationRequest(
        [Message.user("q")],
        max_tokens=16,
        temperature=0,
        json_mode=True,
        reasoning_effort="none",
        top_logprobs=5,
    )
    payload = backend.build_payload(req, "m", stream=True)
    assert payload["max_tokens"] == 16
    assert payload["temperature"] == 0
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["reasoning_effort"] == "none"
    assert payload["logprobs"] is True and payload["top_logprobs"] == 5
    assert payload["stream_options"] == {"include_usage": True}


def test_session_id_header():
    backend, opener = _backend(json_response({"choices": [{"message": {"content": "hi"}}]}))
    _run(backend, GenerationRequest([Message.user("q")], session_id="chat-1"))
    assert opener.header("x-session-id") == "chat-1"


# -- Responses --------------------------------------------------------------

def test_buffered_response():
    body = {
        "choices": [{
            "message": {"content": "Yes", "reasoning_content": "looked"},
            "finish_reason": "stop",
            "logprobs": {"content": [{
                "token": "Yes", "logprob": math.log(0.9),
                "top_logprobs": [{"token": "Yes", "logprob": math.log(0.9)}, {"token": "No", "logprob": math.log(0.1)}],
            }]},
        }],
        "usage": {"prompt_tokens": 10, "completion_tokens": 1},
    }
    backend, _ = _backend(json_response(body))
    delta, final = _run(backend, GenerationRequest([Message.user("q")]))
    assert delta.text == "Yes" and delta.reasoning == "looked"
    assert delta.logprobs[0].top[1][0] == "No"
    assert final.finish_reason == "stop"
    assert final.usage.completion_tokens == 1


def test_buffered_response_without_choices_fails():
    backend, _ = _backend(json_response({"choices": []}))
    with pytest.raises(LLMResponseException):
        _run(backend, GenerationRequest([Message.user("q")]))


def test_stream_with_reasoning_field_and_usage():
    response = sse_response(
        chat_chunk(reasoning="Let me "),
        {"choices": [{"index": 0, "delta": {"reasoning": "look."}}]},
        chat_chunk(content="It is "),
        chat_chunk(content="a cat.", finish_reason="stop"),
        {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 4}},
    )
    backend, opener = _backend(response)
    events = _run(backend, GenerationRequest([Message.user("q")]), stream=True)
    deltas = [e for e in events if isinstance(e, Delta)]
    assert [d.reasoning for d in deltas] == ["Let me ", "look.", "", ""]
    assert "".join(d.text for d in deltas) == "It is a cat."
    final = events[-1]
    assert isinstance(final, Final)
    assert final.finish_reason == "stop"
    assert final.usage.completion_tokens == 4
    assert response.closed
    assert opener.payload()["stream"] is True


def test_stream_without_done_marker_still_ends():
    backend, _ = _backend(sse_response(chat_chunk(content="x", finish_reason="length"), done=False))
    events = _run(backend, GenerationRequest([Message.user("q")]), stream=True)
    assert events[-1].finish_reason == "length"


def test_stream_error_event():
    backend, _ = _backend(sse_response({"error": {"message": "out of memory"}}))
    with pytest.raises(LLMResponseException):
        _run(backend, GenerationRequest([Message.user("q")]), stream=True)


def test_stream_with_invalid_json_fails():
    backend, _ = _backend(sse_response("{not json"))
    with pytest.raises(LLMResponseException):
        _run(backend, GenerationRequest([Message.user("q")]), stream=True)


# -- Optional fields rejected -----------------------------------------------

def test_rejected_optional_fields_are_dropped_and_remembered():
    ok = json_response({"choices": [{"message": {"content": "yes"}}]})
    ok2 = json_response({"choices": [{"message": {"content": "no"}}]})
    backend, opener = _backend(http_error(URL, 400, "unknown field response_format"), ok, ok2)
    req = GenerationRequest([Message.user("q")], json_mode=True)
    assert _run(backend, req)[0].text == "yes"
    assert "response_format" in opener.payload(0)
    assert "response_format" not in opener.payload(1)
    assert not backend.capabilities.json_mode
    _run(backend, req)
    assert "response_format" not in opener.payload(2)


def test_optional_fields_kept_when_retry_fails_too():
    backend, _ = _backend(http_error(URL, 400, "bad image"), http_error(URL, 400, "bad image"))
    req = GenerationRequest([Message.user("q")], json_mode=True)
    with pytest.raises(HTTPStatusError):
        _run(backend, req)
    assert backend.capabilities.json_mode


def test_error_without_optional_fields_is_not_retried():
    backend, opener = _backend(http_error(URL, 400, "bad"))
    with pytest.raises(HTTPStatusError):
        _run(backend, GenerationRequest([Message.user("q")]))
    assert len(opener.requests) == 1


# -- Models and health ------------------------------------------------------

def test_list_models():
    backend, opener = _backend(json_response({"data": [{"id": "qwen4"}, {"id": "gemma4"}]}))
    assert backend.list_models(timeout=5) == ["qwen4", "gemma4"]
    assert opener.requests[0].full_url == "http://127.0.0.1:8080/v1/models"


@pytest.mark.parametrize("owners, expected", [
    (["vllm"], "vLLM"),
    (["llamacpp", "llamacpp"], "llama.cpp"),
    (["organization_owner"], "LM Studio"),
    (["library"], "Ollama"),
    (["someone"], ""),
    (["vllm", "llamacpp"], ""),
    ([None], ""),
])
def test_server_software_from_owned_by(owners, expected):
    entries = [{"id": f"m{i}", "owned_by": o} if o else {"id": f"m{i}"} for i, o in enumerate(owners)]
    backend, opener = _backend(json_response({"data": entries}))
    assert backend.server_software(timeout=5) == expected
    assert opener.requests[0].full_url == "http://127.0.0.1:8080/v1/models"


def test_health_reports_basalt_loading():
    backend, opener = _backend(json_response({"loaded": False}))
    status = backend.health(timeout=5)
    assert status.reachable and not status.ready
    assert opener.requests[0].full_url == "http://127.0.0.1:8080/health"


def test_health_503_while_loading():
    backend, _ = _backend(http_error("http://127.0.0.1:8080/health", 503, '{"progress": 0.4}'))
    status = backend.health(timeout=5)
    assert status.reachable and not status.ready


def test_health_falls_back_to_models():
    backend, opener = _backend(
        http_error("http://127.0.0.1:8080/health", 404), json_response({"data": [{"id": "m"}]})
    )
    assert backend.health(timeout=5).ready
    assert opener.requests[1].full_url.endswith("/v1/models")


def test_health_unreachable():
    import urllib.error

    backend, _ = _backend(urllib.error.URLError(ConnectionRefusedError(111, "refused")))
    status = backend.health(timeout=5)
    assert not status.reachable and not status.ready


def test_capabilities_follow_settings():
    backend, _ = _backend(supports_vision=False, supports_video="auto")
    caps = backend.capabilities
    assert not caps.vision
    assert caps.video
    assert not caps.documents


def test_plain_200_health_body_counts_as_ready():
    backend, _ = _backend(FakeResponse("OK"))
    assert backend.health(timeout=5).ready


# -- D5: fallbacks for hosted APIs ---------------------------------------------

def test_rejected_temperature_is_dropped_first_and_alone():
    ok = json_response({"choices": [{"message": {"content": "yes"}}]})
    backend, opener = _backend(http_error(URL, 400, "temperature must be 1"), ok)
    req = GenerationRequest([Message.user("q")], temperature=0, json_mode=True, top_logprobs=2)
    _run(backend, req)
    retry = opener.payload(1)
    assert "temperature" not in retry
    assert retry["response_format"] == {"type": "json_object"} and retry["logprobs"] is True
    assert backend.capabilities.json_mode and backend.capabilities.logprobs


def test_json_schema_falls_back_to_json_mode_then_to_nothing():
    schema = {"type": "object"}
    ok = json_response({"choices": [{"message": {"content": "{}"}}]})
    backend, opener = _backend(http_error(URL, 400, "no schema"), http_error(URL, 400, "no json"), ok)
    req = GenerationRequest([Message.user("q")], json_schema=schema)
    first = backend.build_payload(req, "m", stream=False)["response_format"]
    assert first == {"type": "json_schema",
                     "json_schema": {"name": "response", "strict": True, "schema": schema}}
    _run(backend, req)
    assert opener.payload(1)["response_format"] == {"type": "json_object"}
    assert "response_format" not in opener.payload(2)


def test_max_tokens_becomes_max_completion_tokens():
    ok = json_response({"choices": [{"message": {"content": "yes"}}]})
    backend, opener = _backend(http_error(URL, 400, "use max_completion_tokens"), ok)
    _run(backend, GenerationRequest([Message.user("q")], max_tokens=16))
    assert opener.payload(1)["max_completion_tokens"] == 16
    assert "max_tokens" not in opener.payload(1)


def test_fallbacks_are_undone_when_no_retry_succeeds():
    backend, opener = _backend(*(http_error(URL, 400, "bad image") for _i in range(3)))
    with pytest.raises(HTTPStatusError):
        _run(backend, GenerationRequest([Message.user("q")], temperature=0, max_tokens=4))
    assert len(opener.requests) == 3
    payload = backend.build_payload(GenerationRequest([Message.user("q")], temperature=0, max_tokens=4), "m", False)
    assert payload["temperature"] == 0 and payload["max_tokens"] == 4


def test_auto_video_is_off_for_a_remote_server():
    backend, _ = _backend(base_url="https://api.example.com/v1")
    assert not backend.capabilities.video
    backend, _ = _backend(base_url="https://api.example.com/v1", supports_video=True)
    assert backend.capabilities.video


def test_session_header_only_for_a_local_server():
    ok = json_response({"choices": [{"message": {"content": "a"}}]})
    backend, opener = _backend(ok)
    _run(backend, GenerationRequest([Message.user("q")], session_id="abc"))
    assert opener.header("x-session-id") == "abc"
    ok = json_response({"choices": [{"message": {"content": "a"}}]})
    backend, opener = _backend(ok, base_url="https://api.example.com/v1")
    _run(backend, GenerationRequest([Message.user("q")], session_id="abc"))
    assert opener.header("x-session-id") is None

