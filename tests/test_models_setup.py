"""Model setup boundaries: catalogs, verified pull completion, and API checks."""

import json
import threading
from unittest.mock import MagicMock, Mock

import pytest
import requests

from buddy.models import ModelError, OllamaClient, model_catalog
from buddy.models import test_openai_key as check_openai_key


def response(payload=None, *, records=None, status=200):
    result = MagicMock()
    result.ok = 200 <= status < 300
    result.status_code = status
    result.json.return_value = payload
    result.raise_for_status.side_effect = None if result.ok else requests.HTTPError(f"HTTP {status}")
    result.iter_lines.return_value = [json.dumps(record).encode() if isinstance(record, dict) else record for record in (records or [])]
    result.__enter__.return_value = result
    result.__exit__.return_value = False
    return result


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(OllamaClient, "ensure_running", lambda self: None)
    return OllamaClient()


def test_catalog_keeps_installed_custom_tags_defaults_and_custom_selection():
    catalog = model_catalog([
        {"name": "acme/custom:latest", "size_bytes": 123},
        {"name": "qwen3.5:9b", "size_bytes": 456},
        {"name": "helper:latest", "size_bytes": 789},
        {"name": "remote:cloud", "size_bytes": 0},
        {"name": "remote-cloud:latest", "size_bytes": 0},
    ], selected="brand-new:8b", downloading="brand-new:8b")
    rows = {row["name"]: row for row in catalog}
    assert rows["acme/custom:latest"]["installed"] is True
    assert rows["acme/custom:latest"]["size_bytes"] == 123
    assert rows["helper:latest"]["installed"] is True
    assert rows["qwen3.5:4b"]["installed"] is False
    assert rows["brand-new:8b"]["downloading"] is True
    assert rows["brand-new:8b"]["installed"] is False
    assert catalog[0]["name"] == "qwen3.5:9b"
    assert not any("cloud" in name for name in rows)


def test_catalog_does_not_advertise_selected_cloud_tag():
    assert all(row["name"] != "remote:cloud" for row in model_catalog([], "remote:cloud"))


def test_list_details_lists_all_installed_tags_and_filters_cloud(monkeypatch, client):
    get = Mock(return_value=response({"models": [
        {"name": "z-custom:latest", "size": 321},
        {"name": "a-custom:latest", "size": 123},
        {"name": "remote:cloud", "size": 0},
        {"name": "remote-cloud:latest", "size": 0},
        {"name": "a-custom:latest", "size": 124},
    ]}))
    monkeypatch.setattr("buddy.models.requests.get", get)
    assert client.list_model_details() == [
        {"name": "a-custom:latest", "installed": True, "size_bytes": 124},
        {"name": "z-custom:latest", "installed": True, "size_bytes": 321},
    ]
    assert client.list_models() == ["a-custom:latest", "z-custom:latest"]
    assert get.call_args.args[0] == "http://127.0.0.1:11435/api/tags"
    assert get.call_args.kwargs["timeout"] == 10


def test_list_details_wraps_connection_failure(monkeypatch, client):
    monkeypatch.setattr("buddy.models.requests.get", Mock(side_effect=requests.Timeout("slow runtime")))
    with pytest.raises(ModelError, match="Could not list local models"):
        client.list_model_details()


