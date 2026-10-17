import json
import threading
from copy import deepcopy
from unittest.mock import Mock

import pytest
import requests

from buddy.config import Settings
from buddy.credentials import CredentialError
from buddy.models import ModelError, OllamaClient, Planner, SYSTEM_PROMPT, parse_step, planner_instructions


def test_invalid_model_commands_cannot_reach_driver():
    for raw in ('not json', '{"action":"run_shell","args":{"cmd":"del *"}}', '[]', '{"action":"done","done":"true"}', '{"action":"click","args":[],"done":false}'):
        with pytest.raises(ModelError):
            parse_step(raw)


def test_valid_step_and_fenced_response():
    step = parse_step('```json\n{"action":"open_app","args":{"app":"notepad"}}\n```')
    assert step["action"] == "open_app" and step["done"] is False


def test_local_mode_rejects_remote_ollama():
    for url in ('https://remote.example', 'file:///localhost', 'http://user:secret@localhost:11434'):
        with pytest.raises(ModelError):
            OllamaClient(url)


def test_explicit_api_key_is_saved_to_vault_and_never_plaintext_settings(tmp_path, monkeypatch):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    stored = {}
    monkeypatch.setattr('buddy.config.credentials.save_api_key', lambda key: stored.update(key=key))
    monkeypatch.setattr('buddy.config.credentials.load_api_key', lambda: stored.get('key'))
    Settings(api_key="test-secret", local_model="qwen3.5:4b").save(persist_api_key=True)
    raw = (tmp_path / 'settings.json').read_text()
    assert 'test-secret' not in raw and 'api_key' not in json.loads(raw)
    assert 'test-secret' not in repr(Settings(api_key='test-secret'))
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    assert Settings.load().api_key == 'test-secret'
    assert Settings.load().api_key_source == 'credential'
    assert Settings.load().local_model == 'qwen3.5:4b'


def test_environment_key_is_only_a_fallback_and_not_saved_by_unrelated_edits(tmp_path, monkeypatch):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    monkeypatch.setenv('OPENAI_API_KEY', 'environment-synthetic-key')
    read_key = Mock(return_value=None)
    save_key = Mock()
    monkeypatch.setattr('buddy.config.credentials.load_api_key', read_key)
    monkeypatch.setattr('buddy.config.credentials.save_api_key', save_key)
    settings = Settings.load()
    assert settings.api_key == 'environment-synthetic-key'
    assert settings.api_key_source == 'environment'
    settings.save()
    save_key.assert_not_called()
    assert 'environment-synthetic-key' not in (tmp_path / 'settings.json').read_text()
    read_key.return_value = 'saved-synthetic-key'
    assert Settings.load().api_key == 'saved-synthetic-key'


def test_clear_deletes_saved_key_and_remains_cleared_despite_environment(tmp_path, monkeypatch):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    monkeypatch.setenv('OPENAI_API_KEY', 'environment-synthetic-key')
    delete_or_save = Mock()
    monkeypatch.setattr('buddy.config.credentials.save_api_key', delete_or_save)
    monkeypatch.setattr('buddy.config.credentials.load_api_key', lambda: None)
    settings = Settings(api_key='')
    settings.save(persist_api_key=True)
    delete_or_save.assert_called_once_with('')
    assert settings.use_environment_api_key is False
    loaded = Settings.load()
    assert loaded.api_key == '' and loaded.api_key_source == 'none'
    assert loaded.use_environment_api_key is False
    loaded.save()  # Ordinary later edits preserve the explicit clear preference.
    assert Settings.load().api_key == ''
    assert json.loads((tmp_path / 'settings.json').read_text())['_schema_version'] == 3


def test_entering_a_new_key_after_clear_enables_saved_credential_across_restarts(tmp_path, monkeypatch):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    stored = {}
    monkeypatch.setattr('buddy.config.credentials.save_api_key', lambda key: stored.update(key=key or None))
    monkeypatch.setattr('buddy.config.credentials.load_api_key', lambda: stored.get('key'))
    settings = Settings(use_environment_api_key=False, api_key='new-synthetic-key')
    settings.save(persist_api_key=True)
    loaded = Settings.load()
    assert loaded.api_key == 'new-synthetic-key' and loaded.api_key_source == 'credential'
    assert loaded.use_environment_api_key is True


