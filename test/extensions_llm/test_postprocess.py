"""Tests for extensions/llm/postprocess.py."""

from extensions.llm.postprocess import (
    clean_response,
    split_thinking,
    streaming_visible_response,
    strip_thinking_blocks,
    thinking_chars_in_progress,
    wrap_reasoning,
)


def test_complete_block_is_reasoning():
    assert split_thinking("<think>reason</think>Answer") == ("reason", "Answer")


def test_close_tag_without_open_tag_ends_reasoning():
    # Chat templates can put the open tag into the prompt.
    assert split_thinking("reason</think>\nAnswer") == ("reason", "Answer")


def test_unclosed_block_is_all_reasoning():
    assert split_thinking("<think>partial") == ("partial", "")


def test_block_in_the_middle_is_removed_with_its_content():
    answer = strip_thinking_blocks("Before <think>hidden</think> after")
    assert "hidden" not in answer
    assert answer.startswith("Before")
    assert answer.endswith("after")


def test_redacted_thinking_tag():
    assert split_thinking("<redacted_thinking>r</redacted_thinking>A") == ("r", "A")


def test_text_without_tags_is_unchanged():
    assert split_thinking("  plain answer \n") == ("", "plain answer")


def test_wrap_reasoning_round_trips():
    assert wrap_reasoning("") == ""
    assert split_thinking(wrap_reasoning("why") + "what") == ("why", "what")


def test_clean_response_removes_final_answer_label():
    assert clean_response("<think>a</think>Final Answer: Yes") == "Yes"
    assert clean_response(None) == ""


def test_thinking_chars_in_progress():
    assert thinking_chars_in_progress("<think>abc") == 3
    assert thinking_chars_in_progress("<think>a</think>b") == 0
    assert thinking_chars_in_progress("plain") == 0


def test_streaming_visible_response_hides_open_reasoning():
    assert streaming_visible_response("<think>abc") == ""
    assert streaming_visible_response("<think>a</think> Hello") == "Hello"
