"""Explicit real-GUI Chrome launch and physical-callback responsiveness check."""
from __future__ import annotations

import json
from functools import partial
import multiprocessing
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .config import Settings
from .automation import _NativeDesktop
from .controller import Controller
from .desktop_worker import DesktopWorker
from .intents import literal_launch_step
from .models import ModelError
from .ui import BuddyWindow


class _SmokeController(Controller):
    def change_settings(self, settings):
        pass  # Closing the diagnostic UI must not save real user preferences.


def _quiet_voice(*args, **kwargs):
    return SimpleNamespace(event_epoch=0, close=lambda: None, stop=lambda: None,
                           devices=lambda: [], local_models=lambda: [])


class _StalledDriver:
    """Spawn-safe diagnostic driver; never touches desktop windows or input."""

    def __init__(self, own_pid, pressed, *, phase, operation):
        self.phase, self.operation = phase, operation
        self._controls = {}
        self.phase[0] = -1  # Ready after spawn/imports, before an RPC starts.

    def observe(self, **kwargs):
        self.phase[1] += 1
        if self.operation == "observe":
            self.phase[0] = 1
            threading.Event().wait()  # Parent must discard this stuck process.
        return {"screen": {}, "foreground": None, "windows": [], "controls": []}

    def execute(self, step):
        if step.get("action") != "open_app" or step.get("args") != {"app": "chrome"}:
            raise RuntimeError("Synthetic GUI smoke rejected an unexpected action.")
        self.phase[2] += 1
        self.phase[0] = 2
        threading.Event().wait()  # No action is performed before or after this wait.


