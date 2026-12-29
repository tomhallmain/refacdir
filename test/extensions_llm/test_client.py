"""Tests for extensions/llm/client.py, against a scripted fake backend."""

import json
import threading
import time

import pytest

from extensions.llm import client as client_module
from extensions.llm.backends.base import HealthStatus
from extensions.llm.cancel import CancelToken
from extensions.llm.client import (
    FAILURE_COOLDOWN_SECONDS,
    FAILURE_THRESHOLD,
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    LLMClient,
    _RequestGate,
)
from extensions.llm.errors import LLMGenerationCancelled, LLMResponseException, LLMUnavailable
from extensions.llm.redundancy import RedundancyVerdict
from extensions.llm.settings import LLMSettings
from extensions.llm.transport import HTTPStatusError
from extensions.llm.types import BackendCapabilities, ContentPart, Delta, Final, GenerationRequest, Message
from test.extensions_llm.fakes import FakeBackend, text_script


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _req(text="q", *media, **kwargs):
    return GenerationRequest([Message.user(text, *media)], **kwargs)


def _client(*scripts, settings=None, clock=None, **backend_kwargs):
    backend = FakeBackend(*scripts, **backend_kwargs)
    client = LLMClient(settings or LLMSettings(model="m"), backend, clock=clock or Clock())
    return client, backend


# -- Results ----------------------------------------------------------------

def test_text_result():
    client, backend = _client(text_script("It is ", "a cat."))
    result = client.generate(_req())
    assert result.text == "It is a cat."
    assert result.finish_reason == "stop"
    assert not result.truncated
    assert backend.calls[0]["model"] == "m"


def test_separate_reasoning_is_inlined_then_split():
    script = [Delta(reasoning="hmm "), Delta(reasoning="ok"), Delta(text="Yes"), Final("stop")]
    client, _ = _client(script)
    result = client.generate(_req())
    assert result.raw_text == "<think>hmm ok</think>Yes"
    assert result.reasoning == "hmm ok"
    assert result.text == "Yes"


def test_reasoning_still_open_at_the_end_is_closed():
    client, _ = _client([Delta(reasoning="unfinished"), Final("length")])
    result = client.generate(_req())
    assert result.raw_text == "<think>unfinished</think>"
    assert result.text == ""
    assert result.truncated and result.truncation_reason == "length"


def test_stream_callback_sees_every_delta_then_done():
    chunks = []
    client, _ = _client(text_script("a", "b"))
    client.generate(_req(), on_chunk=chunks.append)
    assert [(c.text, c.accumulated, c.done) for c in chunks] == [
        ("a", "a", False), ("b", "ab", False), ("", "ab", True)
    ]


def test_logprobs_are_collected():
    from extensions.llm.types import TokenLogprob

    client, _ = _client([Delta(text="Yes", logprobs=[TokenLogprob("Yes", -0.1)]), Final("stop")])
    assert client.generate(_req()).logprobs[0].token == "Yes"


def test_stream_setting_and_request_override():
    client, backend = _client(text_script("a"), text_script("b"), settings=LLMSettings(model="m", use_streaming=True))
    client.generate(_req())
    client.generate(_req(stream=False))
    assert [c["stream"] for c in backend.calls] == [True, False]


# -- Redundancy -------------------------------------------------------------

class StopAfter:
    def __init__(self, n, truncate_to=None):
        self.n = n
        self.seen = 0
        self.truncate_to = truncate_to

    def on_chunk(self, chunk):
        self.seen += 1
        if self.seen >= self.n:
            return RedundancyVerdict(True, reason="test_stop", truncate_to=self.truncate_to)
        return RedundancyVerdict(False)


def test_redundancy_stop_closes_the_stream_and_marks_truncation():
    client, backend = _client(text_script("a", "b", "c", "d"))
    result = client.generate(_req(), redundancy_policy=StopAfter(2, truncate_to="a"))
    assert result.text == "a"
    assert result.truncated and result.truncation_reason == "test_stop"
    assert backend.closed[0]["value"]
    assert backend.calls[0]["stream"] is True


def test_redundancy_from_settings():
    settings = LLMSettings(model="m", stream_redundancy=True, thinking_budget_chars=5)
    client, _ = _client([Delta(reasoning="x" * 10), Delta(text="never"), Final("stop")], settings=settings)
    result = client.generate(_req())
    assert result.truncation_reason == "thinking_budget_exceeded"
    assert result.text == ""


