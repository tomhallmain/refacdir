"""Tests for extensions/llm/json_extract.py."""

import pytest

from extensions.llm.errors import LLMResponseException
from extensions.llm.json_extract import extract_json_object, find_key, get_json_value


@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"a": 1}', {"a": 1}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('Sure! {"a": {"b": 2}} done', {"a": {"b": 2}}),
        ('<think>{"x": 1}</think>{"y": 2}', {"y": 2}),
        ('{not json} {"ok": true}', {"ok": True}),
        ("no object here", None),
        ("", None),
    ],
)
def test_extract_json_object(text, expected):
    assert extract_json_object(text) == expected


def test_find_key_ignores_case_and_punctuation():
    assert find_key({"Answer": 1}, "answer") == "Answer"
    assert find_key({"genre_name": 1}, "genre name") == "genre_name"


def test_find_key_accepts_close_spelling():
    assert find_key({"anwser": 1}, "answer") == "anwser"


def test_find_key_rejects_unrelated_key():
    assert find_key({"colour": 1}, "answer") is None


def test_get_json_value():
    assert get_json_value('Here: {"Answer": "yes"}', "answer") == "yes"


def test_get_json_value_without_object_raises():
    with pytest.raises(LLMResponseException):
        get_json_value("yes", "answer")


def test_get_json_value_without_key_raises():
    with pytest.raises(LLMResponseException):
        get_json_value('{"colour": "red"}', "answer")


def test_get_json_value_rejects_empty_key():
    with pytest.raises(ValueError):
        get_json_value('{"a": 1}', " ")