def run_gui_smoke(report_path, request="Open the Chrome browser again.", repeat=2, stall=False):
    """Run only in an isolated explicit smoke process; leave Chrome windows open."""
    intent = literal_launch_step(request)
    if not intent or intent["args"] != {"app": "chrome"}:
        raise ValueError("GUI smoke accepts only a standalone Chrome launch request.")
    if type(repeat) is not int or not 1 <= repeat <= 3:
        raise ValueError("GUI smoke repeat must be an integer from one to three.")
    if QApplication.instance() is not None:
        raise ValueError("Run GUI smoke in its own process, without an existing QApplication.")

    destination = Path(report_path).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    report = {"request": request, "repeat": repeat, "stall": bool(stall), "passed": False, "trials": [], "errors": [],
              "model_calls": 0, "audio_captured": False, "model_network_requests": False,
              "desktop_input_sent": False, "callback_count": 0, "heartbeat_count": 0,
              "heartbeat_max_gap_seconds": 0.0, "worker_pids": [], "timed_out": False}
    started, last_heartbeat, active_trial = time.monotonic(), [None], [False]
    stop_stress, returned, user_takeover = threading.Event(), threading.Event(), threading.Event()
    application = QApplication([])
    application.setQuitOnLastWindowClosed(False)
    settings = Settings(speak_replies=False, api_key="", use_environment_api_key=False,
                        max_steps=20, allowed_basic_tasks=["open_chrome"])
    window, desktop = BuddyWindow(settings), DesktopWorker()
    controller = None
    stall_phase, trial_state = [None], [{}]

    def new_stalled_worker():
        context = multiprocessing.get_context("spawn")
        phase = context.RawArray("i", 3)  # entered operation, observe count, execute count
        operation = "execute" if len(report["trials"]) % 2 == 0 else "observe"
        stall_phase[0] = phase
        trial_state[0] = {"operation": operation, "entered": False, "errors": [],
                          "controls_scheduled": False, "pause_confirmed": False, "stop_confirmed": False}
        return DesktopWorker(context=context, driver_factory=partial(_StalledDriver, phase=phase,
                             operation=operation), observe_timeout=1.5, execute_timeout=1.5)

    if stall:
        desktop.close()
        desktop = new_stalled_worker()

    def save_report():
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        with destination.open("w", encoding="utf-8") as output:
            output.write(json.dumps(report, indent=2, ensure_ascii=False))
            output.flush()
            os.fsync(output.fileno())

    def forbid_model(*args, **kwargs):
        report["model_calls"] += 1
        raise ModelError("A standalone GUI launch reached model planning; no model request was made.")

    def finish():
        stop_stress.set()
        application.quit()

    def focus_test_window():
        window.activateWindow()
        if not _NativeDesktop().focus(int(window.winId()), lambda: None):
            report["errors"].append("Windows did not foreground the test window.")
            finish()
            return False
        return True

    def note_worker():
        worker = getattr(desktop, "_worker", None)
        if worker:
            try:
                pid = worker[0].pid
            except ValueError:
                return  # Asynchronous worker cleanup may have closed the handle.
            if pid and pid not in report["worker_pids"]:
                report["worker_pids"].append(pid)

    def heartbeat():
        now = time.monotonic()
        if active_trial[0]:
            report["heartbeat_count"] += 1
            if last_heartbeat[0] is not None:
                report["heartbeat_max_gap_seconds"] = max(report["heartbeat_max_gap_seconds"], now - last_heartbeat[0])
            last_heartbeat[0] = now
            note_worker()
            if stall and stall_phase[0][0] > 0:
                trial_state[0]["entered"] = True
                if trial_state[0]["operation"] == "observe" and not trial_state[0]["controls_scheduled"]:
                    trial_state[0]["controls_scheduled"] = True
                    QTimer.singleShot(400, pause_stalled_observation)
        else:
            last_heartbeat[0] = None

    def pause_stalled_observation():
        if not controller.running or user_takeover.is_set():
            return
        before = time.monotonic()
        window.pause_button.click()
        trial_state[0]["pause_seconds"] = time.monotonic() - before
        trial_state[0]["pause_confirmed"] = not controller.resume_gate.is_set() and controller.pause_reason == "manual"
        QTimer.singleShot(200, stop_stalled_observation)

    def stop_stalled_observation():
        before = time.monotonic()
        window.stop_button.click()
        trial_state[0]["stop_seconds"] = time.monotonic() - before
        trial_state[0]["stop_confirmed"] = controller.cancel.is_set()

    def submit():
        if user_takeover.is_set() or controller.pause_reason == "physical":
            report["errors"].append("Physical takeover stopped the GUI smoke; focus was not restored.")
            finish()
            return
        if not desktop.is_buddy_foreground():
            report["errors"].append("Buddy test UI did not obtain foreground; callback stress is not covered.")
            finish()
            return
        window.task_input.setPlainText(request)
        active_trial[0], last_heartbeat[0] = True, time.monotonic()
        window.run_button.click()  # Actual typed-task UI signal and Controller.run_task.

    def prepare_submit():
        if not stall:
            submit()
            return
        desktop._start()  # Start/import the synthetic child before its 1.5 s RPC deadline.
        note_worker()
        wait_for_stall_ready()

    def wait_for_stall_ready():
        if user_takeover.is_set():
            report["errors"].append("Physical takeover stopped synthetic-worker startup.")
            finish()
        elif stall_phase[0][0] == -1:
            stall_phase[0][0] = 0
            submit()
        else:
            QTimer.singleShot(20, wait_for_stall_ready)

    def on_event(kind, payload):
        nonlocal desktop
        if kind == "error":
            (trial_state[0]["errors"] if stall else report["errors"]).append(str(payload))
        if kind != "finished":
            return
        if active_trial[0] and last_heartbeat[0] is not None:
            report["heartbeat_max_gap_seconds"] = max(report["heartbeat_max_gap_seconds"],
                                                       time.monotonic() - last_heartbeat[0])
        active_trial[0] = False
        note_worker()
        history = controller.last_history
        safe_actions = [{"action": h["action"], "args": h.get("args", {}), "result": h["result"]}
                        for h in history if h["action"] == "open_app"]
        valid = (payload == "Complete" and len(history) == 1 and history[0]["action"] == "open_app"
                 and history[0].get("args") == {"app": "chrome"}
                 and history[0]["result"].get("ok") and history[0]["result"].get("verified")
                 and type(history[0]["result"].get("hwnd")) is int
                 and type(history[0]["result"].get("pid")) is int)
        trial = {"outcome": str(payload), "verified": bool(valid), "actions": safe_actions}
        if stall:
            state, phase = trial_state[0], stall_phase[0]
            state.update(observe_attempts=phase[1], execute_attempts=phase[2])
            if state["operation"] == "execute":
                valid = (payload == "Needs attention" and state["entered"] and phase[2] == 1
                         and len(history) == 1 and history[0]["result"].get("executed") is None
                         and not history[0]["result"].get("ok")
                         and any("timed out during execute" in error for error in state["errors"]))
            else:
                valid = (payload == "Stopped" and state["entered"] and phase[2] == 0
                         and state["pause_confirmed"] and state["stop_confirmed"]
                         and state["pause_seconds"] < 1 and state["stop_seconds"] < 1 and not state["errors"])
            trial.update(verified=bool(valid), stall_checks=state.copy())
        report["trials"].append(trial)
        if not valid or len(report["trials"]) >= repeat or user_takeover.is_set():
            finish()
            return
        if stall:
            desktop.close()
            desktop = new_stalled_worker()
            controller.desktop = desktop
        # Returning to this test UI between completed blank-window launches is
        # permitted only when no real physical takeover occurred.
        if focus_test_window():
            QTimer.singleShot(100, prepare_submit)

    def real_input():
        if controller.running and not desktop.is_buddy_foreground():
            user_takeover.set()
        controller.on_physical_input()

    def stress():
        while not stop_stress.wait(0.002):
            try:
                if controller.running and controller.resume_gate.is_set() and desktop.is_buddy_foreground():
                    controller.on_physical_input()
                    report["callback_count"] += 1
            except Exception as error:
                report["errors"].append("Callback stress failed: " + str(error))
                stop_stress.set()

    def deadline():
        if not returned.wait(25):
            report["timed_out"] = True
            report["errors"].append("GUI smoke exceeded its 25-second deadline.")
            stop_stress.set()
            # These cancellation operations do not acquire Controller.state_lock.
            controller.cancel.set()
            controller.resume_gate.set()
            controller.approval_gate.set()
            desktop.close()
            save_report()
            application.quit()
            if not returned.wait(2):
                # A deadlocked GUI cannot process quit or its own deadline timer.
                # This explicit isolated diagnostic must not leave a hung process.
                os._exit(1)

    stress_thread = None
    timer = QTimer(window)
    timer.setInterval(20)
    try:
        with patch("buddy.controller.VoiceService", _quiet_voice), patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.side_effect = forbid_model
            controller = _SmokeController(window, settings, desktop=desktop, start_services=False)
            controller.event.connect(on_event)
            controller.monitor.on_input = real_input
            controller.monitor.start()
            if controller.monitor.error:
                raise RuntimeError(controller.monitor.error)
            window.show()
            timer.timeout.connect(heartbeat)
            timer.start()
            stress_thread = threading.Thread(target=stress, daemon=True, name="gui-smoke-input-stress")
            stress_thread.start()
            threading.Thread(target=deadline, daemon=True, name="gui-smoke-watchdog").start()
            def begin():
                # The shell/UI that started this explicit diagnostic may still
                # have a physical key/button held. Wait before taking focus.
                if controller.monitor.error:
                    report["errors"].append(controller.monitor.error)
                    finish()
                    return
                if controller.monitor.input_held():
                    QTimer.singleShot(100, begin)
                    return
                report["startup_idle_seconds"] = round(time.monotonic() - started, 3)
                if focus_test_window():
                    QTimer.singleShot(100, prepare_submit)
            QTimer.singleShot(100, begin)
            application.exec()
    except Exception as error:
        report["errors"].append(str(error))
    finally:
        stop_stress.set()
        timer.stop()
        if stress_thread:
            stress_thread.join(timeout=0.5)
        try:
            if controller:
                controller.shutdown()
            else:
                desktop.close()
            window.close()
        except Exception as error:
            report["errors"].append("GUI smoke cleanup failed: " + str(error))
        finally:
            returned.set()

    hwnds = [trial["actions"][0]["result"]["hwnd"] for trial in report["trials"]
             if trial["verified"] and not stall]
    report["stress_covered"] = report["callback_count"] >= 100
    report["physical_takeover"] = user_takeover.is_set()
    if user_takeover.is_set() and len(report["trials"]) < repeat:
        report["errors"].append("Physical input during execution ended the check before further launches.")
    report["heartbeat_max_gap_seconds"] = round(report["heartbeat_max_gap_seconds"], 4)
    report["passed"] = (len(report["trials"]) == repeat and all(t["verified"] for t in report["trials"])
                        and (stall or len(set(hwnds)) == repeat) and report["model_calls"] == 0
                        and report["heartbeat_count"] > 0 and report["heartbeat_max_gap_seconds"] < 1
                        and report["stress_covered"] and not report["timed_out"] and not report["errors"])
    if not report["stress_covered"]:
        report["errors"].append("Fewer than 100 own-GUI physical callbacks; deadlock stress is not covered.")
    save_report()
    return report
