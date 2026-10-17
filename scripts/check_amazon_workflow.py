"""Explicit, guarded local Chrome/Amazon check; importing never starts the check."""
import argparse
import json
import re
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QObject
from pywinauto import Desktop
from buddy.automation import WindowsAutomation, InputMonitor, PausedError, _com_apartment
from buddy.config import Settings
from buddy.controller import Controller
from buddy.models import ModelError
from buddy.runtime import DEFAULT_URL, listener_pid

TASK = "In this newly opened Chrome window, go to https://www.amazon.com and search for desktop PC RTX 5090. Use this window; do not open another window."
WORDS = {"desktop", "pc", "rtx", "5090", "gpu", "with", "the", "a", "gaming", "computer", "nvidia", "geforce"}
ADDRESS = {"address and search bar"}
SEARCH = {"search amazon", "search amazon.com", "searchtextbox"}


def search_text(value):
    words = str(value).casefold().split()
    return bool(words) and set(words) <= WORDS and {"desktop", "5090"} <= set(words)


def amazon_url(value, final=False):
    try:
        parsed = urlparse(value if "://" in value else "https://" + value)
        valid = (parsed.scheme == "https" and parsed.hostname in {"amazon.com", "www.amazon.com"}
                 and not parsed.username and not parsed.password and parsed.port in {None, 443}
                 and parsed.path in {"", "/", "/s"} and not parsed.fragment)
        query = parse_qs(parsed.query, keep_blank_values=True)
        if not valid or (not final and set(query) - {"k"}) or ("k" in query and not all(search_text(v) for v in query["k"])):
            return False
        return valid and (not final or (parsed.hostname == "www.amazon.com" and parsed.path == "/s"
                                       and bool(query.get("k")) and all(search_text(v) for v in query["k"])))
    except (TypeError, ValueError):
        return False


class GuardedDesktop(WindowsAutomation):
    def __init__(self, controller):
        super().__init__()
        self.controller, self.owned, self.navigation_sent = controller, None, False

    def check(self):
        controller = self.controller
        monitor = controller.monitor
        if (controller.cancel.is_set() or monitor.error or not monitor._ready.is_set()
                or not monitor._thread or not monitor._thread.is_alive()):
            raise PausedError(monitor.error or "Diagnostic cancelled or physical-input monitor unavailable.")
        if self.owned:
            current = self._native.foreground()
            if not current or any(current.get(k) != self.owned[k] for k in ("hwnd", "pid", "executable")):
                controller.abort("Fresh Chrome window lost foreground ownership.")
                raise PausedError("Fresh Chrome window lost foreground ownership.")

    def _check_pause(self):
        self.check()
        super()._check_pause()

    def fields(self):
        self.check()
        if not self.owned:
            return []
        found = []
        with _com_apartment():
            root = Desktop(backend="uia").window(handle=self.owned["hwnd"]).wrapper_object()
            for info in root.element_info.descendants(control_type="Edit")[:200]:
                wrapper = root.backend.generic_wrapper_class(info)
                try:
                    info = wrapper.element_info
                    name = info.name.casefold()
                    if info.control_type == "Edit" and name in ADDRESS | SEARCH:
                        found.append((name, bool(wrapper.has_keyboard_focus()), str(wrapper.iface_value.CurrentValue)))
                except Exception:
                    continue
        self.check()
        return found

    def allowed(self, step):
        action, args = step.get("action"), step.get("args", {})
        if not self.owned:
            return action == "open_app" and args == {"app": "chrome"}
        self.check()
        if action == "read_screen":
            return args == {}
        if action == "wait":
            seconds = args.get("seconds")
            return set(args) == {"seconds"} and type(seconds) in {int, float} and 0 <= seconds <= 5
        if action == "press_key" and args == {"keys": ["ctrl", "l"]}:
            return True
        fields = self.fields()
        focused = next(((name, value) for name, focus, value in fields if focus), None)
        on_amazon = any(name in ADDRESS and amazon_url(value) for name, _, value in fields)
        if action == "type_text" and set(args) == {"text"} and focused:
            name, _ = focused
            return ((name in ADDRESS and amazon_url(args["text"]))
                    or (name in SEARCH and on_amazon and search_text(args["text"])))
        if action == "press_key" and focused:
            name, value = focused
            if args == {"keys": ["ctrl", "a"]}:
                return name in ADDRESS or (name in SEARCH and on_amazon)
            if args == {"keys": ["enter"]}:
                return ((name in ADDRESS and amazon_url(value))
                        or (name in SEARCH and on_amazon and search_text(value)))
        if action == "click" and set(args) == {"control_id"}:
            control = self._fresh_control(args["control_id"])
            name, kind = control["name"].casefold(), control["control_type"]
            # Only the primary autocomplete row for the exact approved URL;
            # saved products, orders, carts and other suggestions remain denied.
            exact_navigation = False
            if kind == "ListItem" and focused and focused[0] in ADDRESS and amazon_url(focused[1]):
                value = focused[1].casefold()
                exact_navigation = name == value + ", press tab then enter to remove suggestion., " + value
            return ((kind == "Edit" and (name in ADDRESS or (name in SEARCH and on_amazon)))
                    or exact_navigation
                    or (kind == "Button" and name in {"search", "search amazon"} and on_amazon
                        and any(n in SEARCH and search_text(v) for n, _, v in fields)))
        return False

    def verify_search(self):
        if self.navigation_sent:
            for name, _, value in self.fields():
                if name in ADDRESS and amazon_url(value, final=True):
                    self.controller.verified_url = value
                    self.controller.cancel.set()

    def observe(self, **kwargs):
        self.check()
        if not self.owned:
            kwargs = {"include_screenshot": False, "include_controls": False}
        else:
            self.verify_search()
        return super().observe(**kwargs)

    def execute(self, step):
        self.check()
        if not self.allowed(step):
            raise ModelError("Diagnostic declined an action outside its Amazon search allowlist.")
        result = super().execute(step)
        if not result.get("ok"):
            self.controller.abort(str(result.get("error", "Native action failed.")))
            return result
        if not self.owned:
            if not result.get("verified"):
                raise ModelError("Fresh Chrome launch was not verified; no input is permitted.")
            self.owned = self._native.window(result["hwnd"])
            if not self.owned or self.owned["pid"] != result["pid"]:
                raise ModelError("Fresh Chrome native identity did not match the launch result.")
            self.check()
        if step.get("action") == "type_text":
            self.navigation_sent = False  # An address-bar draft does not prove navigation.
        if (step.get("action") == "press_key" and step.get("args") == {"keys": ["enter"]}) or (
                step.get("action") == "click" and self._controls.get(step["args"].get("control_id"), {}).get("control_type") in {"Button", "ListItem"}):
            self.navigation_sent = True
        self.check()
        return result


