r"""Explicit desktop integration check using a disposable window owned by this test.

Run from the repository: .venv\Scripts\python.exe scripts\smoke_windows.py
It focuses, clicks, and types only into its own temporary test window.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def target(title, output):
    import tkinter as tk
    app = tk.Tk()
    app.title(title)
    app.geometry("600x260+200+150")
    editor = tk.Text(app, font=("Segoe UI", 14))
    editor.pack(fill="both", expand=True, padx=12, pady=12)
    editor.focus_set()
    result_path = Path(output)
    ready_path = result_path.with_suffix(".ready.json")
    stop_path = result_path.with_suffix(".stop")
    ready_path.write_text(json.dumps({"pid": os.getpid(), "title": title}), encoding="utf-8")
    def update():
        if stop_path.exists():
            app.destroy()
            return
        try:
            temporary = result_path.with_suffix(".tmp")
            temporary.write_text(editor.get("1.0", "end-1c"), encoding="utf-8")
            temporary.replace(result_path)
        except OSError:
            pass  # A brief reader lock should not stop the fixture's update loop.
        app.after(50, update)
    app.after(100, update)
    app.mainloop()


def smoke():
    from buddy.automation import InputMonitor, WindowsAutomation
    cache = ROOT / ".cache" / "desktop-smoke"
    cache.mkdir(parents=True, exist_ok=True)
    title = "Buddy disposable automation test " + uuid.uuid4().hex[:8]
    output = cache / (title.split()[-1] + ".txt")
    desktop = WindowsAutomation()
    original = desktop._native.foreground()
    process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                "--target", title, str(output)],
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    results = []
    target_pid = None
    monitor = None
    physical_activity = []
    initial_text = None
    try:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if output.exists():
                break
            if process.poll() is not None:
                raise RuntimeError("Disposable test window failed to launch")
            time.sleep(0.1)
        else:
            raise RuntimeError("Disposable test window did not become ready")
        # The Windows venv redirector can have a different PID from its Python
        # child. Trust the unique fixture's handshake, not the launcher's PID.
        ready = json.loads(output.with_suffix(".ready.json").read_text(encoding="utf-8"))
        assert ready["title"] == title
        target_pid = ready["pid"]
        def physical_input():
            desktop.request_pause()
            physical_activity.append(time.monotonic())
        monitor = InputMonitor(physical_input)
        monitor.start()
        if monitor.error:
            raise RuntimeError(monitor.error)
        def execute(action, args):
            result = desktop.execute({"action": action, "args": args})
            results.append(result)
            if not result.get("ok"):
                raise RuntimeError(json.dumps(result))
        def expect_text(expected):
            deadline = time.monotonic() + 3
            actual = None
            while time.monotonic() < deadline:
                try:
                    actual = output.read_text(encoding="utf-8")
                    if actual == expected:
                        return
                except OSError:
                    pass
                time.sleep(0.05)
            raise AssertionError(f"Disposable editor content differs: {actual!r}")
        execute("focus_window", {"title": title})
        observation = desktop.observe()
        assert observation["foreground"] and observation["foreground"]["pid"] == target_pid, (
            "Disposable target lost foreground before observation", target_pid,
            observation["foreground"], results)
        bounds = observation["foreground"]["bounds"]
        initial_text = output.read_text(encoding="utf-8")
        assert initial_text == "", f"Disposable editor did not start empty: {initial_text!r}"
        execute("click", {"x": bounds["left"] + 90, "y": bounds["top"] + 90})
        execute("type_text", {"text": "Hello from Buddy — voice to Windows ✓"})
        expect_text("Hello from Buddy — voice to Windows ✓")
        execute("press_key", {"keys": ["ctrl", "a"]})
        execute("type_text", {"text": "Unicode, focus, clipboard, and shortcuts passed."})
        expect_text("Unicode, focus, clipboard, and shortcuts passed.")
        desktop.request_pause()
        paused = desktop.execute({"action": "type_text", "args": {"text": "must not type"}})
        assert paused.get("paused") and not paused["ok"]
        assert output.read_text(encoding="utf-8") == "Unicode, focus, clipboard, and shortcuts passed."
        summary = {"passed": True, "actions_verified": len(results),
                   "pause_blocks_input": True, "unicode_text": True,
                   "initial_editor_text": initial_text,
                   "physical_input_count": len(physical_activity),
                   "ui_automation_available": observation["uia_available"]}
        (cache / "result.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary))
    except Exception:
        actual = output.read_text(encoding="utf-8") if output.exists() else None
        print(json.dumps({"passed": False, "initial_editor_text": initial_text,
                          "observed_editor_text": actual,
                          "physical_input_count": len(physical_activity)}, ensure_ascii=False))
        raise
    finally:
        if monitor:
            monitor.stop()
        foreground = desktop._native.foreground()
        restore_original = bool(foreground and foreground["pid"] == target_pid)
        output.with_suffix(".stop").write_text("stop", encoding="utf-8")
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # Close only this unique fixture, including a venv redirector's
            # child. Never terminate Python processes by name or enumeration.
            import ctypes
            from ctypes import wintypes
            desktop._native.user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                                            wintypes.WPARAM, wintypes.LPARAM]
            for window in desktop._native.windows():
                if window["title"] == title and window["pid"] == target_pid:
                    desktop._native.user32.PostMessageW(window["hwnd"], 0x10, 0, 0)  # WM_CLOSE
            process.wait(timeout=5)
        if original and restore_original:
            desktop._native.focus(original["hwnd"])


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--target":
        target(sys.argv[2], sys.argv[3])
    else:
        smoke()