def test_saved_credential_read_error_is_reportable_and_does_not_use_environment(tmp_path, monkeypatch):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    monkeypatch.setenv('OPENAI_API_KEY', 'environment-synthetic-key')
    read_key = Mock(side_effect=CredentialError('Could not read the API key in Windows Credential Manager (Windows error 1312).'))
    save_key = Mock()
    monkeypatch.setattr('buddy.config.credentials.load_api_key', read_key)
    monkeypatch.setattr('buddy.config.credentials.save_api_key', save_key)
    settings = Settings.load()
    assert settings.api_key == '' and settings.api_key_source == 'none'
    assert 'Windows error 1312' in settings.credential_error
    settings.save()
    save_key.assert_not_called()
    raw = json.loads((tmp_path / 'settings.json').read_text())
    assert 'credential_error' not in raw and 'api_key_source' not in raw


def test_failed_explicit_credential_save_does_not_claim_success_or_write_settings(tmp_path, monkeypatch):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    monkeypatch.setattr('buddy.config.credentials.save_api_key', Mock(side_effect=CredentialError('Could not save the API key.')))
    settings = Settings(api_key='synthetic-key', credential_error='Read failed')
    with pytest.raises(CredentialError, match='Could not save'):
        settings.save(persist_api_key=True)
    assert settings.credential_error == 'Read failed'
    assert settings.api_key_source == 'none'
    assert settings.use_environment_api_key is True
    assert not (tmp_path / 'settings.json').exists()


def test_settings_cannot_inject_plaintext_keys_or_transient_credential_status(tmp_path, monkeypatch):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setattr('buddy.config.credentials.load_api_key', lambda: None)
    (tmp_path / 'settings.json').write_text(json.dumps({'api_key': 'legacy-plaintext-key', 'credential_error': 'Spoofed', 'api_key_source': 'saved'}))
    settings = Settings.load()
    assert settings.api_key == '' and not settings.credential_error
    assert settings.api_key_source == 'none'
    assert 'legacy-plaintext-key' not in repr(settings)


@pytest.mark.parametrize('raw', ['[]', 'null', '42', '"wrong"'])
def test_non_object_settings_json_loads_defaults_without_crashing_gui(tmp_path, monkeypatch, raw):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setattr('buddy.config.credentials.load_api_key', lambda: None)
    (tmp_path / 'settings.json').write_text(raw)
    settings = Settings.load()
    assert settings.local_model == Settings().local_model
    assert settings.api_key == '' and settings.credential_error == ''


def test_v01_settings_migrate_to_private_bundled_engine(tmp_path, monkeypatch):
    monkeypatch.setattr('buddy.config.data_dir', lambda: tmp_path)
    monkeypatch.setattr('buddy.config.credentials.load_api_key', lambda: None)
    (tmp_path / 'settings.json').write_text(json.dumps({
        'ollama_url': 'http://localhost:11434', 'local_model': 'custom:tag',
        'whisper_model': 'large-v3', 'future_field': True}))
    settings = Settings.load()
    assert settings.ollama_url == 'http://127.0.0.1:11435'
    assert settings.local_model == 'custom:tag'
    assert settings.whisper_model == 'large-v3'
    settings.save()
    assert json.loads((tmp_path / 'settings.json').read_text())['_schema_version'] == 3


def test_local_planning_does_not_call_cloud(monkeypatch):
    chat = Mock(return_value='{"action":"done","reply":"Finished"}')
    monkeypatch.setattr('buddy.models.OllamaClient.chat', chat)
    post = Mock(side_effect=AssertionError('Cloud must not be used'))
    monkeypatch.setattr('buddy.models.requests.post', post)
    step = Planner(Settings()).next_step('Open Calculator', {"foreground": None}, [])
    assert step['done'] is True
    post.assert_not_called()


def _ollama_response(payload=None, *, status=200, raw_text=None, endpoint="chat"):
    response = requests.Response()
    response.status_code = status
    response.url = "http://127.0.0.1:11435/api/" + endpoint
    response.encoding = "utf-8"
    response._content = (raw_text if raw_text is not None else json.dumps(payload)).encode("utf-8")
    return response


def _local_posts(monkeypatch, responses):
    calls = []

    def post(url, **kwargs):
        calls.append((url, deepcopy(kwargs)))
        assert responses, "Unexpected extra local model request"
        return responses.pop(0)

    monkeypatch.setattr(OllamaClient, "ensure_running", lambda self: None)
    request = Mock(side_effect=post)
    monkeypatch.setattr("buddy.models.requests.post", request)
    return calls, request


def _vision_metadata(context_length=32768):
    return {"capabilities": ["completion", "vision", "thinking"],
            "model_info": {"general.architecture": "qwen35", "qwen35.context_length": context_length}}


