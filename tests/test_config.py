"""Ordinary response-guidance preferences; all credential access is mocked."""

import json

import pytest

from buddy import config
from buddy.config import DEFAULT_LIVE_RESPONSE_INSTRUCTIONS, Settings, normalize_live_response_instructions


@pytest.fixture
def preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(config.credentials, "load_api_key", lambda: None)
    monkeypatch.setenv("OPENAI_API_KEY", "")

    def unexpected_write(*args):
        raise AssertionError("An ordinary guidance edit must not access the credential writer")

    monkeypatch.setattr(config.credentials, "save_api_key", unexpected_write)
    return tmp_path / "settings.json"


def test_response_guidance_default_is_applied_to_new_and_older_settings(preferences):
    assert Settings().live_response_instructions == DEFAULT_LIVE_RESPONSE_INSTRUCTIONS
    preferences.write_text(json.dumps({"_schema_version": 3, "local_model": "custom-local"}))
    loaded = Settings.load()
    assert loaded.live_response_instructions == DEFAULT_LIVE_RESPONSE_INSTRUCTIONS
    assert loaded.local_model == "custom-local"


@pytest.mark.parametrize("guidance", ["Use short answers in Spanish.", "", "  \n\t  "])
def test_normal_custom_and_blank_guidance_persist_across_reload_without_secret(preferences, guidance):
    settings = Settings(api_key="synthetic-secret-not-persisted", live_response_instructions=guidance)
    settings.save()
    payload = json.loads(preferences.read_text())
    assert payload["live_response_instructions"] == guidance.strip()
    assert "api_key" not in payload
    assert "synthetic-secret-not-persisted" not in preferences.read_text()
    assert Settings.load().live_response_instructions == guidance.strip()


@pytest.mark.parametrize("guidance", [None, 17, True, ["brief"], {"instruction": "brief"}])
def test_nonstring_loaded_guidance_uses_default_without_resetting_other_preferences(preferences, guidance):
    preferences.write_text(json.dumps({"_schema_version": 3, "live_response_instructions": guidance,
                                      "speak_replies": False}))
    loaded = Settings.load()
    assert loaded.live_response_instructions == DEFAULT_LIVE_RESPONSE_INSTRUCTIONS
    assert loaded.speak_replies is False


def test_guidance_is_bounded_and_removes_control_surrogate_characters(preferences):
    guidance = "  Reply\0 in\x1b Japanese.\n秘密\t🎙\ud800" + "x" * 5000
    settings = Settings(live_response_instructions=guidance)
    settings.save()
    restored = Settings.load().live_response_instructions
    assert len(restored) == 4000
    assert restored.startswith("Reply in Japanese.\n秘密\t🎙")
    assert "\0" not in restored and "\x1b" not in restored and "\ud800" not in restored
    assert restored == normalize_live_response_instructions(guidance)


def test_save_normalizes_a_mutated_guidance_value(preferences):
    settings = Settings()
    settings.live_response_instructions = {"not": "text"}
    settings.save()
    assert settings.live_response_instructions == DEFAULT_LIVE_RESPONSE_INSTRUCTIONS
    assert Settings.load().live_response_instructions == DEFAULT_LIVE_RESPONSE_INSTRUCTIONS
