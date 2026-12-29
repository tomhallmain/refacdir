"""Stopping a streamed generation early when the model repeats itself.

Only generic text-repetition heuristics live here; a host application with
its own rules supplies a RedundancyPolicy of its own.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Protocol, Tuple, runtime_checkable

from extensions.llm.postprocess import (
    streaming_visible_response,
    thinking_chars_in_progress,
)
from extensions.llm.types import StreamChunk

SimilarityFn = Callable[[str, str], bool]

DEFAULT_SIMILARITY_RATIO = 0.8


@dataclass
class RedundancyVerdict:
    should_stop: bool
    reason: str = ""
    # When set, replaces the accumulated text at the stop.
    truncate_to: Optional[str] = None


@runtime_checkable
class RedundancyPolicy(Protocol):
    def on_chunk(self, chunk: StreamChunk) -> RedundancyVerdict:
        """Return should_stop=True to end the generation."""
        ...


def truncate_duplicate_paragraph(text: str) -> str:
    """Drop the final paragraph when it is empty or repeats an earlier one."""
    parts = text.split("\n\n")
    if len(parts) < 2:
        return text.rstrip()
    last = parts[-1].strip()
    if not last or any(earlier.strip() == last for earlier in parts[:-1]):
        return "\n\n".join(parts[:-1]).rstrip()
    return text.rstrip()


def default_similarity(a: str, b: str) -> bool:
    matcher = difflib.SequenceMatcher(None, a.strip(), b.strip())
    return (
        matcher.real_quick_ratio() >= DEFAULT_SIMILARITY_RATIO
        and matcher.quick_ratio() >= DEFAULT_SIMILARITY_RATIO
        and matcher.ratio() >= DEFAULT_SIMILARITY_RATIO
    )


class DefaultRedundancyPolicy:
    """Generic repetition detector for streamed output. Checks, in order:

    1. Thinking budget: an open thinking block longer than
       *thinking_budget_chars* stops with an empty answer.
    2. Stall: the same non-empty delta *stall_limit* times in a row.
    3. Exact repeat: the last paragraph equals an earlier one.
    4. Similar repeat: the last paragraph resembles an earlier one more often
       than REDUNDANCY_TIERS allows for its length (shorter paragraphs may
       recur more often).

    One instance per generation: it keeps counters across chunks.
    """

    MIN_SIMILARITY_LENGTH = 20
    # (paragraph length below which the limit applies, similar repeats allowed)
    REDUNDANCY_TIERS: List[Tuple[int, int]] = [(300, 1), (100, 2), (50, 3)]

    def __init__(
        self,
        min_length: int = 200,
        min_paragraph_length: int = 40,
        stall_limit: int = 3,
        similarity_fn: Optional[SimilarityFn] = None,
        thinking_budget_chars: Optional[int] = 8_000,
    ) -> None:
        self.min_length = min_length
        self.min_paragraph_length = min_paragraph_length
        self.stall_limit = stall_limit
        self._similarity = similarity_fn or default_similarity
        self.thinking_budget_chars = thinking_budget_chars
        self._stall_text: Optional[str] = None
        self._stall_count = 0
        self._similar_counts: Dict[str, int] = {}

    def _tier_limit(self, length: int) -> int:
        # Smallest threshold first, so a short paragraph gets its own tier's
        # allowance and not the first tier it falls below.
        for threshold, limit in sorted(self.REDUNDANCY_TIERS):
            if length < threshold:
                return limit
        return 0

    def on_chunk(self, chunk: StreamChunk) -> RedundancyVerdict:
        # Before the visible-text check, which is empty while thinking.
        if self.thinking_budget_chars is not None:
            if thinking_chars_in_progress(chunk.accumulated) > self.thinking_budget_chars:
                return RedundancyVerdict(True, reason="thinking_budget_exceeded", truncate_to="")

        visible = streaming_visible_response(chunk.accumulated)
        if len(visible) < self.min_length:
            return RedundancyVerdict(False)

        delta = chunk.text
        if delta:
            if delta == self._stall_text:
                self._stall_count += 1
            else:
                self._stall_text = delta
                self._stall_count = 1
            if self._stall_count >= self.stall_limit and len(delta.strip()) >= 4:
                # Keep one copy of the repeated delta. *visible* is stripped,
                # so the last copy is matched without trailing whitespace.
                trimmed = visible
                if self._stall_count >= 2:
                    excess = delta * (self._stall_count - 2) + delta.rstrip()
                    if excess and trimmed.endswith(excess):
                        trimmed = trimmed[: -len(excess)].rstrip()
                return RedundancyVerdict(True, reason="token_stall", truncate_to=trimmed)

        paragraphs = [p.strip() for p in visible.split("\n\n") if p.strip()]
        if len(paragraphs) < 2:
            return RedundancyVerdict(False)
        last = paragraphs[-1]
        if len(last) < self.min_paragraph_length:
            return RedundancyVerdict(False)

        if any(earlier == last for earlier in paragraphs[:-1]):
            return RedundancyVerdict(
                True, reason="repeated_paragraph", truncate_to=truncate_duplicate_paragraph(visible)
            )

        if len(last) >= self.MIN_SIMILARITY_LENGTH:
            for earlier in paragraphs[:-1]:
                if len(earlier) < self.MIN_SIMILARITY_LENGTH or not self._similarity(last, earlier):
                    continue
                key = earlier[:80]
                count = self._similar_counts.get(key, 0)
                if count < self._tier_limit(len(last)):
                    self._similar_counts[key] = count + 1
                    return RedundancyVerdict(False)
                return RedundancyVerdict(
                    True, reason="similar_paragraph", truncate_to=truncate_duplicate_paragraph(visible)
                )

        return RedundancyVerdict(False)