def _context_error(prompt_tokens, context_tokens=8192):
    return {"error": json.dumps({"error": {
        "code": 400, "type": "exceed_context_size_error", "n_prompt_tokens": prompt_tokens,
        "n_ctx": context_tokens,
        "message": f"request ({prompt_tokens} tokens) exceeds the available context size ({context_tokens} tokens), try increasing it"}})}


@pytest.mark.parametrize("error", ["synthetic invalid request", {"message": "synthetic invalid request"}])
def test_local_http_error_preserves_status_and_reason_without_download_hint(monkeypatch, error):
    calls, request = _local_posts(monkeypatch, [
        _ollama_response(_vision_metadata(), endpoint="show"),
        _ollama_response({"error": error}, status=400)])
    with pytest.raises(ModelError) as caught:
        OllamaClient().chat("qwen3.5:9b", [{"role": "user", "content": "Open Chrome and visit Amazon"}])
    message = str(caught.value)
    assert "400" in message and "synthetic invalid request" in message and "qwen3.5:9b" in message
    assert "download" not in message.lower()
    assert request.call_count == 2
    assert [url for url, _ in calls] == [
        "http://127.0.0.1:11435/api/show", "http://127.0.0.1:11435/api/chat"]


def test_local_show_failure_preserves_reason_and_never_sends_chat(monkeypatch):
    calls, request = _local_posts(monkeypatch, [
        _ollama_response({"error": "synthetic metadata failure"}, status=500, endpoint="show")])
    with pytest.raises(ModelError) as caught:
        OllamaClient().chat("qwen3.5:9b", [{"role": "user", "content": "Check the desktop"}])
    message = str(caught.value)
    assert "500" in message and "synthetic metadata failure" in message
    assert "download" not in message.lower()
    assert request.call_count == 1 and calls[0][0].endswith("/api/show")


def test_local_non_json_http_error_remains_a_useful_model_error(monkeypatch):
    _, request = _local_posts(monkeypatch, [
        _ollama_response(_vision_metadata(), endpoint="show"),
        _ollama_response(status=503, raw_text="synthetic runtime unavailable")])
    with pytest.raises(ModelError) as caught:
        OllamaClient().chat("qwen3.5:9b", [{"role": "user", "content": "Check the desktop"}])
    assert "503" in str(caught.value)
    assert "synthetic runtime unavailable" in str(caught.value)
    assert request.call_count == 2


@pytest.mark.parametrize("reason,needs_download", [
    ("model 'missing:latest' not found", True), ("synthetic endpoint not found", False)])
def test_local_download_hint_is_specific_to_missing_model(monkeypatch, reason, needs_download):
    _local_posts(monkeypatch, [_ollama_response({"error": reason}, status=404, endpoint="show")])
    with pytest.raises(ModelError) as caught:
        OllamaClient().chat("missing:latest", [{"role": "user", "content": "Check the desktop"}])
    assert "404" in str(caught.value) and reason in str(caught.value)
    assert ("download" in str(caught.value).lower()) is needs_download


@pytest.mark.parametrize("vision", [False, True])
def test_local_image_filtering_preserves_caller_messages(monkeypatch, vision):
    messages = [{"role": "system", "content": "Choose an action"},
                {"role": "user", "content": "Desktop context", "images": ["SYNTHETIC_PIXELS"]}]
    original = deepcopy(messages)
    capabilities = ["completion", "vision"] if vision else ["completion"]
    calls, _ = _local_posts(monkeypatch, [
        _ollama_response({"capabilities": capabilities}, endpoint="show"),
        _ollama_response({"message": {"content": '{"action":"ask_user"}'}})])
    assert OllamaClient().chat("qwen3.5:9b", messages) == '{"action":"ask_user"}'
    assert messages == original
    outgoing = calls[1][1]["json"]["messages"]
    assert outgoing[0] == original[0]
    assert outgoing[1]["content"] == original[1]["content"]
    assert ("images" in outgoing[1]) is vision
    if vision:
        assert outgoing[1]["images"] == original[1]["images"]


def test_local_context_overflow_retries_once_with_bounded_context(monkeypatch):
    messages = [{"role": "user", "content": "Open Chrome and visit Amazon", "images": ["SYNTHETIC_PIXELS"]}]
    original = deepcopy(messages)
    calls, request = _local_posts(monkeypatch, [
        _ollama_response(_vision_metadata(), endpoint="show"),
        _ollama_response(_context_error(12000), status=400),
        _ollama_response({"message": {"content": '{"action":"open_app","args":{"app":"chrome"}}'}})])
    result = OllamaClient().chat("qwen3.5:9b", messages)
    assert json.loads(result)["action"] == "open_app"
    assert request.call_count == 3
    first, retry = calls[1][1]["json"], calls[2][1]["json"]
    assert first["options"]["num_ctx"] == 8192 and retry["options"]["num_ctx"] == 16384
    assert first["options"]["num_predict"] == retry["options"]["num_predict"] == 1024
    assert first["messages"] == retry["messages"] == original
    assert messages == original
    assert all(url.startswith("http://127.0.0.1:11435/") for url, _ in calls)