def test_redundancy_can_be_switched_off_per_call():
    settings = LLMSettings(model="m", stream_redundancy=True, thinking_budget_chars=5)
    client, backend = _client([Delta(reasoning="x" * 10), Delta(text="ok"), Final("stop")], settings=settings)
    assert client.generate(_req(), redundancy_policy=None).text == "ok"
    assert backend.calls[0]["stream"] is False


# -- Models, capabilities, timeouts -----------------------------------------

def test_model_from_request_then_settings_then_server():
    client, backend = _client(text_script("a"), text_script("b"), settings=LLMSettings(), models=["first", "second"])
    client.generate(_req(model="chosen"))
    client.generate(_req())
    assert [c["model"] for c in backend.calls] == ["chosen", "first"]


def test_no_models_is_unavailable():
    client, _ = _client(text_script("a"), settings=LLMSettings(), models=[])
    with pytest.raises(LLMUnavailable):
        client.generate(_req())


@pytest.mark.parametrize(
    "part",
    [
        ContentPart.of_image(b"x", "image/png"),
        ContentPart.of_video("video/mp4", data=b"x"),
        ContentPart.of_document("application/pdf", data=b"x"),
    ],
)
def test_missing_capability_refuses_without_contacting_server(part):
    client, backend = _client(text_script("a"), capabilities=BackendCapabilities())
    with pytest.raises(LLMUnavailable):
        client.generate(_req("q", part))
    assert backend.calls == []
    assert client.failure_count() == 0


def test_timeout_from_request_settings_and_thinking_models():
    settings = LLMSettings(model="m", timeout_seconds=20)
    client, backend = _client(text_script("a"), text_script("b"), text_script("c"), settings=settings)
    client.generate(_req(timeout=3))
    client.generate(_req())
    client.generate(_req(model="qwen3:14b"))
    assert [c["timeout"] for c in backend.calls] == [3, 20, 300]


def test_thinking_model_setting_overrides_name():
    client = LLMClient(LLMSettings(thinking_model=False), FakeBackend())
    assert not client.is_thinking_model("deepseek-r1:14b")


def test_overall_deadline():
    clock = Clock()

    def tick():
        clock.now += 4

    client, _ = _client(text_script("a", "b", "c"), clock=clock, on_event=tick)
    with pytest.raises(LLMResponseException):
        client.generate(_req(timeout=5))


# -- Failures and cancellation ----------------------------------------------

def test_failures_count_up_and_block_until_cooldown():
    clock = Clock()
    error = LLMResponseException("boom")
    scripts = [[error]] * FAILURE_THRESHOLD + [text_script("back")]
    client, backend = _client(*scripts, clock=clock)
    for _ in range(FAILURE_THRESHOLD):
        with pytest.raises(LLMResponseException):
            client.generate(_req())
    assert client.is_failing()
    with pytest.raises(LLMUnavailable):
        client.generate(_req())
    assert len(backend.calls) == FAILURE_THRESHOLD

    clock.now += FAILURE_COOLDOWN_SECONDS
    assert not client.is_failing()
    assert client.generate(_req()).text == "back"
    assert client.failure_count() == 0


def test_failure_state_is_shared_by_state_key():
    first, _ = _client([LLMResponseException("x")])
    with pytest.raises(LLMResponseException):
        first.generate(_req())
    other = LLMClient(LLMSettings(model="m"), FakeBackend())
    assert other.failure_count() == 1
    separate = LLMClient(LLMSettings(model="m", state_key="chat"), FakeBackend())
    assert separate.failure_count() == 0


@pytest.mark.parametrize("status, counted", [(400, 0), (404, 0), (500, 1), (503, 1)])
def test_only_server_errors_count_as_failures(status, counted):
    client, _ = _client([HTTPStatusError("refused", status, "body")])
    with pytest.raises(LLMResponseException):
        client.generate(_req())
    assert client.failure_count() == counted


def test_unexpected_exception_is_wrapped_and_counted():
    client, _ = _client([RuntimeError("bug")])
    with pytest.raises(LLMResponseException):
        client.generate(_req())
    assert client.failure_count() == 1


