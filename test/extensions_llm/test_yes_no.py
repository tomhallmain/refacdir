"""Tests for extensions/llm/yes_no.py."""

import math

import pytest

from extensions.llm.types import TokenLogprob
from extensions.llm.yes_no import YesNo, parse_yes_no


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Yes", True),
        ("no.", False),
        ("TRUE", True),
        ("**Yes**, it is.", True),
        ("Nein, das ist kein Hund.", False),
        ("Oui", True),
        ("Sí", True),
        ('{"answer": true}', True),
        ('{"answer": "no"}', False),
        ('```json\n{"Answer": "Yes"}\n```', True),
        ('{"verdict": false}', False),
        ('{"answer": "no"} yes', False),
        ("<think>Maybe yes... no wait</think>No", False),
        ("The answer is yes.", True),
        ("Yes and no", True),
        ("It is hard to say: yes or no", None),
        ("I cannot tell.", None),
        (
            "The picture shows a field at dusk and there is no obvious subject "
            "that would settle the question either way",
            None,
        ),
        ("<think>yes</think>", None),
        ("", None),
    ],
)
def test_parse_yes_no(text, expected):
    result = parse_yes_no(text)
    assert result.answer is expected
    assert result.raw == text


@pytest.mark.parametrize(
    "text, kind",
    [
        ("Yes", "yes"),
        ("No.", "no"),
        ("unsure", "unclear"),
        ("No, I can't help with that.", "refusal"),
        ("I'm sorry, but I cannot assist with this request.", "refusal"),
        ("As an AI, I must decline.", "refusal"),
        ("Es tut mir leid, dabei kann ich nicht helfen.", "refusal"),
        ("Ich kann keine Bewertung abgeben.", "refusal"),
        ("I can't tell from this image.", "unclear"),
        ("Ich kann das nicht erkennen.", "unclear"),
        ("No, there is no blood.", "no"),
        ("<think>I'm sorry, I cannot decide yet</think>Yes", "yes"),
        ('{"answer": "no", "note": "I cannot see a face"}', "no"),
    ],
)
def test_reply_kind(text, kind):
    result = parse_yes_no(text)
    assert result.kind == kind
    assert result.refused is (kind == "refusal")


def test_confidence_from_top_logprobs():
    token = TokenLogprob(
        "Yes",
        math.log(0.7),
        top=[("Yes", math.log(0.7)), ("No", math.log(0.2)), ("Maybe", math.log(0.1))],
    )
    result = parse_yes_no("Yes", [token])
    assert result.answer is True
    assert result.confidence == pytest.approx(0.7 / 0.9)


def test_confidence_without_alternatives_uses_the_token():
    result = parse_yes_no("No", [TokenLogprob(" no", math.log(0.8))])
    assert result.confidence == pytest.approx(1.0)


def test_confidence_skips_inline_reasoning_tokens():
    tokens = [TokenLogprob(t, math.log(0.99)) for t in ("<", "think", ">", "No", "</", "think", ">")]
    tokens.append(
        TokenLogprob("Yes", math.log(0.6), top=[("Yes", math.log(0.6)), ("No", math.log(0.4))])
    )
    result = parse_yes_no("<think>No</think>Yes", tokens)
    assert result.answer is True
    assert result.confidence == pytest.approx(0.6)


def test_no_confidence_without_logprobs():
    assert parse_yes_no("Yes").confidence is None


@pytest.mark.parametrize(
    "result, expected, min_confidence, meets",
    [
        (YesNo(True, 0.9), True, 0.8, True),
        (YesNo(True, 0.9), True, 0.95, False),
        (YesNo(True, 0.9), False, None, False),
        (YesNo(True, None), True, 0.99, True),
        (YesNo(None), True, None, False),
        (YesNo(False, 0.7), False, None, True),
    ],
)
def test_meets(result, expected, min_confidence, meets):
    assert result.meets(expected, min_confidence) is meets


# -- "unsure" as an allowed answer ----------------------------------------------------

@pytest.mark.parametrize("text", ["unsure", "Unsure.", "**UNSURE**", '{"answer": "unsure"}'])
def test_unsure_is_its_own_kind_when_allowed(text):
    result = parse_yes_no(text, allow_unsure=True)
    assert result.answer is None and result.unsure and not result.refused
    assert result.kind == "unsure"
    assert result.final
    assert not result.meets(True) and not result.meets(False)


@pytest.mark.parametrize("text", ["unsure", '{"answer": "unsure"}'])
def test_unsure_is_unclear_when_not_allowed(text):
    result = parse_yes_no(text)
    assert result.kind == "unclear"
    assert not result.final


@pytest.mark.parametrize("text, kind", [("maybe", "unclear"), ("Yes", "yes"), ("No", "no")])
def test_other_replies_keep_their_kind_when_unsure_is_allowed(text, kind):
    assert parse_yes_no(text, allow_unsure=True).kind == kind


def test_unsure_probability_lowers_the_confidence_when_allowed():
    token = TokenLogprob(
        "yes",
        math.log(0.45),
        top=[("yes", math.log(0.45)), ("unsure", math.log(0.40)), ("no", math.log(0.15))],
    )
    assert parse_yes_no("yes", [token]).confidence == pytest.approx(0.75)
    assert parse_yes_no("yes", [token], allow_unsure=True).confidence == pytest.approx(0.45)


def test_a_split_unsure_token_counts():
    token = TokenLogprob(
        "yes",
        math.log(0.5),
        top=[("yes", math.log(0.5)), ("uns", math.log(0.5)), ("un", math.log(0.1))],
    )
    # "uns" starts "unsure"; "un" is too short to tell.
    assert parse_yes_no("yes", [token], allow_unsure=True).confidence == pytest.approx(0.5)
