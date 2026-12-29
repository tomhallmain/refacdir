"""Tests for refacdir/llm/client.py, against the package's scripted fake backend."""

import pytest

import refacdir.llm.client as client_module
from extensions.llm import LLMClient, LLMSettings
from extensions.llm.types import Delta, Final
from refacdir.llm.client import LLM, LLMResponseException, LLMUnavailable
from test.extensions_llm.fakes import FakeBackend, text_script


def _llm(*scripts):
    backend = FakeBackend(*scripts)
    return LLM(LLMClient(LLMSettings(model="m"), backend)), backend


def test_sends_system_prompt_and_query():
    llm, backend = _llm(text_script("hello"))
    result = llm.generate_response("a question", system_prompt="the rules")
    assert result.response == "hello"
    assert result.truncated is False
    messages = backend.calls[0]["req"].messages
    assert [(m.role, m.text) for m in messages] == [("system", "the rules"), ("user", "a question")]


def test_reasoning_is_not_part_of_the_response():
    llm, _backend = _llm(text_script("<think>let me see</think>{}"))
    assert llm.generate_response("q").response == "{}"


def test_empty_response_raises():
    llm, _backend = _llm(text_script("   "))
    with pytest.raises(LLMResponseException):
        llm.generate_response("q")


def test_response_cut_off_while_reasoning_is_reported_as_truncated():
    llm, _backend = _llm([Delta(reasoning="still thinking"), Final("length")])
    result = llm.generate_response("q")
    assert result.response == ""
    assert result.truncated is True


def test_client_is_looked_up_for_each_request(monkeypatch):
    clients = [
        LLMClient(LLMSettings(model="m"), FakeBackend(text_script(answer))) for answer in ("first", "second")
    ]
    monkeypatch.setattr(client_module, "get_llm_client", lambda: clients.pop(0))
    llm = LLM()
    assert [llm.generate_response("q").response for _i in range(2)] == ["first", "second"]


def test_unreachable_default_server_is_unavailable():
    """The test config's address refuses connections."""
    with pytest.raises(LLMUnavailable):
        LLM().generate_response("q")
