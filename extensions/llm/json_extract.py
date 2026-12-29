"""Tolerant extraction of a JSON object from model output.

Used whether or not the backend was asked for JSON mode: models wrap JSON in
code fences, prose or reasoning, and do not always spell keys as asked.
"""

from __future__ import annotations

import difflib
import json
import re
from typing import Any, Optional

from extensions.llm.errors import LLMResponseException
from extensions.llm.postprocess import clean_response
from refacdir.utils.translations import _

KEY_MATCH_CUTOFF = 0.8

_decoder = json.JSONDecoder()


def extract_json_object(text: str) -> Optional[dict]:
    """The first JSON object in *text* after reasoning is removed, or None."""
    text = clean_response(text or "")
    start = text.find("{")
    while start >= 0:
        try:
            obj, _end = _decoder.raw_decode(text, start)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            return obj
        start = text.find("{", start + 1)
    return None


def _normalize_key(key: str) -> str:
    return re.sub(r"[\W_]+", "", str(key)).casefold()


def find_key(obj: dict, key: str) -> Optional[str]:
    """The key of *obj* that best matches *key*: exact, then ignoring case
    and punctuation, then the closest spelling. None if nothing is close."""
    if key in obj:
        return key
    wanted = _normalize_key(key)
    normalized = {_normalize_key(k): k for k in obj}
    if wanted in normalized:
        return normalized[wanted]
    close = difflib.get_close_matches(wanted, list(normalized), n=1, cutoff=KEY_MATCH_CUTOFF)
    return normalized[close[0]] if close else None


def get_json_value(text: str, key: str) -> Any:
    """The value of *key* in the first JSON object of *text*.

    Raises LLMResponseException if there is no object or no matching key."""
    if not key or not key.strip():
        raise ValueError("key must not be empty")
    obj = extract_json_object(text)
    if obj is None:
        raise LLMResponseException(_("The LLM response contains no JSON object"))
    found = find_key(obj, key)
    if found is None:
        raise LLMResponseException(
            _("The LLM response has no JSON key \"{0}\"").format(key)
        )
    return obj[found]
