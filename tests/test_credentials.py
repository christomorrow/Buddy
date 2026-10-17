"""Credential tests use an in-memory Win32 boundary, never the real key vault."""

import pytest

from buddy import credentials


class NativeError(Exception):
    def __init__(self, code, message="Synthetic Win32 failure"):
        self.winerror = code
        super().__init__(code, "CredOperation", message)


class MemoryCredBackend:
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self):
        self.entries = {}
        self.writes = []
        self.deletes = []

    def CredRead(self, target, credential_type, flags):
        assert credential_type == 1 and flags == 0
        if target not in self.entries:
            raise NativeError(1168)
        return self.entries[target].copy()

    def CredWrite(self, credential, flags):
        assert flags == 0
        self.writes.append(credential.copy())
        stored = credential.copy()
        stored["CredentialBlob"] = credential["CredentialBlob"].encode("utf-16-le")
        self.entries[credential["TargetName"]] = stored

    def CredDelete(self, target, credential_type, flags):
        assert credential_type == 1 and flags == 0
        self.deletes.append(target)
        if target not in self.entries:
            raise NativeError(1168)
        del self.entries[target]


@pytest.fixture
def native(monkeypatch):
    backend = MemoryCredBackend()
    monkeypatch.setattr(credentials, "_backend", lambda: backend)
    return backend


def test_generic_current_user_credential_has_stable_target_and_persistence(native):
    credentials.save_api_key("  synthetic-key-秘密-🎙  ")
    written = native.writes[0]
    assert written["TargetName"] == "BuddyMVP/OpenAI"
    assert written["Type"] == native.CRED_TYPE_GENERIC
    assert written["Persist"] == native.CRED_PERSIST_LOCAL_MACHINE
    assert written["CredentialBlob"] == "synthetic-key-秘密-🎙"
    assert credentials.load_api_key() == "synthetic-key-秘密-🎙"
    # A new store object shares only the version-independent OS target.
    assert credentials.WindowsCredentialStore().read() == "synthetic-key-秘密-🎙"


def test_new_and_deleted_credentials_are_absent(native):
    assert credentials.load_api_key() is None
    assert credentials.delete_api_key() is False
    credentials.save_api_key("synthetic-key")
    assert credentials.delete_api_key() is True
    assert credentials.load_api_key() is None


def test_explicit_clear_deletes_instead_of_writing_an_empty_secret(native):
    credentials.save_api_key("synthetic-key")
    credentials.save_api_key(" \t ")
    assert len(native.writes) == 1
    assert native.deletes == [credentials.OPENAI_TARGET]
    assert credentials.load_api_key() is None


@pytest.mark.parametrize("operation", ["read", "save", "delete"])
def test_vault_failures_are_visible_and_never_include_backend_secret_text(native, monkeypatch, operation):
    function = {"read": "CredRead", "save": "CredWrite", "delete": "CredDelete"}[operation]
    def failure(*args):
        raise NativeError(1312, "synthetic-private-value must not enter logs")
    monkeypatch.setattr(native, function, failure)
    store = credentials.WindowsCredentialStore()
    with pytest.raises(credentials.CredentialError) as error:
        getattr(store, operation)("synthetic-key") if operation == "save" else getattr(store, operation)()
    assert "Windows error 1312" in str(error.value)
    assert "synthetic-private-value" not in str(error.value)


def test_failed_save_preserves_existing_credential(native, monkeypatch):
    credentials.save_api_key("original-synthetic-value")
    def denied(*args):
        raise NativeError(5)
    monkeypatch.setattr(native, "CredWrite", denied)
    with pytest.raises(credentials.CredentialError, match="Could not save"):
        credentials.save_api_key("replacement-synthetic-value")
    assert credentials.load_api_key() == "original-synthetic-value"


@pytest.mark.parametrize("blob", [b"\xff", b"", b"\0\0", None, 42])
def test_corrupted_saved_data_does_not_look_like_a_missing_key(native, blob):
    native.entries[credentials.OPENAI_TARGET] = {"CredentialBlob": blob}
    with pytest.raises(credentials.CredentialError, match="could not be decoded"):
        credentials.load_api_key()


def test_blob_limit_uses_utf16_bytes_not_python_character_count(native):
    store = credentials.WindowsCredentialStore("BuddyCredentialTest/limits")
    store.save("🎙" * 640)  # Exactly the 2,560 byte Win32 generic blob limit.
    assert store.read() == "🎙" * 640
    with pytest.raises(credentials.CredentialError, match="too long"):
        store.save("🎙" * 641)
    assert len(native.writes) == 1


@pytest.mark.parametrize("key", [None, 42, "embedded\0nul", "\ud800"])
def test_invalid_keys_never_reach_native_write(native, key):
    with pytest.raises(credentials.CredentialError):
        credentials.save_api_key(key)
    assert not native.writes


@pytest.mark.parametrize("target", [None, "", "bad\0target", "wildcard*", "a" * 32768], ids=["none", "empty", "nul", "wildcard", "too-long"])
def test_invalid_target_rejected_before_vault_access(native, target):
    with pytest.raises(credentials.CredentialError, match="target is invalid"):
        credentials.WindowsCredentialStore(target)
    assert not native.writes and not native.deletes


def test_custom_test_target_does_not_access_application_target(native):
    store = credentials.WindowsCredentialStore("BuddyCredentialTest/isolated")
    store.save("synthetic-only")
    assert credentials.OPENAI_TARGET not in native.entries
    assert store.read() == "synthetic-only"
    assert store.delete()


def test_unsupported_platform_has_clear_error_without_file_fallback(monkeypatch):
    monkeypatch.setattr(credentials.sys, "platform", "linux")
    with pytest.raises(credentials.CredentialError, match="requires Windows Credential Manager"):
        credentials.WindowsCredentialStore().read()
