"""Explicit Chrome launch check through the controller, without voice or models."""

import json
from pathlib import Path
import threading
import time
from unittest.mock import patch

from PySide6.QtCore import QObject

from .desktop_worker import DesktopWorker
from .config import Settings
from .controller import Controller
from .intents import literal_launch_step
from .models import ModelError


class _LaunchDesktop(DesktopWorker):
    def observe(self, **kwargs):
        return super().observe(include_screenshot=False,
                               include_controls=kwargs.get("include_controls", True))

    def execute(self, step):
        if step.get("action") != "open_app" or step.get("args") != {"app": "chrome"}:
            raise ValueError("The launch check only permits opening a blank Chrome window.")
        return super().execute(step)


class _LaunchController(Controller):
    def __init__(self):
        QObject.__init__(self)
        self.settings = Settings(speak_replies=False, max_steps=1, allowed_basic_tasks=["open_chrome"])
        self.desktop = _LaunchDesktop()
        self.cancel = threading.Event()
        self.resume_gate = threading.Event()
        self.resume_gate.set()
        self.closing = threading.Event()
        self.state_lock = threading.Lock()
        self.input_generation = 0
        self.running = True
        self.executing_action = False
        self.last_history = []
        self.events = []
        self.model_calls = 0

    def emit(self, kind, payload=None):
        self.events.append((kind, payload))

    def wait_approval(self, step):
        return False  # Never broaden this diagnostic's action permission.

    def forbid_model(self, *args, **kwargs):
        self.model_calls += 1
        raise ModelError("The launch check reached model planning; no model call was made.")


def run_launch_smoke(report_path, request="Open the Chrome browser again."):
    """Opens one requested blank window; never closes existing browser windows."""
    report = {"request": request, "passed": False, "model_calls": 0,
              "audio_captured": False, "model_network_requests": False, "desktop_input_sent": False}
    started = time.monotonic()
    controller = None
    try:
        intent = literal_launch_step(request)
        if not intent or intent["args"] != {"app": "chrome"}:
            raise ValueError("Only a standalone Chrome launch request is supported by this check.")
        controller = _LaunchController()
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.side_effect = controller.forbid_model
            controller.task_loop(request, controller.settings)
        report["model_calls"] = controller.model_calls
        report["actions"] = controller.last_history
        report["errors"] = [payload for kind, payload in controller.events if kind == "error"]
        report["outcome"] = next((payload for kind, payload in reversed(controller.events)
                                  if kind == "finished"), "Missing outcome")
        report["passed"] = (report["outcome"] == "Complete" and controller.model_calls == 0
                            and len(controller.last_history) == 1
                            and controller.last_history[0]["result"].get("verified") is True)
    except Exception as exc:
        report["error"] = str(exc)
    finally:
        if controller is not None:
            controller.desktop.close()
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    destination = Path(report_path).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report
