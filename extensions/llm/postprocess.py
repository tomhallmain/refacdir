"""Separating reasoning from the answer in model output.

Reasoning is handled inline, wrapped in thinking tags: Ollama emits it that
way, and backends that report reasoning in a separate field re-wrap it with
wrap_reasoning(), so one set of functions serves both.
"""

from __future__ import annotations

import re
from typing import List, Tuple

# Known thinking wrapper tag names, most common first.
THINKING_TAG_NAMES: Tuple[str, ...] = ("think", "redacted_thinking")


def thinking_tag_pairs() -> List[Tuple[str, str]]:
    """``(open, close)`` tag pairs for all supported thinking wrappers."""
    return [("<" + name + ">", "</" + name + ">") for name in THINKING_TAG_NAMES]


THINKING_OPEN_TAG, THINKING_CLOSE_TAG = thinking_tag_pairs()[0]

_FINAL_ANSWER_PREFIX = "Final Answer:"


def wrap_reasoning(reasoning: str) -> str:
    return f"{THINKING_OPEN_TAG}{reasoning}{THINKING_CLOSE_TAG}" if reasoning else ""


def split_thinking(text: str) -> Tuple[str, str]:
    """Split *text* into (reasoning, answer).

    Handles three shapes:
    - complete blocks anywhere: their content is reasoning;
    - a close tag with no open tag before it (chat templates that insert the
      open tag into the prompt): everything before it is reasoning;
    - an open tag never closed (generation stopped while thinking):
      everything after it is reasoning.
    """
    reasoning: List[str] = []
    for open_tag, close_tag in thinking_tag_pairs():
        block = re.compile(re.escape(open_tag) + r"(.*?)" + re.escape(close_tag), re.DOTALL)
        reasoning.extend(m.group(1).strip() for m in block.finditer(text))
        text = block.sub("", text)
        if close_tag in text:
            idx = text.rfind(close_tag)
            reasoning.append(text[:idx].replace(open_tag, "").strip())
            text = text[idx + len(close_tag):]
        if open_tag in text:
            idx = text.find(open_tag)
            reasoning.append(text[idx + len(open_tag):].strip())
            text = text[:idx]
    return "\n\n".join(r for r in reasoning if r), text.strip()


def strip_thinking_blocks(text: str) -> str:
    """The answer part of *text*, without any reasoning."""
    return split_thinking(text)[1]


def thinking_chars_in_progress(accumulated: str) -> int:
    """Characters inside a thinking block that is still open at the end of
    *accumulated*; 0 when none is open."""
    for open_tag, close_tag in thinking_tag_pairs():
        last_open = accumulated.rfind(open_tag)
        if last_open < 0:
            continue
        if accumulated.rfind(close_tag) < last_open:
            return len(accumulated) - (last_open + len(open_tag))
    return 0


def streaming_visible_response(accumulated: str) -> str:
    """Answer text to show while streaming: empty while a thinking block is
    open, so partial reasoning is never shown as the answer."""
    if thinking_chars_in_progress(accumulated):
        return ""
    return strip_thinking_blocks(accumulated)


def clean_response(text: str) -> str:
    """Strip reasoning and a leading "Final Answer:" label that some
    reasoning models put before the answer."""
    text = strip_thinking_blocks(text or "")
    if text.startswith(_FINAL_ANSWER_PREFIX):
        text = text[len(_FINAL_ANSWER_PREFIX):].strip()
    return text
