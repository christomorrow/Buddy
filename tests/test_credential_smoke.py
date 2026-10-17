"""Smoke-helper regression tests never access Windows Credential Manager."""

import json
from pathlib import Path
import uuid

import pytest

from buddy import credential_smoke as smoke
from buddy.credentials import CredentialError, OPENAI_TARGET


@pytest.fixture
def store(monkeypatch):
    class FakeStore:
        entries = {OPENAI_TARGET: "untouched-user-credential"}
        accessed = []

        def __init__(self, target):
            self.target = target
            self.accessed.append(target)

        def read(self):
            return self.entries.get(self.target)

        def save(self, value):
            self.entries[self.target] = value

        def delete(self):
            return self.entries.pop(self.target, None) is not None

    monkeypatch.setattr(smoke, "WindowsCredentialStore", FakeStore)
    return FakeStore


def target():
    return smoke._TARGET_PREFIX + str(uuid.uuid4())


def test_isolated_sequence_never_reads_or_returns_user_or_synthetic_values(store, tmp_path):
    identity = target()
    states = []
    for operation in ("write", "read", "delete", "read"):
        result = smoke.run_credential_smoke_operation(operation, identity, tmp_path / (operation + ".json"))
        assert result["ok"]
        states.append(result["state"])
        serialized = json.dumps(result)
        assert smoke._SYNTHETIC_VALUE not in serialized
        assert "untouched-user-credential" not in serialized
    assert states == ["written", "matched", "deleted", "absent"]
    assert set(store.accessed) == {identity}
    assert store.entries == {OPENAI_TARGET: "untouched-user-credential"}


@pytest.mark.parametrize("identity", [OPENAI_TARGET, "BuddyCredentialSmoke/invalid",
    "BuddyCredentialSmoke/" + str(uuid.uuid1()), "BuddyCredentialSmoke/" + str(uuid.uuid4()).upper(),
    "BuddyCredentialSmoke/" + str(uuid.uuid4()) + "/extra", None])
def test_invalid_target_is_rejected_before_any_store_access(store, tmp_path, identity):
    result = smoke.run_credential_smoke_operation("delete", identity, tmp_path / "report.json")
    assert not result["ok"]
    assert store.accessed == []
    assert store.entries == {OPENAI_TARGET: "untouched-user-credential"}


@pytest.mark.parametrize("operation", ["write", "read", "delete"])
def test_unknown_test_namespace_value_is_never_overwritten_deleted_or_returned(store, tmp_path, operation):
    identity = target()
    store.entries[identity] = "unexpected-sensitive-value"
    result = smoke.run_credential_smoke_operation(operation, identity, tmp_path / "report.json")
    assert not result["ok"]
    assert store.entries[identity] == "unexpected-sensitive-value"
    assert "unexpected-sensitive-value" not in json.dumps(result)


def test_subprocess_arguments_contain_only_test_identity_and_no_credential(monkeypatch, tmp_path):
    identity = target()
    source = smoke._child_command("write", identity, tmp_path / "report.json")
    assert source[1:3] == ["-m", "buddy.app"]
    monkeypatch.setattr(smoke.sys, "frozen", True, raising=False)
    frozen = smoke._child_command("read", identity, tmp_path / "report.json")
    assert "-m" not in frozen
    for command in (source, frozen):
        assert OPENAI_TARGET not in command
        assert identity in command
        assert smoke._SYNTHETIC_VALUE not in " ".join(command)


def test_child_report_extra_fields_and_exception_text_never_reach_parent(monkeypatch, tmp_path):
    output = tmp_path / "child.json"

    def child(*args, **kwargs):
        output.write_text(json.dumps({"ok": True, "state": "matched", "value": "private-child-value"}))

    monkeypatch.setattr(smoke.subprocess, "run", child)
    result = smoke._run_child("read", target(), output)
    assert result == {"ok": True, "state": "matched"}

    def failure(*args, **kwargs):
        raise RuntimeError("private-child-value")

    monkeypatch.setattr(smoke.subprocess, "run", failure)
    result = smoke._run_child("read", target(), output)
    assert not result["ok"]
    assert "private-child-value" not in json.dumps(result)


def test_native_failure_diagnostic_has_only_safe_type_module_never_error_text(store, monkeypatch, tmp_path):
    def read_failure(self):
        raise CredentialError("Could not read the API key in Windows Credential Manager.")

    class Backend:
        CRED_TYPE_GENERIC = 1
        accessed = []

        def CredRead(self, identity, kind, flags):
            self.accessed.append(identity)
            raise ModuleNotFoundError("private-value must never appear in a diagnostic")

    native = Backend()
    monkeypatch.setattr(store, "read", read_failure)
    monkeypatch.setattr(smoke.credentials, "_backend", lambda: native)
    identity = target()
    result = smoke.run_credential_smoke_operation("read", identity, tmp_path / "report.json")
    assert not result["ok"]
    assert result["diagnostic"] == {"native_read": "failed", "exception_type": "ModuleNotFoundError",
                                     "exception_module": "builtins"}
    assert native.accessed == [identity]
    assert "private-value" not in json.dumps(result)
    assert OPENAI_TARGET not in native.accessed


def test_parent_preserves_only_whitelisted_native_diagnostic_fields(monkeypatch, tmp_path):
    output = tmp_path / "child.json"

    def child(*args, **kwargs):
        output.write_text(json.dumps({"ok": False, "state": "error", "diagnostic": {
            "native_read": "failed", "exception_type": "ModuleNotFoundError", "exception_module": "builtins",
            "message": "private-value"}}))

    monkeypatch.setattr(smoke.subprocess, "run", child)
    result = smoke._run_child("read", target(), output)
    assert result["diagnostic"] == {"native_read": "failed", "exception_type": "ModuleNotFoundError",
                                     "exception_module": "builtins"}
    assert "private-value" not in json.dumps(result)


def test_parent_runs_separate_stage_children_and_cleans_up(monkeypatch, tmp_path):
    calls = []
    states = iter(("written", "matched", "deleted", "absent", "absent"))

    def child(operation, identity, path):
        smoke._validate_target(identity)
        calls.append((operation, identity, path))
        return {"ok": True, "state": next(states)}

    monkeypatch.setattr(smoke, "_run_child", child)
    result = smoke.run_credential_smoke(tmp_path / "report.json")
    assert result["ok"]
    assert [entry[0] for entry in calls] == ["write", "read", "delete", "read", "delete"]
    assert len({entry[1] for entry in calls}) == 1
    assert len({entry[2] for entry in calls}) == 5
    assert result["user_credentials_accessed"] is False
    assert smoke._SYNTHETIC_VALUE not in json.dumps(result)
    assert json.loads((tmp_path / "report.json").read_text()) == result


@pytest.mark.parametrize("states", [("written", "matched", "deleted", "matched", "deleted"),
                                     ("written", "absent", "deleted")])
def test_parent_never_passes_wrong_stage_state_and_always_cleanup(monkeypatch, tmp_path, states):
    calls = []
    responses = iter(states)

    def child(operation, identity, path):
        calls.append(operation)
        return {"ok": True, "state": next(responses)}

    monkeypatch.setattr(smoke, "_run_child", child)
    result = smoke.run_credential_smoke(tmp_path / "report.json")
    assert not result["ok"]
    assert calls[-1] == "delete"
