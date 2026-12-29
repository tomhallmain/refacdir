"""Tests for extensions/llm/transport.py."""

import socket
import urllib.error

import pytest

from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMGenerationCancelled, LLMResponseException, LLMUnavailable
from extensions.llm.transport import HTTPStatusError, Transport, iter_lines, iter_sse_data
from test.extensions_llm.fakes import FakeOpener, FakeResponse, http_error, json_response


def _lines(text):
    return [line.encode("utf-8") for line in text.splitlines(keepends=True)]


def test_sse_events_comments_and_multiline_data():
    body = ": keep-alive\n\ndata: one\n\nevent: x\ndata: two\ndata: lines\n\ndata:three\n"
    assert list(iter_sse_data(_lines(body))) == ["one", "two\nlines", "three"]


def test_sse_crlf_line_endings():
    assert list(iter_sse_data(_lines("data: a\r\n\r\ndata: b\r\n\r\n"))) == ["a", "b"]


def test_iter_lines_raises_cancelled_when_closed_by_cancel():
    response = FakeResponse("a\nb\nc\n")
    token = CancelToken()
    token.register(response.close)
    lines = iter_lines(response, token, timeout=5)
    assert next(lines) == b"a\n"
    token.cancel()
    with pytest.raises(LLMGenerationCancelled):
        next(lines)


def test_iter_lines_read_error_without_cancel_is_a_response_failure():
    response = FakeResponse("a\n")
    response.close()
    with pytest.raises(LLMResponseException):
        next(iter_lines(response, CancelToken(), timeout=5))


def test_open_posts_json_with_bearer_key():
    opener = FakeOpener(json_response({"ok": True}))
    transport = Transport("http://h:1/v1/", api_key="k", opener=opener)
    transport.open(transport.url("chat/completions"), {"a": 1}, timeout=5)
    req = opener.requests[0]
    assert req.full_url == "http://h:1/v1/chat/completions"
    assert req.get_method() == "POST"
    assert opener.payload() == {"a": 1}
    assert opener.header("Authorization") == "Bearer k"


def test_open_without_key_sends_no_authorization():
    opener = FakeOpener(json_response({}))
    Transport("http://h:1", opener=opener).open("http://h:1/x", timeout=5)
    assert opener.header("Authorization") is None
    assert opener.requests[0].get_method() == "GET"


def test_http_error_keeps_status_and_body():
    opener = FakeOpener(http_error("http://h:1/x", 404, '{"error": "model not found"}'))
    with pytest.raises(HTTPStatusError) as info:
        Transport("http://h:1", opener=opener).open("http://h:1/x", timeout=5)
    assert info.value.status == 404
    assert "model not found" in info.value.body


def test_connection_refused_is_unavailable():
    opener = FakeOpener(urllib.error.URLError(ConnectionRefusedError(111, "refused")))
    with pytest.raises(LLMUnavailable):
        Transport("http://h:1", opener=opener).open("http://h:1/x", timeout=5)


def test_timeout_is_a_failure_but_not_unavailable():
    opener = FakeOpener(urllib.error.URLError(socket.timeout("timed out")))
    with pytest.raises(LLMResponseException) as info:
        Transport("http://h:1", opener=opener).open("http://h:1/x", timeout=5)
    assert not isinstance(info.value, LLMUnavailable)


def test_open_after_cancel_sends_nothing():
    opener = FakeOpener()
    token = CancelToken()
    token.cancel()
    with pytest.raises(LLMGenerationCancelled):
        Transport("http://h:1", opener=opener).open("http://h:1/x", timeout=5, cancel=token)
    assert opener.requests == []


def test_cancel_closes_open_response():
    response = FakeResponse("")
    token = CancelToken()
    Transport("http://h:1", opener=FakeOpener(response)).open("http://h:1/x", timeout=5, cancel=token)
    token.cancel()
    assert response.closed
