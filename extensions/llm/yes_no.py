"""Reading a yes/no answer from model output."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from extensions.llm.json_extract import extract_json_object, find_key
from extensions.llm.postprocess import clean_response, thinking_tag_pairs
from extensions.llm.refusal import REPLY_REFUSAL, REPLY_UNCLEAR, reply_kind
from extensions.llm.types import TokenLogprob

# What a reply was read as (YesNo.kind).
KIND_YES = "yes"
KIND_NO = "no"
KIND_UNCLEAR = REPLY_UNCLEAR
KIND_REFUSAL = REPLY_REFUSAL
# The model said it can't decide, where the question allows that answer.
KIND_UNSURE = "unsure"

# The word a question that allows it is answered with when the model can't
# decide.
UNSURE_WORD = "unsure"
# A token holding at least this much of UNSURE_WORD counts as its start when
# probabilities are compared: tokenizers can split the word ("uns" + "ure").
_UNSURE_PREFIX_MIN = 3

# Matched against the casefolded word with its accents kept ("sí" and "si"
# both appear because models write either).
YES_WORDS = frozenset({
    "yes", "yeah", "yep", "true", "affirmative",
    "ja", "jawohl", "oui", "si", "sí", "sim", "da", "tak",
})
NO_WORDS = frozenset({
    "no", "nope", "false", "negative",
    "nein", "non", "não", "nao", "nie", "net",
})

# Keys a model may use for the answer when asked for JSON.
ANSWER_KEYS = ("answer", "result", "value", "response")

# A whole reply is searched for a yes/no word only when it is this short;
# in longer prose a stray "no" says nothing about the answer.
MAX_WORDS_FOR_SCAN = 12

_WORD = re.compile(r"[^\W\d_]+")


def normalize_expected(value) -> str:
    """A rule's expected answer as "yes" or "no"; anything else is "yes"."""
    text = str(value or "yes").strip().lower()
    return text if text in ("yes", "no") else "yes"


def normalize_min_confidence(value) -> Optional[float]:
    """A rule's minimum confidence clamped to 0..1; None when unset or invalid."""
    if value is None or value == "":
        return None
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class YesNo:
    """*answer* is None when the reply could not be read as yes or no;
    *refused* tells a refusal apart from an unclear reply then, and *unsure*
    a reply of "unsure" to a question that allows it. *confidence* is the
    probability of *answer*, when the backend supplied token probabilities."""

    answer: Optional[bool]
    confidence: Optional[float] = None
    raw: str = ""
    refused: bool = False
    unsure: bool = False

    @property
    def kind(self) -> str:
        """KIND_YES, KIND_NO, KIND_UNSURE, KIND_UNCLEAR or KIND_REFUSAL."""
        if self.answer is True:
            return KIND_YES
        if self.answer is False:
            return KIND_NO
        if self.unsure:
            return KIND_UNSURE
        return KIND_REFUSAL if self.refused else KIND_UNCLEAR

    @property
    def final(self) -> bool:
        """Yes, no or unsure: an answer that asking again would not improve."""
        return self.answer is not None or self.unsure

    def meets(self, expected: bool, min_confidence: Optional[float] = None) -> bool:
        """True if the answer is *expected*, with at least *min_confidence*
        when both a minimum and a confidence are present."""
        if self.answer is None or self.answer != expected:
            return False
        if min_confidence is None or self.confidence is None:
            return True
        return self.confidence >= min_confidence


def yes_no_from_probability(probability: float) -> YesNo:
    """The answer of a backend that reports the probability of yes: yes from
    0.5 up, with the probability of the answer given as its confidence."""
    p = min(1.0, max(0.0, float(probability)))
    answer = p >= 0.5
    return YesNo(answer, p if answer else 1.0 - p, f"yes={p:.4f}")


def is_unsure_word(word: str) -> bool:
    return word.strip().casefold() == UNSURE_WORD


def _starts_unsure(word: str) -> bool:
    w = word.strip().casefold()
    return len(w) >= _UNSURE_PREFIX_MIN and UNSURE_WORD.startswith(w)


def word_answer(word: str) -> Optional[bool]:
    w = word.strip().casefold()
    if w in YES_WORDS:
        return True
    if w in NO_WORDS:
        return False
    return None


