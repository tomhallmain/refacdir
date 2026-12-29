"""Tests for the request counts and daily limit (extensions/llm/usage.py)."""

import pytest

from extensions.llm import LLMClient, LLMSettings, LLMUnavailable, usage
from test.extensions_llm.fakes import FakeBackend, text_script

REMOTE = "https://api.example.com/v1"


@pytest.fixture(autouse=True)
def _fresh_counts(monkeypatch):
    usage.reset_usage()
    monkeypatch.setattr(usage, "today", lambda: "2026-12-16")
    yield
    usage.reset_usage()


def _client(*scripts, **settings):
    backend = FakeBackend(*scripts)
    return LLMClient(LLMSettings(model="m", state_key="usage_test", **settings), backend), backend


def test_requests_are_counted_per_server():
    client, _ = _client(text_script("a"), text_script("b"), base_url=REMOTE)
    from extensions.llm import GenerationRequest, Message
    for _i in range(2):
        client.generate(GenerationRequest([Message.user("q")]))
    assert usage.counts(client.settings) == (2, 2)
    other = LLMSettings(base_url="http://127.0.0.1:9999")
    assert usage.counts(other) == (0, 0)


def test_daily_limit_stops_requests_to_a_remote_server():
    from extensions.llm import GenerationRequest, Message
    client, backend = _client(text_script("a"), text_script("b"), base_url=REMOTE, daily_request_limit=1)
    client.generate(GenerationRequest([Message.user("q")]))
    with pytest.raises(LLMUnavailable):
        client.generate(GenerationRequest([Message.user("q")]))
    assert len(backend.calls) == 1
    # The limit is not a server failure.
    assert not client.is_failing()


def test_local_servers_are_not_limited():
    settings = LLMSettings(base_url="http://127.0.0.1:8080/v1", daily_request_limit=1)
    usage.record_request(settings)
    usage.record_request(settings)
    assert usage.counts(settings) == (2, 2)


def test_daily_counts_survive_a_restart_and_reset_the_next_day(tmp_path, monkeypatch):
    settings = LLMSettings(base_url=REMOTE, history_dir=str(tmp_path), daily_request_limit=2)
    usage.record_request(settings)
    usage.record_request(settings)
    usage.reset_usage()  # as after a restart
    assert usage.counts(settings) == (0, 2)
    with pytest.raises(LLMUnavailable):
        usage.record_request(settings)
    monkeypatch.setattr(usage, "today", lambda: "2026-12-17")
    usage.record_request(settings)
    assert usage.counts(settings) == (1, 1)


def test_local_counts_are_not_written_to_disk(tmp_path):
    # Its own directory: the root conftest puts cache/configs/logs in tmp_path.
    history_dir = tmp_path / "history"
    history_dir.mkdir()
    settings = LLMSettings(base_url="http://127.0.0.1:8080/v1", history_dir=str(history_dir))
    usage.record_request(settings)
    assert list(history_dir.iterdir()) == []
    assert usage.counts(settings) == (1, 1)


def test_negative_limit_is_invalid():
    with pytest.raises(ValueError):
        LLMSettings(daily_request_limit=-1)


def test_remote_detection():
    assert LLMSettings(base_url=REMOTE).is_remote
    assert not LLMSettings().is_remote
