"""Explicit, isolated Credential Manager checks for source and frozen builds.

Only this module's UUID namespace and synthetic value are permitted. The normal
Buddy key and Settings loader are never used, and reports contain no credentials.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

from . import credentials
from .credentials import CredentialError, WindowsCredentialStore


_TARGET_PREFIX = "BuddyCredentialSmoke/"
_SYNTHETIC_VALUE = "Buddy credential smoke test — synthetic only — 秘密 🎙"
_OPERATIONS = {"write", "read", "delete"}
_STATES = {"written", "matched", "absent", "deleted", "error"}
_SAFE_NATIVE_EXCEPTIONS = {
    ("ModuleNotFoundError", "builtins"), ("ImportError", "builtins"),
    ("TypeError", "builtins"), ("ValueError", "builtins"),
    ("SystemError", "builtins"), ("RuntimeError", "builtins"),
    ("OSError", "builtins"), ("AttributeError", "builtins"),
    ("UnicodeDecodeError", "builtins"), ("LookupError", "builtins"),
    ("error", "pywintypes"),
}


def _validate_target(target: str) -> str:
    """Reject user key targets and noncanonical or nonrandom test identities."""
    if not isinstance(target, str) or not target.startswith(_TARGET_PREFIX):
        raise ValueError("Credential smoke targets must use a new test UUID.")
    suffix = target[len(_TARGET_PREFIX):]
    try:
        identity = uuid.UUID(suffix)
    except (ValueError, AttributeError):
        raise ValueError("Credential smoke targets must use a new test UUID.") from None
    if str(identity) != suffix or identity.version != 4 or identity.variant != uuid.RFC_4122:
        raise ValueError("Credential smoke targets must use a new test UUID.")
    return target


def _write_report(path: str | Path, report: dict) -> None:
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(report, indent=2, ensure_ascii=True), encoding="utf-8")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _native_read_diagnostic(target: str) -> dict:
    """Diagnose frozen conversion/import failures only in the smoke namespace."""
    _validate_target(target)
    try:
        backend = credentials._backend()
        backend.CredRead(target, backend.CRED_TYPE_GENERIC, 0)
        return {"native_read": "succeeded"}
    except Exception as exc:
        identity = (type(exc).__name__, type(exc).__module__)
        if identity not in _SAFE_NATIVE_EXCEPTIONS:
            identity = ("other", "other")
        # Never return exception text, args, credential contents, or a raw blob.
        return {"native_read": "failed", "exception_type": identity[0], "exception_module": identity[1]}


def run_credential_smoke_operation(operation: str, target: str, report_path: str | Path) -> dict:
    """Run one child operation; the caller may return 0 when report['ok'] is True."""
    report = {"ok": False, "state": "error"}
    try:
        if operation not in _OPERATIONS:
            raise ValueError("The credential smoke operation is invalid.")
        _validate_target(target)  # Validate before constructing or accessing a store.
        store = WindowsCredentialStore(target)
        current = store.read()
        if operation == "write":
            # A newly generated identity should be absent. Refuse to overwrite
            # an existing value even in the isolated smoke namespace.
            if current is not None:
                raise ValueError("The credential smoke target is already occupied.")
            store.save(_SYNTHETIC_VALUE)
            report.update(ok=True, state="written")
        elif current is not None and current != _SYNTHETIC_VALUE:
            raise ValueError("The credential smoke target contains unexpected data.")
        elif operation == "read":
            report.update(ok=True, state="matched" if current is not None else "absent")
        elif current is None:
            report.update(ok=True, state="absent")
        else:
            store.delete()
            if store.read() is not None:
                raise ValueError("The credential smoke deletion could not be verified.")
            report.update(ok=True, state="deleted")
    except CredentialError as exc:
        report["error"] = str(exc)
        report["diagnostic"] = _native_read_diagnostic(target)
    except ValueError as exc:
        # Both exceptions originate from fixed, value-free messages above or
        # the store's explicitly sanitized Windows diagnostics.
        report["error"] = str(exc)
    except Exception:
        report["error"] = "The isolated credential smoke operation failed."
    _write_report(report_path, report)
    return report


def _child_command(operation: str, target: str, report_path: Path) -> list[str]:
    _validate_target(target)
    executable = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "buddy.app"]
    return executable + ["--credential-smoke-operation", operation,
                         "--credential-smoke-target", target,
                         "--credential-smoke-report", str(report_path)]


def _run_child(operation: str, target: str, report_path: Path) -> dict:
    """Use separate processes to prove that the OS vault survives app exit."""
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "timeout": 30, "check": False}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    kwargs["cwd"] = str(Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
                        else Path(__file__).resolve().parents[1])
    try:
        subprocess.run(_child_command(operation, target, report_path), **kwargs)
        if report_path.stat().st_size > 4096:
            raise ValueError("Unexpected child report size")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if not isinstance(report, dict) or type(report.get("ok")) is not bool or report.get("state") not in _STATES:
            raise ValueError("Unexpected child report")
        # Deliberately propagate only fixed status fields. Neither unexpected
        # child output nor exception messages can enter the parent report.
        result = {"ok": report["ok"], "state": report["state"]}
        diagnostic = report.get("diagnostic")
        if isinstance(diagnostic, dict) and diagnostic.get("native_read") in {"succeeded", "failed"}:
            result["diagnostic"] = {"native_read": diagnostic["native_read"]}
            identity = (diagnostic.get("exception_type"), diagnostic.get("exception_module"))
            if identity in _SAFE_NATIVE_EXCEPTIONS or identity == ("other", "other"):
                result["diagnostic"].update(exception_type=identity[0], exception_module=identity[1])
        return result
    except subprocess.TimeoutExpired:
        return {"ok": False, "state": "error", "error": "The credential smoke child timed out."}
    except Exception:
        return {"ok": False, "state": "error", "error": "The credential smoke child did not produce a valid report."}


def run_credential_smoke(report_path: str | Path) -> dict:
    """Write/read/delete/read a new synthetic credential across app processes."""
    target = _TARGET_PREFIX + str(uuid.uuid4())
    report = {"ok": False, "synthetic_target": target,
              "user_credentials_accessed": False, "cloud_requests": False,
              "separate_processes": True, "operations": {}}
    with tempfile.TemporaryDirectory(prefix="buddy-credential-smoke-") as temporary:
        directory = Path(temporary)
        try:
            for label, operation, expected in (("write", "write", {"written"}),
                                                ("read_after_exit", "read", {"matched"}),
                                                ("delete", "delete", {"deleted"}),
                                                ("read_after_delete", "read", {"absent"})):
                result = _run_child(operation, target, directory / (label + ".json"))
                report["operations"][label] = result
                if not result["ok"] or result["state"] not in expected:
                    break
            else:
                report["ok"] = True
        finally:
            # Cleanup also runs when an earlier child fails. The delete helper
            # refuses unknown data and touches only this UUID test target.
            cleanup = _run_child("delete", target, directory / "cleanup.json")
            report["cleanup"] = cleanup
            report["ok"] = report["ok"] and cleanup["ok"] and cleanup["state"] == "absent"
    if not report["ok"]:
        report["error"] = "The isolated credential persistence check failed."
    _write_report(report_path, report)
    return report