def test_cancellation_is_not_counted():
    token = CancelToken()
    client, backend = _client(text_script("a", "b"), on_event=token.cancel)
    with pytest.raises(LLMGenerationCancelled):
        client.generate(_req(), cancel=token)
    assert client.failure_count() == 0
    assert backend.closed[0]["value"]


# -- Request gate -----------------------------------------------------------

def test_gate_admits_interactive_before_waiting_background():
    gate = _RequestGate(1)
    gate.acquire(PRIORITY_BACKGROUND, None)
    order = []

    def waiter(priority, name):
        gate.acquire(priority, None)
        order.append(name)
        gate.release()

    background = threading.Thread(target=waiter, args=(PRIORITY_BACKGROUND, "background"))
    background.start()
    while gate.waiting < 1:
        time.sleep(0.01)
    interactive = threading.Thread(target=waiter, args=(PRIORITY_INTERACTIVE, "interactive"))
    interactive.start()
    while gate.waiting < 2:
        time.sleep(0.01)
    gate.release()
    background.join(5)
    interactive.join(5)
    assert order == ["interactive", "background"]


def test_gate_wait_can_be_cancelled():
    gate = _RequestGate(1)
    gate.acquire(PRIORITY_BACKGROUND, None)
    token = CancelToken()
    threading.Timer(0.05, token.cancel).start()
    with pytest.raises(LLMGenerationCancelled):
        gate.acquire(PRIORITY_INTERACTIVE, token)
    assert gate.waiting == 0
    gate.release()
    gate.acquire(PRIORITY_BACKGROUND, None)


def test_gate_is_released_after_failure():
    client, _ = _client([LLMResponseException("x")], text_script("ok"))
    with pytest.raises(LLMResponseException):
        client.generate(_req())
    assert client.generate(_req()).text == "ok"


# -- Health and history -----------------------------------------------------

def test_health_is_cached():
    clock = Clock()
    client, backend = _client(clock=clock, health=HealthStatus(True, False))
    assert not client.is_available()
    client.is_available()
    assert backend.health_calls == 1
    clock.now += client_module.HEALTH_CACHE_SECONDS
    client.is_available()
    assert backend.health_calls == 2


def test_history_records_media_by_path_only(tmp_path):
    settings = LLMSettings(model="m", track_prompts_and_responses=True, history_dir=str(tmp_path))
    client, _ = _client(text_script("<think>r</think>Yes"), settings=settings)
    image = ContentPart.of_image(b"SECRET-BYTES", "image/png", source_path="/media/a.png")
    client.generate(_req("Is it a cat?", image))
    raw = open(client.history_file(), encoding="utf-8").read()
    assert "SECRET-BYTES" not in raw and "U0VDUkVU" not in raw
    item = json.loads(raw)["items"][0]
    assert item["messages"][0]["media"] == [{"kind": "image", "mime_type": "image/png", "source": "/media/a.png"}]
    assert item["response"] == "<think>r</think>Yes"


def test_history_records_tags(tmp_path):
    settings = LLMSettings(model="m", track_prompts_and_responses=True, history_dir=str(tmp_path))
    client, _ = _client(text_script("Yes"), text_script("No"), settings=settings)
    req = _req()
    req.history_tags = {"run_id": "r1", "node": "n1"}
    client.generate(req)
    client.generate(_req())
    items = json.load(open(client.history_file(), encoding="utf-8"))["items"]
    assert items[0]["tags"] == {"run_id": "r1", "node": "n1"}
    assert "tags" not in items[1]


def test_no_history_without_tracking(tmp_path):
    # Its own directory: the root conftest puts cache/configs/logs in tmp_path.
    history_dir = tmp_path / "history"
    history_dir.mkdir()
    client, _ = _client(text_script("a"), settings=LLMSettings(model="m", history_dir=str(history_dir)))
    client.generate(_req())
    assert list(history_dir.iterdir()) == []


def test_server_software_asks_backends_that_can_tell():
    backend = FakeBackend()
    client = LLMClient(LLMSettings(model="m"), backend)
    assert client.server_software() == ""
    backend.server_software = lambda *, timeout: "vLLM"
    assert client.server_software() == "vLLM"


def test_server_software_is_empty_when_the_server_is_unreachable():
    backend = FakeBackend()

    def unreachable(*, timeout):
        raise LLMUnavailable("down")

    backend.server_software = unreachable
    assert LLMClient(LLMSettings(model="m"), backend).server_software() == ""
