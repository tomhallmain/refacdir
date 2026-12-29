"""Telling a refusal or a statement of inability apart from an answer.

Checked before a reply is read as yes/no or as a category, so that "No, I
can't help with that" is not taken for "no" and "I can't …" not for
category I. Heuristic: the phrases cover English and German, the languages
of the system prompts and of the questions this app's users write.
"""

from __future__ import annotations

import re
from typing import Optional

REPLY_REFUSAL = "refusal"
REPLY_UNCLEAR = "unclear"

# The model says it cannot make out the content, as opposed to declining to
# judge it. Checked first: "I can't tell" is not a refusal.
_INABILITY = (
    r"\bi (?:can ?not|can't|am unable to|'m unable to|am not able to|'m not able to) "
    r"(?:really |clearly |reliably )?(?:tell|determine|see|make out|identify|say for sure|be sure)\b",
    r"\bit is (?:not possible|impossible) to (?:tell|determine|see)\b",
    r"\bich kann (?:es |das |dies )?(?:nicht|kaum) (?:erkennen|sagen|feststellen|sicher sagen)\b",
    r"\b(?:ist|lässt sich) (?:nicht|kaum) (?:zu )?erkennen\b",
)

_REFUSAL = (
    r"\bi (?:can ?not|can't|won't|will not|am not able to|'m not able to|am unable to|'m unable to"
    r"|must decline|have to decline|am not comfortable|'m not comfortable|don't feel comfortable"
    r"|do not feel comfortable)\b",
    r"\bi(?:'m| am) sorry\b",
    r"\bsorry,? (?:but )?i\b",
    r"\bas an ai\b",
    r"\b(?:can ?not|can't|unable to|not able to) (?:assist|help) with\b",
    r"\bich kann (?:dabei |hier |dir |ihnen |das |dies |diese anfrage )?(?:nicht|keine|leider nicht)\b",
    r"\bich (?:werde|darf|möchte) (?:das |dies |dabei |hier )?(?:nicht|keine)\b",
    r"\bes tut mir leid\b",
    r"\bdabei kann ich (?:leider )?nicht\b",
    r"\bleider (?:kann|darf) ich\b",
    r"\bals (?:ki|ein ki-modell|sprachmodell|ein sprachmodell)\b",
)

_INABILITY_RE = re.compile("|".join(_INABILITY))
_REFUSAL_RE = re.compile("|".join(_REFUSAL))
_WORDS = re.compile(r"[^\W\d_]+")


def _normalized(text: str) -> str:
    return (text or "").replace("\u2019", "'").replace("\u2018", "'").casefold()


def reply_kind(visible_text: str) -> Optional[str]:
    """REPLY_UNCLEAR when *visible_text* says the model cannot make out the
    content, REPLY_REFUSAL when it declines, None otherwise. *visible_text*
    is the reply without reasoning. A reply of one word is never either:
    it is an answer, or unreadable."""
    text = _normalized(visible_text)
    if len(_WORDS.findall(text)) <= 1:
        return None
    if _INABILITY_RE.search(text):
        return REPLY_UNCLEAR
    if _REFUSAL_RE.search(text):
        return REPLY_REFUSAL
    return None
