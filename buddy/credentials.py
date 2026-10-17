"""Store Buddy secrets in the current user's Windows Credential Manager.

The target is deliberately independent of the executable location and version.
Generic credentials with LOCAL_MACHINE persistence survive later app releases
and Windows logon sessions for this user on this computer. See Microsoft's
wincred CREDENTIALW/CredWriteW documentation for the persistence contract.
"""

import sys
from typing import Any


OPENAI_TARGET = "BuddyMVP/OpenAI"
_ERROR_NOT_FOUND = 1168
_MAX_BLOB_BYTES = 2560


class CredentialError(RuntimeError):
    """Credential storage failed; never fall back to a plaintext file."""


def _backend() -> Any:
    if sys.platform != "win32":
        raise CredentialError("API key storage requires Windows Credential Manager.")
    try:
        import win32cred
    except ImportError:
        raise CredentialError("Windows Credential Manager support is unavailable. Repair the Buddy installation.") from None
    return win32cred


def _error_code(exc: Exception) -> int | None:
    code = getattr(exc, "winerror", None)
    if not isinstance(code, int) and exc.args and isinstance(exc.args[0], int):
        code = exc.args[0]
    return code if isinstance(code, int) else None


def _failure(operation: str, exc: Exception) -> CredentialError:
    # Do not interpolate an exception message: a third-party backend may include
    # a credential in it. Numeric Windows status is sufficient for diagnostics.
    code = _error_code(exc)
    suffix = f" (Windows error {code})" if code is not None else ""
    return CredentialError(f"Could not {operation} the API key in Windows Credential Manager{suffix}.")


class WindowsCredentialStore:
    """A single generic credential; custom targets are useful for isolated tests."""

    def __init__(self, target: str = OPENAI_TARGET):
        if not isinstance(target, str) or not target or "\0" in target or "*" in target or len(target) > 32767:
            raise CredentialError("The Windows credential target is invalid.")
        self.target = target

    def read(self) -> str | None:
        backend = _backend()
        try:
            credential = backend.CredRead(self.target, backend.CRED_TYPE_GENERIC, 0)
        except Exception as exc:
            if _error_code(exc) == _ERROR_NOT_FOUND:
                return None
            raise _failure("read", exc) from None
        try:
            blob = credential["CredentialBlob"]
            # pywin32 writes Python str as WCHAR data and returns raw bytes.
            # Decoding is explicit so Unicode keys round-trip without corruption.
            key = blob.decode("utf-16-le") if isinstance(blob, bytes) else blob
            if not isinstance(key, str) or not key.strip() or "\0" in key:
                raise ValueError("Invalid credential data")
            return key.strip()
        except (KeyError, TypeError, ValueError, UnicodeError):
            raise CredentialError("The saved API key in Windows Credential Manager could not be decoded. Enter the key again or clear it.") from None

    def save(self, key: str) -> None:
        if not isinstance(key, str):
            raise CredentialError("The API key must be text.")
        key = key.strip()
        if not key:
            self.delete()
            return
        try:
            too_large = len(key.encode("utf-16-le")) > _MAX_BLOB_BYTES
        except UnicodeError:
            raise CredentialError("The API key contains invalid text.") from None
        if "\0" in key or too_large:
            raise CredentialError("The API key is invalid or too long for Windows Credential Manager.")
        backend = _backend()
        try:
            backend.CredWrite({
                "Type": backend.CRED_TYPE_GENERIC,
                "TargetName": self.target,
                "CredentialBlob": key,
                "Persist": backend.CRED_PERSIST_LOCAL_MACHINE,
                "UserName": "Buddy",
                "Comment": "Buddy OpenAI API key",
            }, 0)
        except Exception as exc:
            raise _failure("save", exc) from None

    def delete(self) -> bool:
        backend = _backend()
        try:
            backend.CredDelete(self.target, backend.CRED_TYPE_GENERIC, 0)
        except Exception as exc:
            if _error_code(exc) == _ERROR_NOT_FOUND:
                return False
            raise _failure("delete", exc) from None
        return True


def load_api_key() -> str | None:
    return WindowsCredentialStore().read()


def save_api_key(key: str) -> None:
    """Save an explicitly entered key, or delete the credential when cleared."""
    WindowsCredentialStore().save(key)


def delete_api_key() -> bool:
    return WindowsCredentialStore().delete()
