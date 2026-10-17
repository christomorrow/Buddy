"""Orchestration tests with no microphones, desktop input, or network requests."""

import json
from dataclasses import replace
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject

from buddy.config import Settings
from buddy.automation import PausedError
from buddy.controller import Controller, requires_approval
from buddy.models import ModelError, OllamaClient, Planner, parse_step


def step(action, args=None, reply="", needs_cloud=False):
    return {"action": action, "args": args or {}, "reply": reply,
            "explanation": reply or action, "done": action == "done",
            "needs_cloud": needs_cloud}


def voice_event(text, source="recording", epoch=0):
    return {"text": text, "source": source, "epoch": epoch}


class Desktop:
    def __init__(self):
        self.observations = 0
        self.executed = []
        self.paused = False

    def observe(self, **kwargs):
        self.observations += 1
        return {"revision": self.observations, "windows": [], "controls": [],
                "foreground": {"hwnd": 10}, "screen": {}}

    def execute(self, action):
        self.executed.append(action)
        return {"ok": not self.paused, "paused": self.paused}

    def request_pause(self):
        self.paused = True

    def clear_pause(self):
        self.paused = False

    def is_buddy_foreground(self):
        return False


class Harness(Controller):
    """Initialize the QObject but skip every real application service."""

    def __init__(self, **settings):
        QObject.__init__(self)
        self.settings = Settings(preview_actions=False, speak_replies=False,
                                 max_steps=6, api_key="test-key-not-real", **settings)
        self.desktop = Desktop()
        self.voice = SimpleNamespace(stop=lambda: None, speak=lambda text: None, event_epoch=0)
        self.window = SimpleNamespace(set_realtime=lambda state: None,
                                      set_recording=lambda state: None)
        self.cancel = threading.Event()
        self.resume_gate = threading.Event()
        self.resume_gate.set()
        self.approval_gate = threading.Event()
        self.approved = False
        self.running = True
        self.live = False
        self.last_task = "Test scratch application"
        self.last_history = []
        self.input_generation = 0
        self.pause_reason = None
        self.last_physical_input = 0.0
        self.executing_action = False
        self.approval_pending = False
        self.state_lock = threading.Lock()
        self.closing = threading.Event()
        self.active_downloads = {}
        self.installed_models = []
        self.refreshing_models = False
        self.models_refresh_pending = False
        self.api_test_generation = 0
        self.key_save_pending = False
        self.key_save_timer = Mock()
        self.inactivity_timer = Mock()
        self.monitor = SimpleNamespace(error=None, input_held=Mock(return_value=False))
        self.refresh_models = Mock()
        self.events = []
        self.approval_shown = threading.Event()
        self.finished = threading.Event()
        self.on_event = None

    def emit(self, kind, payload=None):
        self.events.append((kind, payload))
        if kind == "approval":
            self.approval_shown.set()
        if kind == "finished":
            self.finished.set()
        if self.on_event:
            self.on_event(kind, payload)