def _value_answer(value) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        words = _WORD.findall(value)
        return word_answer(words[0]) if words else None
    return None


def _json_value(text: str):
    """The answer value of a JSON object in *text*, or None."""
    obj = extract_json_object(text)
    if not obj:
        return None
    for key in ANSWER_KEYS:
        found = find_key(obj, key)
        if found is not None:
            return obj[found]
    if len(obj) == 1:
        return next(iter(obj.values()))
    return None


def _json_answer(text: str) -> Optional[bool]:
    return _value_answer(_json_value(text))


def _first_word_is_unsure(value) -> bool:
    if not isinstance(value, str):
        return False
    words = _WORD.findall(value)
    return bool(words) and is_unsure_word(words[0])


def _text_answer(text: str) -> Optional[bool]:
    words = _WORD.findall(text)
    if not words:
        return None
    first = word_answer(words[0])
    if first is not None:
        return first
    if len(words) > MAX_WORDS_FOR_SCAN:
        return None
    found = {a for a in (word_answer(w) for w in words) if a is not None}
    return found.pop() if len(found) == 1 else None


def logprob_confidence(logprobs: Sequence[TokenLogprob], answer: bool,
                       include_unsure: bool = False) -> Optional[float]:
    """Probability of *answer* at the first output token that reads as yes
    or no, normalized over the yes and no alternatives at that position
    and, with *include_unsure*, the alternatives that start "unsure".
    Tokens up to the end of inline reasoning are skipped."""
    for token in logprobs[answer_start_index(logprobs):]:
        if word_answer(_first_word(token.token)) is None:
            continue
        alternatives: Iterable = token.top or [(token.token, token.logprob)]
        p_yes = p_no = p_unsure = 0.0
        for alt_token, alt_logprob in alternatives:
            word = _first_word(alt_token)
            alt = word_answer(word)
            if alt is True:
                p_yes += math.exp(alt_logprob)
            elif alt is False:
                p_no += math.exp(alt_logprob)
            elif include_unsure and _starts_unsure(word):
                p_unsure += math.exp(alt_logprob)
        total = p_yes + p_no + p_unsure
        if total <= 0:
            return None
        return (p_yes if answer else p_no) / total
    return None


def answer_start_index(logprobs: Sequence[TokenLogprob]) -> int:
    """Index of the first token after the last thinking close tag, which may
    be split over several tokens; 0 when there is none."""
    joined = "".join(t.token for t in logprobs)
    end = -1
    for _open_tag, close_tag in thinking_tag_pairs():
        idx = joined.rfind(close_tag)
        if idx >= 0:
            end = max(end, idx + len(close_tag))
    if end < 0:
        return 0
    offset = 0
    for i, token in enumerate(logprobs):
        if offset >= end:
            return i
        offset += len(token.token)
    return len(logprobs)


def _first_word(token: str) -> str:
    words = _WORD.findall(token or "")
    return words[0] if words else ""


def parse_yes_no(text: str, logprobs: Optional[Sequence[TokenLogprob]] = None,
                 allow_unsure: bool = False) -> YesNo:
    """Read a yes/no answer from *text*.

    Tries a JSON object first. Then a refusal or a statement that the
    content cannot be made out gives no answer, so "No, I can't help with
    that" is not read as no. Then the first word, then (for short replies)
    any yes/no word as long as only one of the two occurs. Reasoning in
    thinking tags is ignored.

    With *allow_unsure*, a JSON answer or a first word "unsure" reads as
    KIND_UNSURE, and the confidence of a yes or no counts the probability of
    "unsure" against it. Without it, "unsure" is an unclear reply.
    """
    raw = text or ""
    visible = clean_response(raw)
    if allow_unsure and (_first_word_is_unsure(_json_value(visible))
                         or _first_word_is_unsure(visible)):
        return YesNo(answer=None, raw=raw, unsure=True)
    answer = _json_answer(visible)
    if answer is None:
        kind = reply_kind(visible)
        if kind is not None:
            return YesNo(answer=None, raw=raw, refused=kind == REPLY_REFUSAL)
        answer = _text_answer(visible)
    confidence = None
    if answer is not None and logprobs:
        confidence = logprob_confidence(logprobs, answer, include_unsure=allow_unsure)
    return YesNo(answer=answer, confidence=confidence, raw=raw)
