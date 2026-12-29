"""Tests for extensions/llm/redundancy.py."""

from extensions.llm.redundancy import DefaultRedundancyPolicy, truncate_duplicate_paragraph
from extensions.llm.types import StreamChunk


def _chunk(text, accumulated):
    return StreamChunk(text=text, accumulated=accumulated, done=False)


def test_thinking_budget_stops_with_empty_answer():
    policy = DefaultRedundancyPolicy(thinking_budget_chars=10)
    verdict = policy.on_chunk(_chunk("a", "<think>" + "a" * 11))
    assert verdict.should_stop
    assert verdict.reason == "thinking_budget_exceeded"
    assert verdict.truncate_to == ""


def test_short_output_never_stops():
    policy = DefaultRedundancyPolicy()
    assert not policy.on_chunk(_chunk("hi", "hi")).should_stop


def test_token_stall_keeps_one_copy():
    policy = DefaultRedundancyPolicy(min_length=10, stall_limit=3)
    acc = "Intro text here. "
    assert not policy.on_chunk(_chunk(acc, acc)).should_stop
    verdict = None
    for _ in range(3):
        acc += "abcd "
        verdict = policy.on_chunk(_chunk("abcd ", acc))
    assert verdict.should_stop
    assert verdict.reason == "token_stall"
    assert verdict.truncate_to == "Intro text here. abcd"


def test_repeated_paragraph_is_dropped():
    policy = DefaultRedundancyPolicy(min_length=10, min_paragraph_length=10)
    acc = "First paragraph here.\n\nSecond one is different.\n\nFirst paragraph here."
    verdict = policy.on_chunk(_chunk("x", acc))
    assert verdict.should_stop
    assert verdict.reason == "repeated_paragraph"
    assert verdict.truncate_to == "First paragraph here.\n\nSecond one is different."


def test_tier_limit_allows_shorter_paragraphs_more_repeats():
    policy = DefaultRedundancyPolicy()
    assert policy._tier_limit(30) == 3
    assert policy._tier_limit(70) == 2
    assert policy._tier_limit(120) == 1
    assert policy._tier_limit(400) == 0


def test_similar_short_paragraph_stops_after_its_allowance():
    policy = DefaultRedundancyPolicy(
        min_length=10, min_paragraph_length=10, similarity_fn=lambda a, b: True
    )
    acc = ("alpha " * 5).strip() + "\n\n" + ("gamma " * 5).strip()
    verdicts = [policy.on_chunk(_chunk(f"d{i}", acc)).should_stop for i in range(4)]
    assert verdicts == [False, False, False, True]


def test_similar_long_paragraph_stops_at_once():
    policy = DefaultRedundancyPolicy(
        min_length=10, min_paragraph_length=10, similarity_fn=lambda a, b: True
    )
    acc = ("alpha " * 5).strip() + "\n\n" + ("beta " * 70).strip()
    verdict = policy.on_chunk(_chunk("d", acc))
    assert verdict.should_stop
    assert verdict.reason == "similar_paragraph"


def test_truncate_duplicate_paragraph():
    assert truncate_duplicate_paragraph("a\n\nb\n\na") == "a\n\nb"
    assert truncate_duplicate_paragraph("a\n\nb") == "a\n\nb"
    assert truncate_duplicate_paragraph("a\n\n") == "a"
