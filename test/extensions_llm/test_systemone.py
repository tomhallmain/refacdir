"""Tests for extensions/llm/backends/systemone.py, against canned responses
in the audio service's /v1/systemone format."""

import base64
import urllib.error

import pytest

from extensions.llm import LLMClient, yes_no_from_probability
from extensions.llm.backends import create_backend
from extensions.llm.backends.systemone import SystemOneBackend
from extensions.llm.cancel import CancelToken
from extensions.llm.errors import LLMResponseException, LLMUnavailable
from extensions.llm.settings import LLMSettings
from extensions.llm.types import ContentPart, Delta, Final, GenerationRequest, Message
from test.extensions_llm.fakes import FakeOpener, http_error, json_response

URL = "http://127.0.0.1:8000/v1/systemone"
AUDIO = ContentPart.of_audio(b"RIFFwav", "audio/wav", source_path="/m/a.mp3")


def _backend(*items, **settings):
    opener = FakeOpener(*items)
    return SystemOneBackend(LLMSettings(backend="systemone", **settings), opener), opener


def _req(question="Is someone singing?", *parts):
    return GenerationRequest([Message.system("ignored"), Message.user(question, *(parts or (AUDIO,)))])


def _answer(probability):
    return json_response({"answers": {"answer": {"probability": probability}}})


def _run(backend, req):
    return list(backend.generate(req, model="systemone", stream=False, timeout=5, cancel=CancelToken()))


def test_create_backend_picks_systemone():
    assert isinstance(create_backend(LLMSettings(backend="systemone")), SystemOneBackend)


def test_payload_follows_the_audio_module():
    backend, _ = _backend(language="PL")
    assert backend.build_payload(_req()) == {
        "state": "",
        "lang": "pl",
        "media": [{"type": "audio", "data": base64.b64encode(b"RIFFwav").decode("ascii")}],
        "questions": {"answer": {"type": "noul", "instructions": "Is someone singing?"}},
    }


def test_answer_is_the_probability_of_yes():
    backend, opener = _backend(_answer(0.83))
    events = _run(backend, _req())
    assert opener.requests[0].full_url == URL
    assert events[0] == Delta(text="yes")
    assert isinstance(events[1], Final) and events[1].yes_probability == 0.83
    assert _run(_backend(_answer(0.2))[0], _req())[0] == Delta(text="no")


def test_non_audio_media_is_refused():
    backend, opener = _backend()
    with pytest.raises(LLMUnavailable):
        _run(backend, _req("q", ContentPart.of_image(b"x", "image/png")))
    assert opener.requests == []


def test_question_and_audio_are_required():
    backend, _ = _backend()
    with pytest.raises(LLMUnavailable):
        backend.build_payload(_req("  "))
    with pytest.raises(LLMUnavailable):
        backend.build_payload(GenerationRequest([Message.user("q")]))


@pytest.mark.parametrize("body", [{}, {"answers": {"answer": {}}}, {"answers": {"answer": {"probability": "high"}}}])
def test_missing_probability_is_an_error(body):
    backend, _ = _backend(json_response(body))
    with pytest.raises(LLMResponseException):
        _run(backend, _req())


def test_health_counts_any_http_answer_as_up():
    backend, _ = _backend(http_error("http://127.0.0.1:8000/", 404))
    assert backend.health(timeout=1).reachable
    backend, _ = _backend(urllib.error.URLError("refused"))
    status = backend.health(timeout=1)
    assert not status.reachable and status.detail


def test_client_passes_the_probability_on():
    opener = FakeOpener(_answer(0.9))
    client = LLMClient(LLMSettings(backend="systemone", state_key="audio_test"), opener=opener)
    result = client.generate(_req())
    assert (result.text, result.yes_probability, result.model) == ("yes", 0.9, "systemone")


@pytest.mark.parametrize("probability, answer, confidence", [
    (0.9, True, 0.9), (0.5, True, 0.5), (0.25, False, 0.75), (1.7, True, 1.0), (-1, False, 1.0),
])
def test_yes_no_from_probability(probability, answer, confidence):
    result = yes_no_from_probability(probability)
    assert result.answer is answer
    assert result.confidence == pytest.approx(confidence)