def test_pull_reports_layer_bytes_but_ready_only_after_metadata_check(monkeypatch, client):
    states = []
    records = [
        {"status": "pulling manifest"},
        {"status": "pulling layer", "digest": "sha256:aaaaaaaa11111111", "total": 100, "completed": 25},
        {"status": "pulling layer", "digest": "sha256:aaaaaaaa11111111", "total": 100, "completed": 100},
        {"status": "pulling layer", "digest": "sha256:bbbbbbbb22222222", "total": 40, "completed": 10},
        {"status": "success"},
    ]
    pull = response(records=records)
    show = response({"capabilities": ["completion", "vision"]})

    def post(url, **kwargs):
        if url.endswith("/api/pull"):
            assert kwargs["json"] == {"model": "custom:latest", "stream": True}
            assert kwargs["stream"] is True
            return pull
        assert url.endswith("/api/show")
        assert all(state["state"] == "downloading" for state in states)
        return show

    monkeypatch.setattr("buddy.models.requests.post", post)
    client.pull_model("custom:latest", states.append)
    assert states[1]["completed"] == 25 and states[1]["total"] == 100 and states[1]["percent"] == 25
    assert "layer aaaaaaaa" in states[1]["status"]
    assert states[2]["percent"] == 100 and states[2]["state"] == "downloading"
    assert states[3]["completed"] == 10 and states[3]["total"] == 40 and states[3]["percent"] == 25
    assert "layer bbbbbbbb" in states[3]["status"]
    assert states[-1]["state"] == "ready" and states[-1]["percent"] == 100
    assert sum(state["state"] == "ready" for state in states) == 1


@pytest.mark.parametrize("completed, expected", [(-10, 0), (200, 100)])
def test_pull_clamps_per_layer_byte_progress(monkeypatch, client, completed, expected):
    post = Mock(side_effect=[response(records=[{"status": "pulling", "total": 100, "completed": completed}, {"status": "success"}]), response({"capabilities": ["completion"]})])
    monkeypatch.setattr("buddy.models.requests.post", post)
    states = []
    client.pull_model("qwen3.5:9b", states.append)
    assert states[0]["completed"] == expected
    assert states[0]["percent"] == expected


@pytest.mark.parametrize("records", [[], [{"status": "pulling", "total": 100, "completed": 100}], [{"status": "verifying sha256 digest"}]])
def test_truncated_pull_never_reports_ready(monkeypatch, client, records):
    post = Mock(return_value=response(records=records))
    monkeypatch.setattr("buddy.models.requests.post", post)
    states = []
    with pytest.raises(ModelError, match="before success"):
        client.pull_model("qwen3.5:9b", states.append)
    assert all(state["state"] != "ready" for state in states)
    assert post.call_count == 1


@pytest.mark.parametrize("metadata", [
    {"remote_model": "remote-qwen", "capabilities": ["completion"]},
    {"remote_host": "https://cloud.example", "capabilities": ["completion"]},
    {"capabilities": ["embedding"]},
    {"capabilities": []},
])
def test_remote_alias_or_noncompletion_model_never_reports_ready(monkeypatch, client, metadata):
    monkeypatch.setattr("buddy.models.requests.post", Mock(side_effect=[response(records=[{"status": "success"}]), response(metadata)]))
    states = []
    with pytest.raises(ModelError):
        client.pull_model("ordinary-looking-alias:latest", states.append)
    assert all(state["state"] != "ready" for state in states)


def test_missing_completion_capability_cannot_be_declared_ready(monkeypatch, client):
    monkeypatch.setattr("buddy.models.requests.post", Mock(side_effect=[response(records=[{"status": "success"}]), response({})]))
    states = []
    with pytest.raises(ModelError, match="completion"):
        client.pull_model("unknown-capabilities:latest", states.append)
    assert all(state["state"] != "ready" for state in states)


def test_stream_error_and_cancellation_never_report_ready(monkeypatch, client):
    post = Mock(return_value=response(records=[{"error": "model not found"}]))
    monkeypatch.setattr("buddy.models.requests.post", post)
    states = []
    with pytest.raises(ModelError, match="model not found"):
        client.pull_model("missing:latest", states.append)
    cancel = threading.Event()
    cancel.set()
    post.return_value = response(records=[{"status": "success"}])
    with pytest.raises(ModelError, match="stopped"):
        client.pull_model("custom:latest", states.append, cancel)
    assert not states