class DiagnosticController(Controller):
    def __init__(self):
        QObject.__init__(self)
        self.settings = Settings(planner_provider="local", speak_replies=False, max_steps=16)
        self.cancel, self.resume_gate, self.closing = threading.Event(), threading.Event(), threading.Event()
        self.resume_gate.set()
        self.state_lock = threading.Lock()
        self.input_generation, self.running, self.executing_action = 0, True, False
        self.last_history, self.events, self.errors, self.verified_url = [], [], [], ""
        self.desktop = GuardedDesktop(self)
        self.monitor = InputMonitor(lambda: self.abort("Physical input cancelled the diagnostic."))

    def abort(self, reason):
        if reason not in self.errors:
            self.errors.append(reason)
        self.cancel.set()
        self.desktop.request_pause()

    def emit(self, kind, payload=None):
        if kind in {"finished", "error"}:
            self.events.append((kind, payload))
        if kind == "error":
            self.errors.append(str(payload))

    def _pause(self, manual=True):
        self.abort("Diagnostic paused; automatic resume is disabled.")

    def wait_approval(self, step):
        accepted = self.desktop.allowed(step)
        if not accepted:
            self.errors.append("Action declined by diagnostic allowlist: " + json.dumps(step))
        return accepted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Explicitly authorize this guarded desktop diagnostic.")
    parser.add_argument("--buddy-pid", type=int, help="PID of the existing Buddy instance to verify.")
    parser.add_argument("--engine-pid", type=int, help="PID of that instance's existing private engine to verify.")
    parser.add_argument("--engine-release", help="Versioned portable directory, such as Buddy-0.4.3.")
    parser.add_argument("--report", default=str(ROOT / "artifacts/amazon-workflow-source-0.4.3.json"))
    args = parser.parse_args()
    if not args.run:
        parser.error("Pass --run after reviewing the diagnostic guards.")
    if (not args.buddy_pid or args.buddy_pid <= 0 or not args.engine_pid or args.engine_pid <= 0
            or not re.fullmatch(r"Buddy-\d+\.\d+\.\d+", args.engine_release or "")):
        parser.error("Supply positive --buddy-pid/--engine-pid and a versioned --engine-release.")
    report = {"task": TASK, "cloud_requests": False, "audio_captured": False, "passed": False}
    started, controller, watch_stop = time.monotonic(), DiagnosticController(), threading.Event()

    def ensure_existing(client):
        native = controller.desktop._native
        expected = ROOT / "dist" / args.engine_release / "Buddy/runtime/ollama/ollama.exe"
        buddy = ROOT / "dist" / args.engine_release / "Buddy/Buddy.exe"
        if (client.url != DEFAULT_URL or listener_pid() != args.engine_pid
                or Path(native._process_executable(args.engine_pid)).resolve() != expected.resolve()
                or Path(native._process_executable(args.buddy_pid)).resolve() != buddy.resolve()):
            raise ModelError("The diagnostic's pinned Buddy engine/process ownership changed.")
        controller.desktop.check()

    def watch():
        while not watch_stop.wait(0.1):
            if controller.verified_url:
                return
            try:
                controller.desktop.check()
            except Exception as error:
                controller.abort(str(error))
                return

    try:
        controller.monitor.start()
        controller.desktop.check()
        if controller.monitor.input_held():
            raise ModelError("Release physical input before starting the diagnostic.")
        ensure_existing(type("Endpoint", (), {"url": DEFAULT_URL})())
        threading.Thread(target=watch, daemon=True, name="amazon-diagnostic-guard").start()
        with patch("buddy.models.OllamaClient.ensure_running", ensure_existing):
            controller.task_loop("Open a new Chrome window.", controller.settings)
            report["setup_actions"] = controller.last_history
            if not controller.desktop.owned or controller.errors or controller.cancel.is_set():
                raise ModelError("Fresh window setup failed or was cancelled.")
            controller.running = True
            controller.task_loop(TASK, controller.settings)
        if controller.desktop.owned and not controller.cancel.is_set():
            controller.desktop.verify_search()
        report.update(outcome=next((v for k, v in reversed(controller.events) if k == "finished"), "Missing outcome"),
                      verified_url=controller.verified_url, passed=bool(controller.verified_url),
                      actions=[{"action": h["action"], "args": h.get("args", {}),
                                "ok": h["result"].get("ok"), "error": h["result"].get("error", "")}
                               for h in controller.last_history])
    except Exception as error:
        controller.errors.append(str(error))
    finally:
        watch_stop.set()
        controller.monitor.stop()
    report.update(errors=controller.errors, elapsed_seconds=round(time.monotonic() - started, 3))
    destination = Path(args.report).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