@pytest.mark.parametrize("prompt_tokens,advertised_limit", [(16082, 32768), (12000, 8192)])
def test_local_context_overflow_cannot_exceed_budget_or_model_limit(monkeypatch, prompt_tokens, advertised_limit):
    _, request = _local_posts(monkeypatch, [
        _ollama_response(_vision_metadata(advertised_limit), endpoint="show"),
        _ollama_response(_context_error(prompt_tokens), status=400)])
    with pytest.raises(ModelError) as caught:
        OllamaClient().chat("qwen3.5:9b", [{"role": "user", "content": "Check the desktop"}])
    assert "400" in str(caught.value) and "exceeds the available context size" in str(caught.value)
    assert str(prompt_tokens) in str(caught.value)
    assert request.call_count == 2


def test_local_context_retry_failure_stops_without_another_retry(monkeypatch):
    calls, request = _local_posts(monkeypatch, [
        _ollama_response(_vision_metadata(), endpoint="show"),
        _ollama_response(_context_error(12000), status=400),
        _ollama_response(_context_error(17000, 16384), status=400)])
    with pytest.raises(ModelError) as caught:
        OllamaClient().chat("qwen3.5:9b", [{"role": "user", "content": "Check the desktop"}])
    assert "17000" in str(caught.value) and "16384" in str(caught.value)
    assert request.call_count == 3
    assert calls[2][1]["json"]["options"]["num_ctx"] == 16384


def test_cloud_screenshots_require_setting(monkeypatch):
    response = Mock(ok=True)
    response.json.return_value = {"output": [{"type": "message", "content": [{"type": "output_text", "text": '{"action":"done"}'}]}]}
    post = Mock(return_value=response)
    monkeypatch.setattr('buddy.models.requests.post', post)
    settings = Settings(planner_provider='cloud', api_key='dummy', share_screenshots=False)
    Planner(settings).next_step('Open Calculator', {"screenshot_base64": "abc", "controls": []}, [])
    body = post.call_args.kwargs['json']
    assert 'abc' not in json.dumps(body)
    assert body['store'] is False
    settings.share_screenshots = True
    Planner(settings).next_step('Open Calculator', {"screenshot_base64": "abc"}, [])
    assert 'data:image/png;base64,abc' in json.dumps(post.call_args.kwargs['json'])


def test_cloud_model_refusal_cannot_execute(monkeypatch):
    response = Mock(ok=True)
    response.json.return_value = {"output": [{"type": "message", "content": [{"type": "refusal", "refusal": "Cannot"}]}]}
    monkeypatch.setattr('buddy.models.requests.post', Mock(return_value=response))
    with pytest.raises(ModelError):
        Planner(Settings(planner_provider='cloud', api_key='dummy')).next_step('Something', {}, [])


@pytest.mark.parametrize('provider', ['local', 'cloud'])
def test_response_guidance_reaches_each_planner_and_preserves_action_rules(monkeypatch, provider):
    guidance = 'Keep replies to one sentence.\nDo not over explain.'
    settings = Settings(planner_provider=provider, api_key='synthetic',
                        live_response_instructions=guidance)
    chat = Mock(return_value='{"action":"done","reply":"Ready."}')
    monkeypatch.setattr('buddy.models.OllamaClient.chat', chat)
    response = Mock(ok=True)
    response.json.return_value = {"output": [{"type": "message", "content": [
        {"type": "output_text", "text": '{"action":"done","reply":"Ready."}'}]}]}
    post = Mock(return_value=response)
    monkeypatch.setattr('buddy.models.requests.post', post)
    result = Planner(settings).next_step('Check the scratch window', {"controls": []}, [])
    if provider == 'local':
        instructions = chat.call_args.args[1][0]['content']
        post.assert_not_called()
    else:
        instructions = post.call_args.kwargs['json']['instructions']
        chat.assert_not_called()
    assert json.dumps(guidance) in instructions
    assert instructions.endswith(SYSTEM_PROMPT)
    assert 'only to the wording and length' in instructions
    assert result['reply'] == 'Ready.'


def test_blank_response_guidance_uses_base_planner_contract():
    assert planner_instructions(Settings(live_response_instructions=' \n ')) == SYSTEM_PROMPT