class ControllerTests(unittest.TestCase):
    def test_takeover_resumes_at_five_seconds_and_input_in_buddy_extends_it(self):
        controller = Harness()
        now = [100.0]
        with patch("buddy.controller.time.monotonic", side_effect=lambda: now[0]):
            controller.on_physical_input()
            self.assertEqual(controller.pause_reason, "physical")
            self.assertFalse(controller.resume_gate.is_set())
            now[0] = 103.0
            controller.desktop.is_buddy_foreground = lambda: True
            controller.on_physical_input()
            now[0] = 107.999
            self.assertFalse(controller.check_input_idle())
            now[0] = 108.0
            self.assertTrue(controller.check_input_idle())
        self.assertIsNone(controller.pause_reason)
        self.assertTrue(controller.resume_gate.is_set())
        self.assertFalse(controller.desktop.paused)
        self.assertEqual(controller.input_generation, 2)

    def test_resume_invalidates_plan_started_after_unpaused_gate_check(self):
        controller = Harness()
        original_wait = controller.wait_unpaused
        checks = []
        calls = []
        def wait_then_takeover():
            ready = original_wait()
            if not checks:
                with patch("buddy.controller.time.monotonic", return_value=100.0):
                    controller.on_physical_input()
            checks.append(ready)
            return ready
        controller.wait_unpaused = wait_then_takeover
        def plan(task, observation, history, **kwargs):
            calls.append(observation["revision"])
            if len(calls) == 1:
                with patch("buddy.controller.time.monotonic", return_value=105.0):
                    self.assertTrue(controller.check_input_idle())
                return step("type_text", {"text": "Stale text"})
            return step("done", reply="Fresh complete")
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.side_effect = plan
            controller.task_loop(controller.last_task, controller.settings)
        self.assertEqual(calls, [1, 2])
        self.assertEqual(controller.desktop.executed, [])
        self.assertFalse(controller.approval_shown.is_set())

    def test_stop_between_action_admission_and_execution_clears_inflight_flag(self):
        controller = Harness()
        real_lock = controller.state_lock
        class CancelAtAdmission:
            def __enter__(self):
                real_lock.acquire()
            def __exit__(self, *args):
                admitted = controller.executing_action
                real_lock.release()
                if admitted:
                    controller.cancel.set()
        controller.state_lock = CancelAtAdmission()
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.return_value = step("read_screen")
            controller.task_loop(controller.last_task, controller.settings)
        self.assertEqual(controller.desktop.executed, [])
        self.assertFalse(controller.executing_action)
        self.assertFalse(controller.running)
        self.assertIn(("finished", "Stopped"), controller.events)

    def test_held_input_blocks_resume_and_last_release_restarts_idle(self):
        controller = Harness()
        now = [100.0]
        with patch("buddy.controller.time.monotonic", side_effect=lambda: now[0]):
            controller.on_physical_input()
            now[0] = 106.0
            controller.monitor.input_held.return_value = True
            self.assertFalse(controller.check_input_idle())
            now[0] = 110.0
            controller.monitor.input_held.return_value = False
            controller.on_physical_input()  # Physical key/button release.
            now[0] = 114.999
            self.assertFalse(controller.check_input_idle())
            now[0] = 115.0
            self.assertTrue(controller.check_input_idle())

    def test_manual_pause_stays_manual_even_after_more_physical_input(self):
        controller = Harness()
        with patch("buddy.controller.time.monotonic", return_value=100.0):
            controller.on_physical_input()
            controller.pause()
            controller.on_physical_input()
        with patch("buddy.controller.time.monotonic", return_value=200.0):
            self.assertFalse(controller.check_input_idle())
        self.assertEqual(controller.pause_reason, "manual")
        self.assertFalse(controller.resume_gate.is_set())

    def test_driver_pause_result_preserves_physical_takeover_idle_timer(self):
        controller = Harness()
        with patch("buddy.controller.time.monotonic", return_value=100.0):
            controller.on_physical_input()
            controller._pause(manual=False)
        self.assertEqual(controller.input_generation, 1)
        self.assertEqual(controller.pause_reason, "physical")
        self.assertEqual(controller.last_physical_input, 100.0)
        with patch("buddy.controller.time.monotonic", return_value=105.0):
            self.assertTrue(controller.check_input_idle())

    def test_idle_never_approves_or_resumes_stopped_finished_or_closing_task(self):
        for blocked in ("approval", "cancel", "closing", "finished"):
            with self.subTest(blocked=blocked):
                controller = Harness()
                with patch("buddy.controller.time.monotonic", return_value=100.0):
                    controller.on_physical_input()
                if blocked == "approval":
                    controller.approval_pending = True
                elif blocked == "finished":
                    controller.running = False
                else:
                    getattr(controller, blocked).set()
                with patch("buddy.controller.time.monotonic", return_value=110.0):
                    self.assertFalse(controller.check_input_idle())
                self.assertFalse(controller.resume_gate.is_set())
                self.assertFalse(controller.approval_gate.is_set())

    def test_auto_resume_discards_old_plan_and_observes_again(self):
        controller = Harness()
        entered, release = threading.Event(), threading.Event()
        calls = []
        def plan(task, observation, history, **kwargs):
            calls.append(observation["revision"])
            if len(calls) == 1:
                entered.set()
                release.wait(2)
                return step("type_text", {"text": "Stale text"})
            return step("done", reply="Fresh complete")
        thread = self.run_thread(controller, plan)
        self.assertTrue(entered.wait(2))
        with patch("buddy.controller.time.monotonic", return_value=100.0):
            controller.on_physical_input()
        with patch("buddy.controller.time.monotonic", return_value=105.0):
            self.assertTrue(controller.check_input_idle())
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(calls, [1, 2])
        self.assertEqual(controller.desktop.executed, [])
        self.assertFalse(controller.approval_shown.is_set())
        self.assertIn(("assistant", "Fresh complete"), controller.events)

    def test_auto_resume_waits_for_old_native_action_to_acknowledge_pause(self):
        controller = Harness()
        entered, release, acknowledged = threading.Event(), threading.Event(), threading.Event()
        stale_text_sent = []
        def execute(action):
            entered.set()
            release.wait(2)
            if controller.desktop.paused:
                return {"ok": False, "paused": True}
            stale_text_sent.append(action)
            return {"ok": True}
        controller.desktop.execute = execute
        calls = []
        def plan(task, observation, history, **kwargs):
            calls.append(observation["revision"])
            return step("type_text", {"text": "Old plan"}) if len(calls) == 1 else step("ask_user", reply="Fresh observation ready")
        def events(kind, payload):
            if kind == "approval":
                controller.approve(True)
            elif kind == "event" and str(payload).startswith("01 · type_text"):
                acknowledged.set()
        controller.on_event = events
        thread = self.run_thread(controller, plan)
        self.assertTrue(entered.wait(2))
        with patch("buddy.controller.time.monotonic", return_value=100.0):
            controller.on_physical_input()
        with patch("buddy.controller.time.monotonic", return_value=105.0):
            self.assertFalse(controller.check_input_idle())
            self.assertTrue(controller.desktop.paused)
            release.set()
            self.assertTrue(acknowledged.wait(2))
            self.assertTrue(controller.check_input_idle())
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(stale_text_sent, [])
        self.assertEqual(calls, [1, 2])
        self.assertIsNone(controller.pause_reason)

    def test_spoken_reply_guidance_change_restarts_live_only_when_applied(self):
        controller = Harness()
        controller.window = Mock()
        controller.voice.stop = Mock()
        controller.live = True
        with patch.object(Settings, "save"):
            controller.change_settings(replace(controller.settings, live_response_instructions="One sentence, please."))
        controller.voice.stop.assert_called_once_with()
        self.assertFalse(controller.live)

    def test_nonvoice_settings_do_not_stop_live_listening(self):
        controller = Harness()
        controller.window = Mock()
        controller.voice.stop = Mock()
        controller.live = True
        with patch.object(Settings, "save"):
            controller.change_settings(replace(controller.settings, max_steps=10, allowed_basic_tasks=[]))
        controller.voice.stop.assert_not_called()
        self.assertTrue(controller.live)
        controller.window.set_realtime.assert_not_called()

    def test_voice_setting_change_stops_old_live_stream(self):
        controller = Harness()
        controller.window = Mock()
        controller.voice.stop = Mock()
        controller.live = True
        with patch.object(Settings, "save"):
            controller.change_settings(replace(controller.settings, microphone=12))
        controller.voice.stop.assert_called_once_with()
        self.assertFalse(controller.live)
        controller.window.set_realtime.assert_called_once_with(False)

    def test_voice_status_cannot_hide_desktop_takeover_pause(self):
        controller = Harness()
        controller.window = Mock()
        controller.resume_gate.clear()
        controller.handle_event("status", "Listening…")
        controller.window.set_status.assert_called_once_with("Paused — click Resume when ready")

    def test_voice_status_cannot_hide_pending_action_review(self):
        controller = Harness()
        controller.window = Mock()
        controller.handle_event("approval", step("type_text", {"text": "scratch"}))
        controller.window.set_status.reset_mock()
        controller.handle_event("status", "Local live listening…")
        controller.window.set_status.assert_called_once_with("Review the next action")

    def test_spoken_launch_starts_without_run_click_in_record_and_local_live_modes(self):
        for provider, live in (("local", False), ("cloud", False), ("realtime", False), ("local", True)):
            with self.subTest(provider=provider, live=live):
                controller = Harness(voice_provider=provider)
                controller.running = False
                controller.live = live
                controller.window = Mock()
                controller.desktop.execute = Mock(return_value={"ok": True, "verified": True, "hwnd": 42})
                controller.start_background = lambda fn, *args: fn(*args)
                with patch("buddy.controller.Planner") as planner:
                    controller.handle_event("transcript", voice_event("Can you open Chrome for me please?",
                                          source="local_live" if live else "recording"))
                planner.return_value.next_step.assert_not_called()
                self.assertEqual(controller.desktop.execute.call_count, 1)
                self.assertEqual(controller.desktop.execute.call_args.args[0]["args"], {"app": "chrome"})
                self.assertIn(("finished", "Complete"), controller.events)
                self.assertFalse(controller.approval_shown.is_set())
                controller.window.set_transcript.assert_called_once_with("Can you open Chrome for me please?")

    def test_realtime_live_transcript_does_not_duplicate_submitted_task(self):
        controller = Harness(voice_provider="realtime")
        controller.running = False
        controller.live = True
        controller.window = Mock()
        controller.desktop.execute = Mock(return_value={"ok": True, "verified": True, "hwnd": 42})
        controller.start_background = lambda fn, *args: fn(*args)
        with patch("buddy.controller.Planner"):
            controller.handle_event("transcript", voice_event("Open Chrome", source="realtime"))
            controller.desktop.execute.assert_not_called()
            controller.handle_event("task", voice_event("Open Chrome", source="realtime"))
            controller.handle_event("transcript", voice_event("Open Chrome", source="realtime"))
        self.assertEqual(controller.desktop.execute.call_count, 1)
        controller.window.set_transcript.assert_not_called()

    def test_spoken_submission_still_honors_action_permissions(self):
        for always_ask in (False, True):
            with self.subTest(always_ask=always_ask):
                controller = Harness() if always_ask else Harness(allowed_basic_tasks=[])
                if always_ask:
                    controller.settings.preview_actions = True
                controller.running = False
                controller.window = Mock()
                controller.start_background = lambda fn, *args: fn(*args)
                controller.on_event = lambda kind, payload: controller.approve(False) if kind == "approval" else None
                with patch("buddy.controller.Planner"):
                    controller.handle_event("transcript", voice_event("Open Chrome"))
                self.assertTrue(controller.approval_shown.is_set())
                self.assertEqual(controller.desktop.executed, [])
                self.assertIn(("finished", "Action declined"), controller.events)

    def test_busy_voice_command_does_not_overwrite_or_replace_running_task(self):
        controller = Harness()
        controller.window = Mock()
        controller.start_background = Mock()
        controller.handle_event("transcript", voice_event("Open Chrome"))
        controller.start_background.assert_not_called()
        controller.window.set_transcript.assert_not_called()
        self.assertTrue(controller.running)
        self.assertEqual(controller.last_task, "Test scratch application")
        self.assertTrue(any(kind == "event" and "already running" in payload
                            for kind, payload in controller.events))

    def test_spoken_stop_pause_and_empty_input_do_not_start_tasks(self):
        for text, method in (("Stop Buddy!", "stop"), ("pause", "pause"), ("  ", None)):
            with self.subTest(text=text):
                controller = Harness()
                controller.window = Mock()
                controller.run_task = Mock()
                controller.pause = Mock()
                controller.stop = Mock()
                controller.handle_event("transcript", voice_event(text))
                controller.run_task.assert_not_called()
                if method:
                    getattr(controller, method).assert_called_once_with()

    def test_shutdown_rejects_new_voice_task(self):
        controller = Harness()
        controller.running = False
        controller.closing.set()
        controller.window = Mock()
        controller.start_background = Mock()
        controller.handle_event("transcript", voice_event("Open Chrome"))
        controller.start_background.assert_not_called()
        self.assertFalse(controller.running)

    def test_queued_voice_command_cannot_restart_after_stop_or_mode_change(self):
        for kind, source in (("transcript", "recording"), ("transcript", "local_live"),
                             ("task", "realtime")):
            with self.subTest(kind=kind, source=source):
                controller = Harness()
                controller.running = False
                controller.window = Mock()
                controller.start_background = Mock()
                queued = voice_event("Open Chrome", source=source, epoch=0)
                controller.voice.event_epoch = 1  # Stop invalidated the emitting session.
                controller.handle_event(kind, queued)
                controller.start_background.assert_not_called()
                controller.window.set_transcript.assert_not_called()
                self.assertFalse(controller.running)

    def test_realtime_transcript_stays_display_only_after_live_flag_changes(self):
        controller = Harness(voice_provider="local")
        controller.running = False
        controller.live = False
        controller.window = Mock()
        controller.start_background = Mock()
        controller.handle_event("transcript", voice_event("Open Chrome", source="realtime"))
        controller.start_background.assert_not_called()
        controller.window.set_transcript.assert_not_called()

    def test_voice_events_require_session_provenance(self):
        for payload in ("Open Chrome", {}, voice_event("Open Chrome", epoch=True),
                        voice_event("Open Chrome", source="unknown"), voice_event(42)):
            with self.subTest(payload=payload):
                controller = Harness()
                controller.running = False
                controller.window = Mock()
                controller.start_background = Mock()
                controller.handle_event("transcript", payload)
                controller.start_background.assert_not_called()

    def test_rejected_live_start_clears_optimistic_ui_state(self):
        for provider, method in [("local", "start_local_live"), ("realtime", "start_realtime")]:
            with self.subTest(provider=provider):
                controller = Harness(voice_provider=provider)
                controller.window = Mock()
                setattr(controller.voice, method, Mock(return_value=False))
                controller.set_live(True)
                self.assertFalse(controller.live)
                self.assertEqual(controller.window.set_realtime.call_args.args, (False,))

    def test_explicit_key_removal_retries_unreadable_empty_credential(self):
        controller = Harness()
        controller.settings.api_key = ""
        controller.settings.credential_error = "Saved credential could not be decoded"
        controller.window = Mock()
        controller.window.settings = replace(controller.settings)
        with patch.object(Settings, "save") as save:
            controller.clear_api_key()
        save.assert_called_once_with(persist_api_key=True)
        self.assertFalse(controller.key_save_pending)

    def test_verified_literal_chrome_launch_works_without_a_planner(self):
        controller = Harness()
        controller.settings.max_steps = 1
        controller.desktop.execute = Mock(return_value={"ok": True, "verified": True, "hwnd": 42})
        with patch("buddy.controller.Planner") as planner:
            controller.task_loop("Open a Chrome window", controller.settings)
        planner.return_value.next_step.assert_not_called()
        self.assertEqual(controller.desktop.execute.call_args.args[0]["args"], {"app": "chrome"})
        self.assertIn(("finished", "Complete"), controller.events)
        self.assertFalse(controller.approval_shown.is_set())

    def test_interrupted_observation_refreshes_without_model_after_takeover(self):
        controller = Harness()
        original = controller.desktop.observe
        calls = []
        def observe(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                controller.on_physical_input()
                controller.resume()
                raise PausedError("Worker observation interrupted")
            return original(**kwargs)
        controller.desktop.observe = observe
        controller.desktop.execute = Mock(return_value={"ok": True, "verified": True, "hwnd": 42})
        with patch("buddy.controller.Planner") as planner:
            controller.task_loop("Open Chrome", controller.settings)
        planner.return_value.next_step.assert_not_called()
        self.assertEqual(len(calls), 2)
        self.assertIn(("finished", "Complete"), controller.events)

    def test_prelaunch_pause_retries_fixed_action_after_resume_without_model(self):
        controller = Harness()
        controller.desktop.execute = Mock(side_effect=[
            {"ok": False, "paused": True, "executed": False},
            {"ok": True, "verified": True, "hwnd": 42}])
        def resume_at_record(kind, payload):
            if kind == "event" and '"paused": true' in str(payload):
                controller.resume()
        controller.on_event = resume_at_record
        with patch("buddy.controller.Planner") as planner:
            controller.task_loop("Open Chrome", controller.settings)
        planner.return_value.next_step.assert_not_called()
        self.assertEqual(controller.desktop.execute.call_count, 2)
        self.assertIn(("finished", "Complete"), controller.events)

    def test_interrupted_launch_with_unknown_effects_never_replays_or_calls_model(self):
        controller = Harness()
        controller.desktop.execute = Mock(return_value={"ok": False, "paused": True, "executed": None})
        with patch("buddy.controller.Planner") as planner:
            controller.task_loop("Open Chrome", controller.settings)
        planner.return_value.next_step.assert_not_called()
        controller.desktop.execute.assert_called_once()
        self.assertIn(("finished", "Needs attention"), controller.events)

    def test_unknown_effects_stop_general_task_before_planner_can_repeat_action(self):
        controller = Harness()
        controller.wait_approval = Mock(return_value=True)
        controller.desktop.execute = Mock(return_value={"ok": False, "verified": False,
            "executed": None, "error": "Worker timed out while sending text"})
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.return_value = step("press_key", {"keys": ["tab"]})
            controller.task_loop("Move to the next field", controller.settings)
        planner.return_value.next_step.assert_called_once()
        controller.desktop.execute.assert_called_once()
        self.assertIn(("finished", "Needs attention"), controller.events)

    def test_stop_during_verified_launch_does_not_report_task_complete(self):
        controller = Harness()
        def stopped_launch(_step):
            controller.cancel.set()
            return {"ok": True, "verified": True, "hwnd": 42}
        controller.desktop.execute = Mock(side_effect=stopped_launch)
        with patch("buddy.controller.Planner") as planner:
            controller.task_loop("Open Chrome", controller.settings)
        planner.return_value.next_step.assert_not_called()
        self.assertIn(("finished", "Stopped"), controller.events)
        self.assertNotIn(("finished", "Complete"), controller.events)
        self.assertTrue(controller.last_history[0]["result"]["verified"])

    def test_literal_launch_observation_skips_controls_and_screenshots_in_every_provider(self):
        for provider in ("local", "cloud", "hybrid"):
            with self.subTest(provider=provider):
                controller = Harness(planner_provider=provider, share_screenshots=True)
                controller.desktop.observe = Mock(wraps=controller.desktop.observe)
                controller.desktop.execute = Mock(return_value={"ok": True, "verified": True, "hwnd": 42})
                with patch("buddy.controller.Planner") as planner:
                    controller.task_loop("Open a Chrome window", controller.settings)
                controller.desktop.observe.assert_called_once_with(include_screenshot=False, include_controls=False)
                planner.return_value.next_step.assert_not_called()
                self.assertIn(("finished", "Complete"), controller.events)

    def test_general_planning_keeps_controls_and_provider_screenshot_policy(self):
        for provider, share, capture in (("local", False, True), ("cloud", False, False),
                                          ("cloud", True, True), ("hybrid", False, True)):
            with self.subTest(provider=provider, share_screenshots=share):
                controller = Harness(planner_provider=provider, share_screenshots=share)
                controller.desktop.observe = Mock(wraps=controller.desktop.observe)
                with patch("buddy.controller.Planner") as planner:
                    planner.return_value.next_step.return_value = step("ask_user", reply="Which document?")
                    controller.task_loop("Find my document", controller.settings)
                controller.desktop.observe.assert_called_once()
                options = controller.desktop.observe.call_args.kwargs
                self.assertEqual(options["include_screenshot"], capture)
                self.assertTrue(options.get("include_controls", True))
                planner.return_value.next_step.assert_called_once()
                self.assertIn(("finished", "Waiting for your instruction"), controller.events)

    def test_unverified_literal_launch_refreshes_full_observation_for_planner(self):
        controller = Harness(planner_provider="local")
        controller.desktop.observe = Mock(wraps=controller.desktop.observe)
        controller.desktop.execute = Mock(return_value={"ok": True, "app": "notepad"})
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.return_value = step("ask_user", reply="Did Notepad open?")
            controller.task_loop("Open Notepad", controller.settings)
        self.assertEqual(controller.desktop.observe.call_count, 2)
        initial, later = controller.desktop.observe.call_args_list
        self.assertEqual(initial.kwargs, {"include_screenshot": False, "include_controls": False})
        self.assertTrue(later.kwargs["include_screenshot"])
        self.assertTrue(later.kwargs.get("include_controls", True))
        planner.return_value.next_step.assert_called_once()

    def test_failed_literal_launch_does_not_attempt_store_or_cloud_repair(self):
        controller = Harness(planner_provider="hybrid")
        controller.desktop.execute = Mock(return_value={"ok": False, "error": "Chrome is not installed"})
        with patch("buddy.controller.Planner") as planner:
            controller.task_loop("Open Chrome", controller.settings)
        planner.return_value.next_step.assert_not_called()
        self.assertEqual(controller.desktop.execute.call_count, 1)
        self.assertIn(("finished", "Needs attention"), controller.events)
        self.assertFalse(controller.approval_shown.is_set())

    def test_realtime_failure_report_contains_reason_and_redacts_key(self):
        controller = Harness(voice_provider="realtime")
        controller.settings.speak_replies = True
        controller.voice.report_task_result = Mock()
        controller.desktop.execute = Mock(return_value={"ok": False,
                                         "error": "Launch blocked: " + controller.settings.api_key})
        with patch("buddy.controller.Planner"):
            controller.task_loop("Open the Chrome browser again.", controller.settings)
        report = controller.voice.report_task_result.call_args.args[0]
        self.assertIn("Needs attention", report)
        self.assertIn("Reason: The built-in app launch failed: Launch blocked:", report)
        self.assertIn("[API key]", report)
        self.assertNotIn(controller.settings.api_key, report)

    def test_conversational_chrome_launch_never_calls_model_in_any_provider(self):
        for provider in ("local", "cloud", "hybrid"):
            with self.subTest(provider=provider):
                controller = Harness(planner_provider=provider)
                controller.settings.max_steps = 1
                controller.desktop.execute = Mock(return_value={"ok": True, "verified": True, "hwnd": 42})
                with patch("buddy.controller.Planner") as planner:
                    controller.task_loop("Can you open Chrome for me please?", controller.settings)
                planner.return_value.next_step.assert_not_called()
                self.assertEqual(controller.desktop.execute.call_count, 1)
                self.assertEqual(controller.desktop.execute.call_args.args[0]["args"], {"app": "chrome"})
                self.assertIn(("finished", "Complete"), controller.events)

    def test_fallback_verification_of_another_app_does_not_complete_literal_target(self):
        controller = Harness()
        controller.desktop.execute = Mock(side_effect=[{"ok": True}, {"ok": True, "verified": True, "app": "calculator"}])
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.side_effect = [step("open_app", {"app": "calculator"}),
                                                         step("ask_user", reply="Notepad wasn't verified.")]
            controller.task_loop("Open Notepad", controller.settings)
        self.assertEqual(planner.return_value.next_step.call_count, 2)
        self.assertNotIn(("finished", "Complete"), controller.events)
        self.assertIn(("finished", "Waiting for your instruction"), controller.events)

    def test_failed_action_cannot_be_declared_complete(self):
        controller = Harness()
        controller.desktop.execute = Mock(return_value={"ok": False, "error": "Rejected by Windows"})
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.side_effect = [step("open_app", {"app": "notepad"}), step("done", reply="Opened!")]
            controller.task_loop("Do the scratch task", controller.settings)
        self.assertNotIn(("assistant", "Opened!"), controller.events)
        self.assertIn(("finished", "Needs attention"), controller.events)

    def test_disabled_basic_permission_still_requests_approval(self):
        controller = Harness(allowed_basic_tasks=[])
        controller.on_event = lambda kind, payload: controller.approve(False) if kind == "approval" else None
        with patch("buddy.controller.Planner"):
            controller.task_loop("Open Chrome", controller.settings)
        self.assertTrue(controller.approval_shown.is_set())
        self.assertEqual(controller.desktop.executed, [])
        self.assertIn(("finished", "Action declined"), controller.events)

    def test_key_edits_debounce_and_flush_latest_value(self):
        controller = Harness()
        controller.window = Mock()
        with patch.object(Settings, "save") as save:
            first = replace(controller.settings, api_key="first-synthetic-key")
            controller.change_settings(first)
            last = replace(first, api_key="latest-synthetic-key")
            controller.window.settings = replace(last)
            controller.change_settings(last)
            self.assertEqual(controller.key_save_timer.start.call_count, 2)
            self.assertTrue(controller.key_save_pending)
            self.assertEqual(save.call_args_list, [unittest.mock.call(), unittest.mock.call()])
            self.assertTrue(controller.flush_api_key())
            save.assert_called_with(persist_api_key=True)
            self.assertEqual(controller.settings.api_key, "latest-synthetic-key")
            self.assertFalse(controller.key_save_pending)
            self.assertTrue(controller.flush_api_key())
            self.assertEqual(save.call_count, 3)

    def test_unrelated_setting_edit_never_writes_the_vault(self):
        controller = Harness()
        controller.window = Mock()
        with patch.object(Settings, "save") as save:
            controller.change_settings(replace(controller.settings, max_steps=10))
            self.assertTrue(controller.flush_api_key())
        save.assert_called_once_with()
        controller.key_save_timer.start.assert_not_called()

    def test_secure_save_failure_stays_pending_and_redacts_the_key(self):
        controller = Harness()
        controller.window = Mock()
        controller.key_save_pending = True
        with patch.object(Settings, "save", side_effect=RuntimeError(controller.settings.api_key + " rejected")):
            self.assertFalse(controller.flush_api_key())
        self.assertTrue(controller.key_save_pending)
        message = controller.window.set_key_storage_state.call_args.args[1]
        self.assertNotIn(controller.settings.api_key, message)
        self.assertIn("[API key]", message)

    def test_clear_syncs_environment_policy_to_ui_copies(self):
        controller = Harness()
        controller.window = Mock()
        controller.settings = replace(controller.settings, api_key="")
        controller.window.settings = replace(controller.settings)
        controller.key_save_pending = True
        def persist(settings, *, persist_api_key=False):
            if persist_api_key:
                settings.use_environment_api_key = False
                settings.api_key_source = "none"
        with patch.object(Settings, "save", autospec=True, side_effect=persist):
            self.assertTrue(controller.flush_api_key())
            self.assertFalse(controller.window.settings.use_environment_api_key)
            # Even a stale UI object cannot undo a successful clear.
            stale = replace(controller.window.settings, use_environment_api_key=True, max_steps=10)
            controller.change_settings(stale)
            self.assertFalse(controller.settings.use_environment_api_key)
            self.assertFalse(controller.key_save_pending)

    def test_shutdown_flushes_pending_key_before_releasing_services(self):
        controller = Harness()
        controller.window = Mock()
        controller.window.settings = replace(controller.settings)
        controller.voice.close = Mock()
        controller.monitor = Mock()
        controller.key_save_pending = True
        with patch.object(Settings, "save") as save, patch("buddy.runtime.shutdown") as stop:
            controller.shutdown()
        save.assert_called_once_with(persist_api_key=True)
        stop.assert_called_once_with()
        self.assertTrue(controller.closing.is_set())
        controller.inactivity_timer.stop.assert_called_once_with()

    def test_key_test_uses_snapshot_and_ignores_stale_credential(self):
        controller = Harness()
        controller.window = Mock()
        controller.window.api_key_input.text.return_value = "new-key"
        calls = []
        controller.start_background = lambda fn, *args: calls.append((fn, args))
        controller.test_api("old-key")
        controller.window.set_api_test_state.assert_called_once_with("pending", "Checking credentials and selected model listings…")
        with patch("buddy.controller.test_openai_key", return_value={"state": "success", "message": "Accepted"}) as check:
            calls[0][0]()
        check.assert_called_once_with("old-key", [controller.settings.cloud_model,
                                                controller.settings.transcription_model, controller.settings.realtime_model])
        controller.handle_event(*controller.events[-1])
        self.assertEqual(controller.window.set_api_test_state.call_count, 1)
        controller.window.api_key_input.text.return_value = "old-key"
        controller.api_test_generation += 1
        controller.handle_event(*controller.events[-1])
        self.assertEqual(controller.window.set_api_test_state.call_count, 1)

    def test_key_test_displays_matching_result(self):
        controller = Harness()
        controller.window = Mock()
        controller.window.api_key_input.text.return_value = "test-key"
        controller.api_test_generation = 2
        controller.handle_event("api_test", {"key": "test-key", "generation": 2,
                                             "models": [controller.settings.cloud_model, controller.settings.transcription_model, controller.settings.realtime_model],
                                             "result": {"state": "error", "message": "Authentication failed"}})
        controller.window.set_api_test_state.assert_called_once_with("error", "Authentication failed")

    def test_key_result_does_not_apply_to_new_model_selection(self):
        controller = Harness()
        controller.window = Mock()
        controller.window.api_key_input.text.return_value = "test-key"
        controller.api_test_generation = 2
        controller.handle_event("api_test", {"key": "test-key", "generation": 2,
                                             "models": ["old-model", controller.settings.transcription_model, controller.settings.realtime_model],
                                             "result": {"state": "success", "message": "Selected models listed"}})
        controller.window.set_api_test_state.assert_not_called()

    def test_failed_record_start_does_not_mark_ui_recording(self):
        controller = Harness()
        controller.voice.start_recording = Mock(return_value=False)
        controller.window = Mock()
        controller.record(True)
        controller.window.set_recording.assert_called_once_with(False)

    def test_successful_record_start_marks_ui_recording(self):
        controller = Harness()
        controller.voice.start_recording = Mock(return_value=True)
        controller.window = Mock()
        controller.record(True)
        controller.window.set_recording.assert_called_once_with(True)

    def test_download_failure_shows_error_and_releases_lock(self):
        controller = Harness()
        controller.start_background = lambda fn, *args: fn(*args)
        with patch("buddy.controller.OllamaClient") as client:
            client.return_value.pull_model.side_effect = ModelError("Truncated stream")
            controller.download_model("qwen3.5:4b")
        downloads = [payload for kind, payload in controller.events if kind == "download"]
        self.assertEqual([item["state"] for item in downloads], ["downloading", "error"])
        self.assertEqual(controller.active_downloads, {})
        controller.refresh_models.assert_called_once_with()

    def test_duplicate_downloads_blocked_but_speech_can_download_independently(self):
        controller = Harness()
        calls = []
        controller.start_background = lambda fn, *args: calls.append(fn)
        controller.download_model("qwen3.5:4b")
        controller.download_model("qwen3.5:9b")
        controller.download_whisper("tiny.en")
        self.assertEqual(len(calls), 2)
        self.assertEqual(controller.active_downloads, {"planner": "qwen3.5:4b", "speech": "tiny.en"})

    def test_refresh_checks_both_catalogs_without_downloading(self):
        controller = Harness()
        controller.voice.local_models = Mock(return_value=[{"name": "tiny.en", "installed": True}])
        controller.start_background = lambda fn, *args: fn(*args)
        with patch("buddy.controller.OllamaClient") as client:
            client.return_value.list_model_details.return_value = [{"name": "custom:tag", "installed": True}]
            Controller.refresh_models(controller)
            client.return_value.pull_model.assert_not_called()
        self.assertIn(("speech_models", [{"name": "tiny.en", "installed": True}]), controller.events)
        self.assertIn(("models", [{"name": "custom:tag", "installed": True}]), controller.events)
        self.assertFalse(controller.refreshing_models)

    def test_refresh_failure_keeps_runtime_error_visible(self):
        controller = Harness()
        controller.voice.local_models = lambda: []
        controller.start_background = lambda fn, *args: fn(*args)
        with patch("buddy.controller.OllamaClient") as client:
            client.return_value.list_model_details.side_effect = ModelError("Port occupied")
            Controller.refresh_models(controller)
        downloads = [payload for kind, payload in controller.events if kind == "download"]
        self.assertEqual(downloads[-1]["state"], "error")
        self.assertIn("Port occupied", downloads[-1]["status"])

    def test_shutdown_prevents_new_background_requests(self):
        controller = Harness()
        controller.closing.set()
        controller.start_background = Mock()
        Controller.refresh_models(controller)
        controller.download_model("qwen3.5:4b")
        controller.test_api("test-key")
        controller.start_background.assert_not_called()

    def test_microphone_failure_does_not_prevent_input_monitor_start(self):
        controller = Harness()
        controller.voice.devices = Mock(side_effect=RuntimeError("No audio device"))
        controller.monitor = Mock(error=None)
        controller.initialize()
        controller.monitor.start.assert_called_once()
        self.assertTrue(any("Microphone enumeration unavailable" in str(payload) for kind, payload in controller.events))

    def test_realtime_receives_actual_completion_reply(self):
        controller = Harness(voice_provider="realtime")
        controller.settings.speak_replies = True
        controller.voice.report_task_result = Mock()
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.return_value = step("done", reply="Inserted the requested text.")
            controller.task_loop("Scratch task", controller.settings)
        controller.voice.report_task_result.assert_called_once_with("Inserted the requested text.")

    def test_realtime_failure_outcome_does_not_announce_completion(self):
        controller = Harness(voice_provider="realtime")
        controller.settings.speak_replies = True
        controller.voice.report_task_result = Mock()
        with patch("buddy.controller.Planner") as planner:
            planner.return_value.next_step.side_effect = ModelError("Local runtime unavailable")
            controller.task_loop("Scratch task", controller.settings)
        announcement = controller.voice.report_task_result.call_args.args[0]
        self.assertIn("Needs attention", announcement)
        self.assertIn("Do not assume", announcement)

    def test_failed_input_monitor_does_not_claim_protection_enabled(self):
        controller = Harness()
        controller.voice.devices = lambda: []
        controller.monitor = SimpleNamespace(start=Mock(), error="Hook installation denied")
        controller.initialize()
        controller.monitor.start.assert_called_once_with()
        messages = [str(payload).lower() for kind, payload in controller.events if kind == "event"]
        self.assertTrue(any("unavailable" in message for message in messages))
        self.assertFalse(any("monitoring enabled" in message for message in messages))

    def run_thread(self, controller, next_step):
        planner = SimpleNamespace(next_step=next_step)
        patcher = patch("buddy.controller.Planner", return_value=planner)
        patcher.start()
        self.addCleanup(patcher.stop)
        thread = threading.Thread(target=controller.task_loop,
                                  args=(controller.last_task, controller.settings), daemon=True)
        thread.start()
        self.addCleanup(controller.stop)
        self.addCleanup(lambda: thread.join(2))
        return thread

    def test_stop_during_planning_prevents_execution(self):
        controller = Harness()
        entered, release = threading.Event(), threading.Event()

        def plan(*args, **kwargs):
            entered.set()
            release.wait(2)
            return step("type_text", {"text": "Scratch only"})

        thread = self.run_thread(controller, plan)
        self.assertTrue(entered.wait(2))
        controller.stop()
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(controller.desktop.executed, [])
        self.assertIn(("finished", "Stopped"), controller.events)

    def test_stop_cancels_pending_action_approval(self):
        controller = Harness()
        controller.settings.preview_actions = True
        thread = self.run_thread(controller, lambda *args, **kwargs: step("type_text", {"text": "Scratch"}))
        self.assertTrue(controller.approval_shown.wait(2))
        controller.stop()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(controller.desktop.executed, [])
        self.assertIn(("finished", "Stopped"), controller.events)

    def test_takeover_discards_planned_action_and_observes_again(self):
        controller = Harness()
        entered, release = threading.Event(), threading.Event()
        calls = []

        def plan(task, observation, history, **kwargs):
            calls.append(observation["revision"])
            if len(calls) == 1:
                entered.set()
                release.wait(2)
                return step("type_text", {"text": "Stale text"})
            return step("done", reply="Fresh complete")

        thread = self.run_thread(controller, plan)
        self.assertTrue(entered.wait(2))
        controller.on_physical_input()
        release.set()
        self.assertFalse(controller.finished.wait(0.1))
        controller.resume()
        thread.join(2)
        self.assertEqual(calls, [1, 2])
        self.assertEqual(controller.desktop.executed, [])
        self.assertIn(("assistant", "Fresh complete"), controller.events)

    def test_takeover_discards_stale_completion(self):
        controller = Harness()
        entered, release = threading.Event(), threading.Event()
        calls = []

        def plan(task, observation, history, **kwargs):
            calls.append(observation["revision"])
            if len(calls) == 1:
                entered.set()
                release.wait(2)
                return step("done", reply="Stale complete")
            return step("done", reply="Fresh complete")

        thread = self.run_thread(controller, plan)
        self.assertTrue(entered.wait(2))
        controller.on_physical_input()
        release.set()
        finished_before_resume = controller.finished.wait(0.1)
        controller.resume()
        thread.join(2)
        self.assertFalse(finished_before_resume)
        self.assertNotIn(("assistant", "Stale complete"), controller.events)
        self.assertIn(("assistant", "Fresh complete"), controller.events)
        self.assertEqual(calls, [1, 2])

    def test_hybrid_fallback_decline_never_calls_cloud(self):
        controller = Harness(planner_provider="hybrid")
        calls = []

        def plan(*args, provider_override=None, **kwargs):
            calls.append(provider_override)
            raise ModelError("Local model unavailable")

        thread = self.run_thread(controller, plan)
        self.assertTrue(controller.approval_shown.wait(2))
        controller.approve(False)
        thread.join(2)
        self.assertEqual(calls, ["local"])
        self.assertEqual(controller.desktop.executed, [])
        self.assertIn(("finished", "Cloud fallback declined"), controller.events)

    def test_local_mode_never_implicitly_falls_back(self):
        controller = Harness(planner_provider="local")
        calls = []

        def plan(*args, provider_override=None, **kwargs):
            calls.append(provider_override)
            raise ModelError("Local model unavailable")

        thread = self.run_thread(controller, plan)
        thread.join(2)
        self.assertEqual(calls, ["local"])
        self.assertFalse(controller.approval_shown.is_set())
        self.assertIn(("finished", "Needs attention"), controller.events)

    def test_stop_cancels_pending_cloud_approval(self):
        controller = Harness(planner_provider="hybrid")
        calls = []

        def plan(*args, provider_override=None, **kwargs):
            calls.append(provider_override)
            raise ModelError("Local model unavailable")

        thread = self.run_thread(controller, plan)
        self.assertTrue(controller.approval_shown.wait(2))
        controller.stop()
        thread.join(2)
        self.assertEqual(calls, ["local"])
        self.assertIn(("finished", "Stopped"), controller.events)

    def test_cloud_fallback_after_takeover_uses_fresh_observation(self):
        controller = Harness(planner_provider="hybrid")
        calls = []

        def plan(task, observation, history, provider_override=None):
            calls.append((provider_override, observation["revision"]))
            if provider_override == "local":
                raise ModelError("Local model unavailable")
            return step("done", reply="Cloud complete")

        approvals = []

        def events(kind, payload):
            if kind == "approval":
                approvals.append(payload)
                if len(approvals) > 1:
                    controller.approve(True)

        controller.on_event = events
        thread = self.run_thread(controller, plan)
        self.assertTrue(controller.approval_shown.wait(2))
        controller.on_physical_input()
        controller.approve(True)
        thread.join(2)
        self.assertFalse(thread.is_alive())
        cloud_calls = [revision for provider, revision in calls if provider == "cloud"]
        self.assertEqual(cloud_calls, [2])
        self.assertEqual(controller.desktop.executed, [])

    def test_cloud_stop_while_local_planning_does_not_show_new_approval(self):
        controller = Harness(planner_provider="hybrid")
        entered, release = threading.Event(), threading.Event()

        def plan(*args, **kwargs):
            entered.set()
            release.wait(2)
            raise ModelError("Local model unavailable")

        thread = self.run_thread(controller, plan)
        self.assertTrue(entered.wait(2))
        controller.stop()
        release.set()
        thread.join(2)
        self.assertFalse(controller.approval_shown.is_set())
        self.assertIn(("finished", "Stopped"), controller.events)

    def test_consequential_actions_require_approval_with_preview_off(self):
        observation = {"controls": [{"id": "send", "name": "Send message"},
                                    {"id": "edit", "name": "Document editor"}]}
        self.assertTrue(requires_approval(step("click", {"control_id": "send"}), False, observation))
        self.assertTrue(requires_approval(step("click", {"x": 10, "y": 20}), False, observation))
        self.assertTrue(requires_approval(step("press_key", {"keys": ["enter"]}), False, observation))
        self.assertTrue(requires_approval(step("press_key", {"keys": ["ctrl", "s"]}), False, observation))
        self.assertTrue(requires_approval(step("click", {"control_id": "edit"}), False, observation))


class RoutingTests(unittest.TestCase):
    def test_malformed_action_type_is_a_model_error(self):
        for action in ([], {}, 123, None):
            with self.subTest(action=action), self.assertRaises(ModelError):
                parse_step(json.dumps({"action": action, "args": {}}))

    def test_cloud_screenshot_disabled_keeps_pixels_out_of_request(self):
        settings = Settings(planner_provider="cloud", api_key="test-key-not-real", share_screenshots=False)
        response = Mock(ok=True)
        response.json.return_value = {"output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(step("done", reply="Done"))}]}]}
        with patch("buddy.models.requests.post", return_value=response) as post:
            Planner(settings).next_step("Scratch task", {"foreground": {}, "screenshot_base64": "TEST_PIXELS"}, [])
        payload = post.call_args.kwargs["json"]
        self.assertNotIn("TEST_PIXELS", json.dumps(payload))
        self.assertEqual([item["type"] for item in payload["input"][0]["content"]], ["input_text"])
        self.assertFalse(payload["store"])

    def test_remote_ollama_alias_is_rejected_before_chat_context(self):
        show = Mock()
        show.raise_for_status.return_value = None
        show.json.return_value = {"capabilities": ["completion"],
                                  "remote_model": "hosted-model",
                                  "remote_host": "https://ollama.com:443"}
        chat = Mock()
        chat.raise_for_status.return_value = None
        chat.json.return_value = {"message": {"content": json.dumps(step("done", reply="Done"))}}
        with patch.object(OllamaClient, "ensure_running"), patch("buddy.models.requests.post", side_effect=[show, chat]) as post:
            with self.assertRaises(ModelError):
                OllamaClient().chat("my-local-looking-alias", [{"role": "user", "content": "PRIVATE_CONTEXT"}])
        self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
