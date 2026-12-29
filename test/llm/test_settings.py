"""Tests for refacdir/llm/settings.py, refacdir/llm/api_key.py and the config
keys behind them."""

import json
import os

import pytest

import refacdir.config as config_module
import refacdir.llm.api_key as api_key_module
from extensions.llm import LLMUnavailable
from refacdir.config import Config
from refacdir.llm.api_key import forget_cached_api_key, get_api_key, set_api_key
from refacdir.llm.settings import (
    DEFAULT_OLLAMA_MODEL,
    get_llm_client,
    llm_settings_from_config,
    server_id,
)


def _config_file():
    return os.path.join(Config.configs_dir(), "config.json")


# -- Settings from config ----------------------------------------------------

def test_config_without_llm_keys_uses_local_ollama(tmp_path):
    path = tmp_path / "bare.json"
    path.write_text("{}", encoding="utf-8")
    settings = llm_settings_from_config(Config(str(path)))
    assert settings.backend == "ollama"
    assert settings.resolved_base_url == "http://127.0.0.1:11434"
    assert settings.model == DEFAULT_OLLAMA_MODEL
    assert settings.timeout_seconds == 180


def test_default_model_name_is_for_ollama_only():
    assert llm_settings_from_config(backend="openai_compatible").model == ""


@pytest.mark.parametrize("backend", ["nonsense", "systemone"])
def test_unusable_backend_is_unavailable(backend):
    with pytest.raises(LLMUnavailable):
        llm_settings_from_config(backend=backend)


def test_client_is_shared_until_the_settings_change():
    first = get_llm_client()
    assert get_llm_client() is first
    config_module.config.llm_model_name = "other"
    second = get_llm_client()
    assert second is not first
    assert second.settings.model == "other"


# -- API key -----------------------------------------------------------------

def test_api_key_goes_only_to_the_server_it_was_stored_for():
    settings = llm_settings_from_config(backend="openai_compatible", base_url="https://a.example/v1")
    assert set_api_key(server_id(settings), "secret")
    forget_cached_api_key()
    assert llm_settings_from_config(
        backend="openai_compatible", base_url="https://a.example/v1").api_key == "secret"
    assert llm_settings_from_config(
        backend="openai_compatible", base_url="https://b.example/v1").api_key == ""
    assert llm_settings_from_config(backend="ollama", base_url="https://a.example/v1").api_key == ""


def test_empty_api_key_deletes_the_stored_one():
    assert set_api_key("server", "secret")
    assert set_api_key("server", "")
    forget_cached_api_key()
    assert get_api_key("server") == ""


def test_unreadable_stored_key_counts_as_none(monkeypatch):
    monkeypatch.setattr("refacdir.utils.encryptor.retrieve_encrypted_password", lambda *_args: "not json")
    assert api_key_module.get_api_key("server") == ""


# -- Config.save_values ------------------------------------------------------

def test_save_values_keeps_other_keys_and_later_edits():
    config = config_module.config
    with open(_config_file(), encoding="utf-8") as f:
        data = json.load(f)
    data["added_by_hand"] = 1
    with open(_config_file(), "w", encoding="utf-8") as f:
        json.dump(data, f)

    config.save_values({"llm_model_name": "m"})

    with open(_config_file(), encoding="utf-8") as f:
        saved = json.load(f)
    assert saved == {**data, "llm_model_name": "m"}
    assert config.llm_model_name == "m"
    assert Config().llm_model_name == "m"


def test_save_values_creates_config_json_from_the_example(tmp_path, monkeypatch):
    configs_dir = tmp_path / "fresh"
    monkeypatch.setenv("REFACDIR_CONFIGS_DIR", str(configs_dir))
    with open(Config.EXAMPLE_CONFIG_JSON, encoding="utf-8") as f:
        example = f.read()
    config = Config()
    assert config.config_path == Config.EXAMPLE_CONFIG_JSON

    config.save_values({"llm_model_name": "m"})

    assert config.config_path == str(configs_dir / "config.json")
    assert json.loads((configs_dir / "config.json").read_text(encoding="utf-8"))["llm_model_name"] == "m"
    with open(Config.EXAMPLE_CONFIG_JSON, encoding="utf-8") as f:
        assert f.read() == example


def test_save_values_does_not_overwrite_an_unreadable_file():
    with open(_config_file(), "w", encoding="utf-8") as f:
        f.write("{ broken")
    config = config_module.config
    with pytest.raises(ValueError):
        config.save_values({"llm_model_name": "m"})
    with open(_config_file(), encoding="utf-8") as f:
        assert f.read() == "{ broken"
    assert config.llm_model_name == ""