def test_malformed_partial_stream_aborts_without_readiness(monkeypatch, client):
    post = Mock(return_value=response(records=[{"status": "pulling", "total": 100, "completed": 30}, b'{"status":']))
    monkeypatch.setattr("buddy.models.requests.post", post)
    states = []
    with pytest.raises((ModelError, ValueError)):
        client.pull_model("custom:latest", states.append)
    assert states[0]["percent"] == 30
    assert all(state["state"] != "ready" for state in states)
    assert post.call_count == 1


def test_failed_metadata_check_cannot_report_ready(monkeypatch, client):
    monkeypatch.setattr("buddy.models.requests.post", Mock(side_effect=[response(records=[{"status": "success"}]), response({}, status=503)]))
    states = []
    with pytest.raises(ModelError, match="Download failed"):
        client.pull_model("custom:latest", states.append)
    assert all(state["state"] != "ready" for state in states)


@pytest.mark.parametrize("name", ["remote:cloud", "remote-cloud:latest", "model;Remove-Item", "", "../model"])
def test_invalid_or_cloud_tag_cannot_start_a_pull(monkeypatch, client, name):
    post = Mock()
    monkeypatch.setattr("buddy.models.requests.post", post)
    with pytest.raises(ModelError):
        client.pull_model(name, lambda state: None)
    post.assert_not_called()


def test_key_check_is_readonly_and_reports_listings_without_claiming_inference(monkeypatch):
    get = Mock(return_value=response({"data": [{"id": "task-model"}, {"id": "speech-model"}, {"id": 123}, "bad-row"]}))
    post = Mock(side_effect=AssertionError("Paid inference must not be used"))
    monkeypatch.setattr("buddy.models.requests.get", get)
    monkeypatch.setattr("buddy.models.requests.post", post)
    result = check_openai_key("  test-session-key  ", ["task-model", " speech-model ", "missing-model", "task-model"])
    assert result["state"] == "success"
    assert result["missing_models"] == ["missing-model"]
    assert result["available_models"] == ["speech-model", "task-model"]
    assert "Key accepted" in result["message"]
    assert "missing-model" in result["message"]
    assert "have not been tested" in result["message"]
    get.assert_called_once_with("https://api.openai.com/v1/models", headers={"Authorization": "Bearer test-session-key"}, timeout=(8, 20))
    post.assert_not_called()


def test_empty_key_never_calls_network(monkeypatch):
    get = Mock()
    monkeypatch.setattr("buddy.models.requests.get", get)
    assert check_openai_key("  ", [])["state"] == "error"
    get.assert_not_called()


def test_authentication_error_and_timeout_redact_key(monkeypatch):
    get = Mock(return_value=response({"error": {"message": "Incorrect API key test-session-key"}}, status=401))
    monkeypatch.setattr("buddy.models.requests.get", get)
    result = check_openai_key("test-session-key", ["task-model"])
    assert result["state"] == "error"
    assert "test-session-key" not in result["message"]
    assert "[API key]" in result["message"]
    get.side_effect = requests.Timeout("timeout using test-session-key")
    result = check_openai_key("test-session-key", [])
    assert result["state"] == "error" and "test-session-key" not in result["message"]


def test_successful_http_with_wrong_model_list_is_not_accepted(monkeypatch):
    monkeypatch.setattr("buddy.models.requests.get", Mock(return_value=response({"data": "wrong"})))
    assert check_openai_key("test-session-key", [])["state"] == "error"


def test_non_json_key_response_returns_error(monkeypatch):
    result = response(status=502)
    result.json.side_effect = ValueError("not JSON")
    monkeypatch.setattr("buddy.models.requests.get", Mock(return_value=result))
    checked = check_openai_key("test-session-key", [])
    assert checked["state"] == "error"
    assert "HTTP 502" in checked["message"]


@pytest.mark.parametrize("payload,status", [([], 200), (None, 200), ({"error": "wrong"}, 401)])
def test_malformed_key_response_becomes_user_visible_error(monkeypatch, payload, status):
    monkeypatch.setattr("buddy.models.requests.get", Mock(return_value=response(payload, status=status)))
    assert check_openai_key("test-session-key", [])["state"] == "error"
