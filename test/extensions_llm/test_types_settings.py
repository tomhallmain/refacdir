"""Tests for extensions/llm/types.py, settings.py and cancel.py."""

import threading

import pytest

from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMGenerationCancelled, LLMResponseException
from extensions.llm.settings import AUTO, LLMSettings
from extensions.llm.types import ContentPart, GenerationRequest, Message


# ---------------------------------------------------------------------------
# Content parts and messages
# ---------------------------------------------------------------------------

def _image():
    return ContentPart.of_image(b"\x89PNG", "image/png", source_path="/m/a.png")


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(kind="sound", text="x"),
        dict(kind="text", text="x", data=b"1"),
        dict(kind="image", mime_type="image/png"),
        dict(kind="image", data=b"1", path="/a.png", mime_type="image/png"),
        dict(kind="image", data=b"1"),
    ],
)
def test_invalid_content_parts(kwargs):
    with pytest.raises(ValueError):
        ContentPart(**kwargs)


def test_content_part_repr_leaves_out_bytes():
    assert "PNG" not in repr(_image())


def test_video_part_by_path():
    part = ContentPart.of_video("video/mp4", path="/m/v.mp4")
    assert part.is_media and part.data is None


def test_user_message_with_media():
    msg = Message.user("hi", _image())
    assert [p.kind for p in msg.parts] == ["text", "image"]
    assert msg.text == "hi"
    assert msg.has_media
    assert Message.user("", _image()).parts[0].kind == "image"


def test_unknown_role_raises():
    with pytest.raises(ValueError):
        Message("tool")


def test_generation_request_validation():
    with pytest.raises(ValueError):
        GenerationRequest(messages=[])
    with pytest.raises(ValueError):
        GenerationRequest(messages=[Message.user("q")], max_tokens=0)
    req = GenerationRequest(messages=[Message.system("s"), Message.user("q", _image())])
    assert req.has_media


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_default_settings_point_at_basalt_example_port():
    s = LLMSettings()
    assert s.resolved_base_url == "http://127.0.0.1:8080/v1"
    assert s.supports_vision == AUTO


def test_backend_is_normalized_and_picks_its_default_url():
    s = LLMSettings(backend=" Ollama ")
    assert s.backend == "ollama"
    assert s.resolved_base_url == "http://127.0.0.1:11434"


def test_base_url_trailing_slash_is_dropped():
    assert LLMSettings(base_url="http://host:9000/v1/").resolved_base_url == "http://host:9000/v1"


def test_unknown_backend_raises():
    with pytest.raises(ValueError):
        LLMSettings(backend="carrier_pigeon")


@pytest.mark.parametrize(
    "value, expected",
    [(None, AUTO), ("", AUTO), ("Auto", AUTO), ("on", True), ("false", False), (True, True)],
)
def test_tri_state_values(value, expected):
    assert LLMSettings(supports_video=value).supports_video == expected


def test_bad_tri_state_raises():
    with pytest.raises(ValueError):
        LLMSettings(thinking_model="sometimes")


def test_numeric_settings_are_checked():
    with pytest.raises(ValueError):
        LLMSettings(timeout_seconds=0)
    with pytest.raises(ValueError):
        LLMSettings(image_max_dim=10)
    assert LLMSettings(max_concurrent_requests=0).max_concurrent_requests == 1


def test_settings_repr_hides_api_key():
    assert "secret-key" not in repr(LLMSettings(api_key="secret-key"))


# ---------------------------------------------------------------------------
# CancelToken
# ---------------------------------------------------------------------------

def test_cancel_runs_registered_closer_once():
    calls = []
    token = CancelToken()
    token.register(lambda: calls.append(1))
    token.cancel()
    token.cancel()
    assert calls == [1]
    assert token.is_cancelled


def test_unregistered_closer_is_not_called():
    calls = []
    token = CancelToken()
    unregister = token.register(lambda: calls.append(1))
    unregister()
    token.cancel()
    assert calls == []


def test_register_after_cancel_closes_immediately():
    calls = []
    token = CancelToken()
    token.cancel()
    token.register(lambda: calls.append(1))
    assert calls == [1]


def test_failing_closer_does_not_propagate():
    token = CancelToken()

    def closer():
        raise OSError("already closed")

    token.register(closer)
    token.cancel()


def test_raise_if_cancelled():
    token = CancelToken()
    token.raise_if_cancelled()
    token.cancel()
    with pytest.raises(LLMGenerationCancelled):
        token.raise_if_cancelled()


def test_cancellation_is_not_a_response_failure():
    assert not issubclass(LLMGenerationCancelled, LLMResponseException)


def test_wait_returns_when_cancelled_from_another_thread():
    token = CancelToken()
    threading.Timer(0.05, token.cancel).start()
    assert token.wait(5.0) is True
