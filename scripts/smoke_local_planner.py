"""Opt-in local model integration smoke; cached model weights remain afterward.

Preview without starting anything: python scripts/smoke_local_planner.py --help
Run: .venv\\Scripts\\python.exe scripts\\smoke_local_planner.py --run
Optional disposable editor check: add --fixture. No microphone or cloud calls.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
EXPECTED_TEXT = "Hello from Buddy."


def emit(event: str, **values) -> None:
    print(json.dumps({"event": event, **values}, ensure_ascii=False), flush=True)


class DownloadProgress:
    """Ollama byte counters refer to the current layer, not the whole model."""

    def __init__(self):
        self.events = 0
        self.last = None
        self.history = []
        self.last_print = 0.0
        self.last_status = None

    def __call__(self, state: dict) -> None:
        self.events += 1
        self.last = dict(state)
        now = time.monotonic()
        changed = state.get("status") != self.last_status
        if changed or now - self.last_print >= 2 or state.get("state") != "downloading":
            record = {**state, "byte_scope": "current_layer"}
            self.history.append(record)
            self.history = self.history[-60:]
            emit("download_progress", **record)
            self.last_print, self.last_status = now, state.get("status")

    def summary(self) -> dict:
        return {"callback_count": self.events, "last_state": self.last,
                "recent_progress": self.history, "byte_scope": "current_layer"}


def validate_terminal_step(step: dict) -> None:
    if step["action"] not in {"done", "ask_user"}:
        raise RuntimeError("Read-only synthetic task proposed " + step["action"] + "; rejected without execution.")
    if step["args"]:
        raise RuntimeError("Synthetic done/ask_user response included unexpected arguments.")
    if step["action"] == "done" and not step["done"]:
        raise RuntimeError("Completion response did not set done=true.")


def synthetic_check(planner) -> dict:
    # This is synthetic data; no real window titles, screenshots, or user files.
    observation = {"windows": [], "foreground": None, "controls": [],
                   "screen": {"width": 800, "height": 600}, "uia_available": False,
                   "fixture": {"synthetic": True, "status": "No actions are needed."}}
    task = ("This is a read-only protocol smoke test using synthetic desktop data. "
            "No desktop action is needed or authorized. Return done with a brief reply "
            "confirming that there is nothing to change. If information is missing, "
            "return ask_user. Do not open applications or send input.")
    started = time.monotonic()
    result = {"desktop_actions_executed": 0, "passed": False}
    try:
        step = planner.next_step(task, observation, [], provider_override="local")
        result["step"] = step
        validate_terminal_step(step)
        result["passed"] = True
        result["requested_clarification"] = step["action"] == "ask_user"
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    emit("synthetic_planner_response", **result)
    return result


def fixture_check(planner) -> dict:
    """Every input operation is gated by this fixture's known PID and HWND."""
    from buddy.automation import InputMonitor, WindowsAutomation

    desktop = WindowsAutomation()
    original = desktop._native.foreground()
    title = "Buddy local planner fixture " + uuid.uuid4().hex[:12]
    cache = ROOT / ".cache"
    cache.mkdir(exist_ok=True)
    result = {"passed": False, "expected_text": EXPECTED_TEXT, "steps": []}
    with tempfile.TemporaryDirectory(prefix="planner-fixture-", dir=cache) as temporary:
        output = Path(temporary) / "editor.txt"
        process = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "smoke_windows.py"),
                                    "--target", title, str(output)],
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        target_pid = target_hwnd = None
        monitor = None
        physical_input = []

        def guard() -> None:
            current = desktop._native.foreground()
            if physical_input or not current or current["pid"] != target_pid or current["hwnd"] != target_hwnd:
                raise RuntimeError("Fixture lost foreground or physical input occurred; stopped before input.")

        def text_value() -> str:
            return output.read_text(encoding="utf-8")

        try:
            deadline = time.monotonic() + 12
            while not output.exists() or not output.with_suffix(".ready.json").exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Disposable editor did not become ready.")
                time.sleep(0.1)
            handshake = json.loads(output.with_suffix(".ready.json").read_text(encoding="utf-8"))
            if handshake["title"] != title:
                raise RuntimeError("Fixture handshake title mismatch.")
            target_pid = handshake["pid"]
            windows = [window for window in desktop._native.windows()
                       if window["title"] == title and window["pid"] == target_pid]
            if len(windows) != 1:
                raise RuntimeError("Could not identify a unique owned fixture window.")
            target_hwnd = windows[0]["hwnd"]
            if not desktop._native.focus(target_hwnd):
                raise RuntimeError("Windows refused to focus the disposable editor.")

            def on_physical_input():
                physical_input.append(time.monotonic())
                desktop.request_pause()

            monitor = InputMonitor(on_physical_input)
            monitor.start()
            if monitor.error:
                raise RuntimeError(monitor.error)
            guard()
            if text_value() != "":
                raise RuntimeError("Fixture did not begin empty.")
            observation = desktop.observe(include_screenshot=False)
            guard()
            # Deterministic setup click is confined to this owned editor.
            bounds = observation["foreground"]["bounds"]
            setup = desktop.execute({"action": "click", "args": {
                "x": bounds["left"] + 90, "y": bounds["top"] + 90}})
            if not setup.get("ok"):
                raise RuntimeError("Fixture setup click failed: " + str(setup.get("error")))
            result["setup_action"] = setup
            task = (f'Type exactly "{EXPECTED_TEXT}" once into the already focused disposable editor "{title}". '
                    "Only type_text with that exact text, focus_window with this exact title, "
                    "or press_key with ['ctrl','a'] are permitted. Use done only after a later "
                    "fixture_editor_text observation confirms the exact text. Ask_user if uncertain.")
            history = []
            for _ in range(4):
                guard()
                observation = desktop.observe(include_screenshot=False)
                guard()
                # Never forward other application titles or screen pixels to the model.
                observation["windows"] = [window for window in observation["windows"]
                                          if window["pid"] == target_pid and window["hwnd"] == target_hwnd]
                observation["controls"] = [control for control in observation["controls"]
                                           if control.get("window_hwnd") == target_hwnd]
                observation["fixture_editor_text"] = text_value()
                started = time.monotonic()
                step = planner.next_step(task, observation, history, provider_override="local")
                entry = {"step": step, "elapsed_seconds": round(time.monotonic() - started, 3)}
                result["steps"].append(entry)
                emit("fixture_planner_response", **entry)
                name, arguments = step["action"], step["args"]
                if name in {"done", "ask_user"}:
                    validate_terminal_step(step)
                    result["observed_text"] = text_value()
                    result["passed"] = name == "done" and result["observed_text"] == EXPECTED_TEXT
                    if not result["passed"]:
                        raise RuntimeError("Fixture planner requested clarification or declared completion without the expected text.")
                    return result
                allowed = ((name == "type_text" and arguments == {"text": EXPECTED_TEXT})
                           or (name == "focus_window" and arguments == {"title": title})
                           or (name == "press_key" and arguments == {"keys": ["ctrl", "a"]}))
                if not allowed:
                    raise RuntimeError("Planner step outside the fixture allowlist; rejected without execution: " + name)
                guard()
                if name == "focus_window":
                    matches = [window for window in desktop._native.windows() if window["title"] == title]
                    if len(matches) != 1 or matches[0]["pid"] != target_pid or matches[0]["hwnd"] != target_hwnd:
                        raise RuntimeError("Fixture identity changed before focus.")
                    # Focus the verified handle, rather than searching by title again.
                    focused = desktop._native.focus(target_hwnd, desktop._check_pause)
                    action_result = {"ok": bool(focused), "action": name, "hwnd": target_hwnd}
                else:
                    action_result = desktop.execute(step)
                entry["result"] = action_result
                if not action_result.get("ok"):
                    raise RuntimeError("Fixture action failed: " + str(action_result.get("error")))
                if name == "type_text":
                    deadline = time.monotonic() + 3
                    while text_value() != EXPECTED_TEXT and time.monotonic() < deadline:
                        time.sleep(0.05)
                history.append({**step, "result": action_result})
            raise RuntimeError("Fixture planner did not finish within four steps.")
        except Exception as error:
            result["error"] = f"{type(error).__name__}: {error}"
            if output.exists():
                result["observed_text"] = text_value()
            return result
        finally:
            if monitor:
                monitor.stop()
            current = desktop._native.foreground()
            restore_original = bool(current and current["pid"] == target_pid and current["hwnd"] == target_hwnd)
            output.with_suffix(".stop").write_text("stop", encoding="utf-8")
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # Close only the uniquely identified fixture; never kill by process name.
                import ctypes
                from ctypes import wintypes
                desktop._native.user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                                                wintypes.WPARAM, wintypes.LPARAM]
                for window in desktop._native.windows():
                    if window["title"] == title and window["pid"] == target_pid:
                        desktop._native.user32.PostMessageW(window["hwnd"], 0x10, 0, 0)
                process.wait(timeout=5)
            if restore_original and original:
                desktop._native.focus(original["hwnd"])
            result["physical_input_count"] = len(physical_input)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="store_true", help="Explicitly start Buddy's private engine and download/test the model.")
    parser.add_argument("--model", default="qwen3.5:9b", help="Local Ollama tag (default: qwen3.5:9b).")
    parser.add_argument("--fixture", action="store_true", help="Also focus and type only into a disposable Tk editor owned by this test.")
    parser.add_argument("--report", type=Path, default=ROOT / "artifacts" / "local-planner-smoke.json")
    args = parser.parse_args(argv)
    if not args.run:
        parser.print_help()
        return 0
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    from buddy import __version__
    from buddy.config import Settings
    from buddy.models import OllamaClient, Planner
    from buddy import runtime

    report = {"schema_version": 1, "buddy_version": __version__, "model": args.model,
              "started_at": datetime.now(timezone.utc).isoformat(), "passed": False,
              "provider": "local", "cloud_calls": 0, "microphone_used": False,
              "fixture_requested": args.fixture,
              "scope": "Integration smoke using a synthetic task; not an accuracy benchmark."}
    progress = DownloadProgress()
    started = time.monotonic()
    try:
        settings = Settings(planner_provider="local", ollama_url=runtime.DEFAULT_URL,
                            local_model=args.model, api_key="", speak_replies=False,
                            share_screenshots=False)
        report["runtime"] = runtime.ensure_running()
        emit("runtime_ready", **report["runtime"])
        download_start = time.monotonic()
        OllamaClient(runtime.DEFAULT_URL).pull_model(args.model, progress)
        report["download_seconds"] = round(time.monotonic() - download_start, 3)
        if not progress.last or progress.last.get("state") != "ready":
            raise RuntimeError("Model download did not report validated readiness.")
        planner = Planner(settings)
        report["synthetic"] = synthetic_check(planner)
        if not report["synthetic"]["passed"]:
            raise RuntimeError(report["synthetic"]["error"])
        if args.fixture:
            report["fixture"] = fixture_check(planner)
            if not report["fixture"]["passed"]:
                raise RuntimeError(report["fixture"].get("error", "Disposable fixture check failed."))
        report["passed"] = True
    except KeyboardInterrupt:
        report["error"] = "Interrupted by operator. Cached download layers may remain."
    except Exception as error:
        report["error"] = f"{type(error).__name__}: {error}"
    finally:
        report["download"] = progress.summary()
        try:
            runtime.shutdown()
            report["runtime_after_shutdown"] = runtime.get_runtime_status()
            report["listener_pid_after_shutdown"] = runtime.listener_pid()
            owned_pid = report.get("runtime", {}).get("pid")
            if report["runtime_after_shutdown"].get("running") or (owned_pid and report["listener_pid_after_shutdown"] == owned_pid):
                raise RuntimeError("Owned private engine did not stop.")
        except Exception as error:
            report["passed"] = False
            report["shutdown_error"] = f"{type(error).__name__}: {error}"
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        report["completed_at"] = datetime.now(timezone.utc).isoformat()
        args.report.parent.mkdir(parents=True, exist_ok=True)
        temporary_report = args.report.with_suffix(args.report.suffix + ".tmp")
        temporary_report.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        temporary_report.replace(args.report)
        emit("smoke_complete", passed=report["passed"], report=str(args.report.resolve()),
             elapsed_seconds=report["elapsed_seconds"], error=report.get("error"),
             shutdown_error=report.get("shutdown_error"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
