"""Connect the UI, audio, models, and the platform adapter without blocking Qt."""

from __future__ import annotations

from dataclasses import replace
import json
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .automation import InputMonitor, PausedError
from .config import Settings, data_dir
from .desktop_worker import DesktopWorker
from .intents import literal_launch_step
from .models import ModelError, OllamaClient, Planner, model_catalog, test_openai_key
from .permissions import requires_approval
from .voice import VoiceService, WHISPER_MODELS


_VOICE_SETTINGS = ("voice_provider", "whisper_model", "whisper_device", "transcription_model",
                   "realtime_model", "realtime_voice", "microphone", "language",
                   "speak_replies", "voice_echo_guard", "live_response_instructions", "api_key")

INPUT_IDLE_SECONDS = 5.0


class Controller(QObject):
    event = Signal(str, object)

    def __init__(self, window, settings: Settings, *, desktop=None, start_services=True):
        super().__init__(window)
        self.window = window
        self.settings = settings
        self.desktop = desktop if desktop is not None else DesktopWorker()
        self.voice = VoiceService(settings, self.emit)
        self.monitor = InputMonitor(self.on_physical_input)
        self.cancel = threading.Event()
        self.resume_gate = threading.Event()
        self.resume_gate.set()
        self.approval_gate = threading.Event()
        self.approved = False
        self.approval_pending = False
        self.running = False
        self.live = False
        self.last_task = ""
        self.last_history: list[dict] = []
        self.input_generation = 0
        self.pause_reason = None
        self.last_physical_input = 0.0
        self.executing_action = False
        self.state_lock = threading.Lock()
        self.closing = threading.Event()
        self.active_downloads: dict[str, str] = {}
        self.installed_models: list[dict] = []
        self.refreshing_models = False
        self.models_refresh_pending = False
        self.api_test_generation = 0
        self.key_save_pending = False
        self.key_save_timer = QTimer(self)
        self.key_save_timer.setSingleShot(True)
        self.key_save_timer.setInterval(400)
        self.key_save_timer.timeout.connect(self.flush_api_key)
        # Native input hooks run on another thread. Only this GUI-thread timer
        # touches Qt; callbacks update the monotonic timestamp under the lock.
        self.inactivity_timer = QTimer(self)
        self.inactivity_timer.setInterval(250)
        self.inactivity_timer.timeout.connect(self.check_input_idle)
        self.inactivity_timer.start()
        self.workflows = self.load_workflows()
        self.event.connect(self.handle_event)
        window.run_requested.connect(self.run_task)
        window.recording_requested.connect(self.record)
        window.settings_changed.connect(self.change_settings)
        window.models_refresh_requested.connect(self.refresh_models)
        window.model_download_requested.connect(self.download_model)
        window.whisper_download_requested.connect(self.download_whisper)
        window.api_test_requested.connect(self.test_api)
        window.api_key_clear_requested.connect(self.clear_api_key)
        window.workflow_save_requested.connect(self.save_workflow)
        window.workflow_run_requested.connect(self.run_workflow)
        window.pause_requested.connect(self.pause)
        window.resume_requested.connect(self.resume)
        window.stop_requested.connect(self.stop)
        window.approval_requested.connect(self.approve)
        window.realtime_requested.connect(self.set_live)
        window.set_workflows(sorted(self.workflows))
        window.set_model_catalog(model_catalog([], settings.local_model))
        window.set_whisper_models([{"name": name, "installed": False} for name in sorted(WHISPER_MODELS)])
        source = getattr(settings, "api_key_source", "none")
        if source == "credential":
            window.set_key_storage_state("saved", "Saved key loaded from Windows Credential Manager.")
        elif source == "environment":
            window.set_key_storage_state("idle", "Using OPENAI_API_KEY from your environment. Edit this field to save a key.")
        else:
            window.set_key_storage_state("idle", "Enter a key to save it securely for this Windows account.")
        window.append_message("Buddy", "Choose a microphone and voice mode. Spoken commands start automatically; tasks follow your Allowed Tasks settings. Try: Open Notepad. Set up your local model in Settings, or enter an OpenAI API key to test cloud modes.")
        if start_services:
            self.start_background(self.initialize)

    def emit(self, kind: str, payload=None) -> None:
        self.event.emit(kind, payload)

    def start_background(self, fn, *args) -> threading.Thread:
        def wrapped():
            try:
                fn(*args)
            except Exception as exc:
                self.emit("error", str(exc))
        thread = threading.Thread(target=wrapped, daemon=True)
        thread.start()
        return thread

    def initialize(self):
        if getattr(self.settings, "credential_error", ""):
            self.emit("key_storage", {"state": "error", "message": self.settings.credential_error})
        try:
            self.emit("devices", self.voice.devices())
        except Exception as exc:
            self.emit("event", "Microphone enumeration unavailable: " + str(exc) + ". Typed tasks are still available.")
        try:
            self.monitor.start()
            if self.monitor.error:
                self.emit("event", "Input monitor unavailable: " + str(self.monitor.error))
            else:
                self.emit("event", "Physical-input monitoring enabled. Desktop actions yield when you take over.")
        except Exception as exc:
            self.emit("event", "Input monitor unavailable: " + str(exc))
        self.refresh_models()
        # No model downloads, microphone capture, or paid requests on launch.

    @Slot(str, object)
    def handle_event(self, kind, payload):
        if kind in {"transcript", "task"}:
            # Voice workers emit from another thread; Stop or a mode change
            # may invalidate an event already queued for this GUI slot.
            if self.closing.is_set() or not isinstance(payload, dict):
                return
            text, source, epoch = payload.get("text"), payload.get("source"), payload.get("epoch")
            if (not isinstance(text, str) or source not in {"recording", "local_live", "realtime"}
                    or type(epoch) is not int or epoch != self.voice.event_epoch
                    or (kind == "task" and source != "realtime")):
                return
            payload = text
        if kind == "transcript":
            text = str(payload).strip()
            if not text:
                return
            self.window.append_message("Transcript", text)
            if source == "realtime":
                return  # submit_task is the sole cloud-live execution channel.
            if text.lower().strip(".! ") in {"stop", "stop buddy", "cancel", "pause", "pause buddy"}:
                self.pause() if "pause" in text.lower() else self.stop()
            else:
                # Speech is already a submitted command. Only typed drafts
                # need the Run button; action permissions still apply below.
                if not self.running:
                    self.window.set_transcript(text)
                self.run_task(text)
            self.window.set_recording(False)
        elif kind == "task":
            task = str(payload).strip()
            if task.lower().strip(".! ") in {"stop", "stop buddy", "cancel"}:
                self.stop()
            elif task.lower().strip(".! ") in {"pause", "pause buddy"}:
                self.pause()
            else:
                self.run_task(task)
        elif kind == "assistant":
            self.window.append_message("Buddy", str(payload))
        elif kind == "status":
            if self.running and not self.resume_gate.is_set():
                self.window.set_status(self.paused_status())
            elif self.running and getattr(self, "approval_pending", False):
                self.window.set_status("Review the next action")
            else:
                self.window.set_status(str(payload))
        elif kind == "error":
            self.window.append_event("Error · " + str(payload))
            self.window.set_status("Needs attention")
            self.window.set_recording(False)
        elif kind == "event":
            self.window.append_event(str(payload))
        elif kind == "level":
            self.window.set_level(float(payload))
        elif kind == "devices":
            self.window.set_devices(payload)
        elif kind == "models":
            self.installed_models = payload
            self.window.set_model_catalog(model_catalog(payload, self.settings.local_model,
                                                        self.active_downloads.get("planner", "")))
        elif kind == "speech_models":
            self.window.set_whisper_models(payload)
        elif kind == "download":
            self.window.set_download_state(payload)
        elif kind == "key_storage":
            self.window.set_key_storage_state(payload["state"], payload["message"])
            if payload["state"] == "error":
                self.window.append_event(payload["message"])
        elif kind == "api_test":
            selection = [self.settings.cloud_model, self.settings.transcription_model, self.settings.realtime_model]
            if payload["generation"] == self.api_test_generation and payload["key"] == self.window.api_key_input.text().strip() and payload["models"] == selection:
                result = payload["result"]
                self.window.set_api_test_state(result["state"], result["message"])
        elif kind == "approval":
            self.approval_pending = True
            self.window.show_approval(payload)
            self.window.set_status("Review the next action")
        elif kind == "clear_approval":
            self.approval_pending = False
            self.window.clear_approval()
        elif kind == "finished":
            self.approval_pending = False
            self.window.set_busy(False)
            self.window.clear_approval()
            self.window.set_status(str(payload))
        elif kind == "realtime":
            self.live = bool(payload)
            self.window.set_realtime(self.live)

    def change_settings(self, settings):
        key_changed = settings.api_key != self.settings.api_key
        # UI updates are copies; retain the result of the last secure save.
        settings.use_environment_api_key = self.settings.use_environment_api_key
        settings.api_key_source = self.settings.api_key_source
        settings.credential_error = self.settings.credential_error
        if any(getattr(self.settings, field) != getattr(settings, field)
               for field in ("cloud_model", "transcription_model", "realtime_model")):
            self.api_test_generation += 1
            self.window.set_api_test_state("idle", "Model selection changed · test this connection")
        voice_changed = any(getattr(self.settings, field, None) != getattr(settings, field, None)
                            for field in _VOICE_SETTINGS)
        if self.live and voice_changed:
            self.voice.stop()
            self.live = False
            self.window.set_realtime(False)
        self.settings = settings
        self.voice.settings = settings
        self.window.set_model_catalog(model_catalog(self.installed_models, settings.local_model,
                                                    self.active_downloads.get("planner", "")))
        try:
            settings.save()
        except OSError as exc:
            self.emit("error", "Could not save settings: " + str(exc))
        if key_changed:
            self.key_save_pending = True
            self.key_save_timer.start()
            self.window.set_key_storage_state("pending", "Saving key securely…" if settings.api_key else "Removing saved key…")

    def clear_api_key(self):
        """The explicit button also repairs an unreadable, already-empty key field."""
        self.settings.api_key = ""
        self.window.settings.api_key = ""
        self.key_save_pending = True
        self.flush_api_key()

    def flush_api_key(self):
        self.key_save_timer.stop()
        if not self.key_save_pending:
            return True
        try:
            self.settings.save(persist_api_key=True)
        except (OSError, RuntimeError) as exc:
            message = str(exc).replace(self.settings.api_key, "[API key]") if self.settings.api_key else str(exc)
            self.window.set_key_storage_state("error", "Could not save the API key securely: " + message)
            self.window.append_event("Could not save the API key securely. Re-enter the key to retry.")
            return False
        self.key_save_pending = False
        if self.window.settings.api_key == self.settings.api_key:
            self.window.settings.use_environment_api_key = self.settings.use_environment_api_key
            self.window.settings.api_key_source = self.settings.api_key_source
            self.window.settings.credential_error = self.settings.credential_error
        self.window.set_key_storage_state("saved" if self.settings.api_key else "cleared",
                                          "API key saved securely · kept across upgrades." if self.settings.api_key
                                          else "Saved API key removed. Enter a key to enable cloud modes.")
        return True

    def refresh_models(self):
        with self.state_lock:
            if self.closing.is_set():
                return
            if self.refreshing_models:
                self.models_refresh_pending = True
                return
            self.refreshing_models = True
        def refresh():
            try:
                self.emit("speech_models", self.voice.local_models())
            except Exception as exc:
                self.emit("event", "Could not check speech models: " + str(exc))
            try:
                if self.closing.is_set():
                    return
                self.emit("download", {"kind": "runtime", "state": "downloading", "status": "Starting bundled local engine…"})
                rows = OllamaClient(self.settings.ollama_url).list_model_details()
                self.emit("models", rows)
                self.emit("download", {"kind": "runtime", "state": "ready", "status": "Bundled local engine ready", "percent": 100})
            except Exception as exc:
                self.emit("download", {"kind": "runtime", "state": "error", "status": str(exc)})
                self.emit("event", "Local engine needs attention: " + str(exc))
            finally:
                with self.state_lock:
                    self.refreshing_models = False
                    repeat = self.models_refresh_pending
                    self.models_refresh_pending = False
                if repeat:
                    self.refresh_models()
        self.start_background(refresh)

    def download_model(self, name):
        name = str(name).strip()
        if not self.begin_download("planner", name):
            return
        def download():
            try:
                OllamaClient(self.settings.ollama_url).pull_model(name, lambda state: self.emit("download", state), self.closing)
            except Exception as exc:
                self.emit("download", {"kind": "planner", "model": name, "state": "error", "status": str(exc)})
            finally:
                self.finish_download("planner")
        self.start_background(download)

    def download_whisper(self, name):
        name = str(name).strip()
        if not self.begin_download("speech", name):
            return
        def download():
            try:
                self.voice.download_model(name, lambda state: self.emit("download", state), cancel=self.closing)
            except Exception as exc:
                self.emit("download", {"kind": "speech", "model": name, "state": "error", "status": str(exc)})
            finally:
                self.finish_download("speech")
        self.start_background(download)

    def begin_download(self, kind, name):
        name = str(name).strip()
        if not name:
            return False
        with self.state_lock:
            if self.closing.is_set() or kind in self.active_downloads:
                return False
            self.active_downloads[kind] = name
        self.emit("download", {"kind": kind, "model": name, "state": "downloading", "status": "Preparing download…"})
        return True

    def finish_download(self, kind):
        with self.state_lock:
            self.active_downloads.pop(kind, None)
        self.refresh_models()

    def test_api(self, key):
        key = str(key).strip()
        if not key or self.closing.is_set():
            return
        self.api_test_generation += 1
        generation = self.api_test_generation
        models = [self.settings.cloud_model, self.settings.transcription_model, self.settings.realtime_model]
        self.window.set_api_test_state("pending", "Checking credentials and selected model listings…")
        def check():
            result = test_openai_key(key, models)
            self.emit("api_test", {"key": key, "generation": generation, "models": models, "result": result})
        self.start_background(check)

    def record(self, active):
        if self.live:
            self.set_live(False)
        try:
            if active:
                self.window.set_recording(bool(self.voice.start_recording()))
            else:
                self.voice.stop_recording()
                self.window.set_recording(False)
        except Exception as exc:
            self.emit("error", str(exc))

    def set_live(self, active):
        if not active:
            self.voice.stop()
            self.live = False
            self.window.set_realtime(False)
            return
        self.live = True
        self.window.set_realtime(True)
        if self.settings.voice_provider == "realtime":
            accepted = self.voice.start_realtime()
        elif self.settings.voice_provider == "local":
            accepted = self.voice.start_local_live()
        else:
            # File transcription is utterance based, not a native live conversation.
            self.live = False
            self.window.set_realtime(False)
            self.emit("status", "Cloud transcription uses Record / Stop. Select OpenAI Realtime for live conversation.")
            return
        if accepted is False:
            self.live = False
            self.window.set_realtime(False)

    def run_task(self, task: str):
        task = task.strip()
        if not task:
            return
        with self.state_lock:
            if self.closing.is_set():
                return
            if self.running:
                self.emit("event", "A task is already running. Stop it before starting another.")
                return
            self.running = True
            self.cancel.clear()
            self.resume_gate.set()
            self.approval_gate.clear()
            self.pause_reason = None
            self.last_physical_input = 0.0
            self.desktop.clear_pause()
        self.last_task = task
        self.last_history = []
        settings = replace(self.settings)
        self.window.append_message("You", task)
        self.window.set_busy(True)
        self.start_background(self.task_loop, task, settings)

    def wait_unpaused(self):
        while not self.cancel.is_set():
            if self.resume_gate.wait(0.1):
                return True
        return False

    def wait_approval(self, step):
        self.approved = False
        self.approval_pending = True
        self.approval_gate.clear()
        self.emit("approval", step)
        while not self.cancel.is_set():
            if self.approval_gate.wait(0.1):
                self.emit("clear_approval")
                self.approval_pending = False
                return self.approved
        self.approval_pending = False
        return False

    def task_loop(self, task, settings):
        planner = Planner(settings)
        provider = "cloud" if settings.planner_provider == "cloud" else "local"
        history = []
        outcome = "Stopped"
        failure_detail = ""
        direct_launch = literal_launch_step(task)
        try:
            for index in range(max(1, min(settings.max_steps, 50))):
                if not self.wait_unpaused():
                    break
                generation = self.input_generation
                self.emit("status", f"Observing desktop · step {index + 1}")
                literal_action = direct_launch is not None and (not history or all(
                    record["result"].get("paused") and record["result"].get("executed") is False
                    for record in history))
                try:
                    observation = self.desktop.observe(
                        include_screenshot=(not literal_action and (provider == "local" or settings.share_screenshots)),
                        include_controls=not literal_action)
                except PausedError:
                    if self.cancel.is_set():
                        break
                    # The interrupted worker has been discarded. Resume from
                    # a fresh observation instead of treating takeover as failure.
                    if generation != self.input_generation or not self.resume_gate.is_set():
                        continue
                    raise
                if self.cancel.is_set():
                    break
                if generation != self.input_generation:
                    self.emit("event", "Desktop changed during planning. Waiting for handoff, then observing again.")
                    continue
                if direct_launch is None:
                    self.emit("status", f"Planning with {settings.local_model if provider == 'local' else settings.cloud_model}…")
                try:
                    if literal_action:
                        step = direct_launch
                        self.emit("event", "Recognized a basic app launch; using the built-in Windows action.")
                    else:
                        step = planner.next_step(task, observation, history, provider_override=provider)
                    if provider == "local" and settings.planner_provider == "hybrid" and step.get("needs_cloud"):
                        raise ModelError(step.get("reply") or "Local model requests stronger reasoning.")
                except ModelError as exc:
                    if self.cancel.is_set():
                        break
                    if generation != self.input_generation:
                        self.emit("event", "Discarded planning error after user takeover; observing again.")
                        continue
                    if provider != "local" or settings.planner_provider != "hybrid":
                        raise
                    if not settings.api_key.strip():
                        raise ModelError(str(exc) + " Hybrid fallback needs an OpenAI API key.") from exc
                    escalation = {"action": "cloud_fallback", "args": {}, "explanation": str(exc) + " Send this task and current desktop context to the cloud model? Screenshots " + ("included." if settings.share_screenshots else "excluded.")}
                    if not self.wait_approval(escalation):
                        outcome = "Stopped" if self.cancel.is_set() else "Cloud fallback declined"
                        break
                    provider = "cloud"
                    if self.cancel.is_set():
                        break
                    if generation != self.input_generation:
                        self.emit("event", "Cloud handoff approved; refreshing desktop after user takeover.")
                        continue
                    step = planner.next_step(task, observation, history, provider_override="cloud")
                if self.cancel.is_set():
                    break
                if generation != self.input_generation:
                    self.emit("event", "Discarded stale model response after user takeover; observing again.")
                    continue
                if step["action"] in {"done", "ask_user"}:
                    last_action = next((item for item in reversed(history)
                                        if item["action"] not in {"read_screen", "wait"}), None)
                    if step["action"] == "done" and last_action and not last_action["result"].get("ok"):
                        raise ModelError("The last action failed; task completion could not be verified.")
                    reply = step.get("reply") or step.get("explanation") or ("Task complete." if step["action"] == "done" else "What would you like me to do next?")
                    self.emit("assistant", reply)
                    if settings.speak_replies:
                        if settings.voice_provider == "realtime":
                            self.voice.report_task_result(reply)
                        else:
                            self.voice.speak(reply)
                    outcome = "Complete" if step["action"] == "done" else "Waiting for your instruction"
                    break
                policy = self.settings
                if requires_approval(step, policy.preview_actions, observation, policy.allowed_basic_tasks):
                    if not self.wait_approval(step):
                        outcome = "Stopped" if self.cancel.is_set() else "Action declined"
                        break
                if not self.wait_unpaused() or self.cancel.is_set():
                    break
                if generation != self.input_generation:
                    self.emit("event", "Discarded the previous action after user takeover; replanning from the current desktop.")
                    continue
                with self.state_lock:
                    stale = (generation != self.input_generation or not self.resume_gate.is_set()
                             or self.cancel.is_set() or self.closing.is_set())
                    if not stale:
                        self.executing_action = True
                if stale:
                    if self.cancel.is_set():
                        break
                    self.emit("event", "Desktop changed before execution; waiting to observe again.")
                    continue
                try:
                    if self.cancel.is_set():
                        break
                    result = self.desktop.execute(step)
                    if result.get("paused"):
                        # Acknowledge the stopped native call before the GUI
                        # timer may clear its pause flag and wake this task.
                        self._pause(manual=False)
                finally:
                    with self.state_lock:
                        self.executing_action = False
                record = {"step": index + 1, "action": step["action"], "args": step.get("args", {}), "result": result}
                history.append(record)
                self.last_history = history[:]
                self.emit("event", f"{index + 1:02d} · {step['action']} · " + json.dumps(result, ensure_ascii=False, default=str))
                if self.cancel.is_set():
                    break
                if not result.get("ok") and "executed" in result and result["executed"] is None:
                    raise ModelError("The desktop action was interrupted and its effects could not be verified. "
                                     + str(result.get("error", "Check the desktop before trying again.")))
                if literal_action and result.get("paused") and result.get("executed") is not False:
                    raise ModelError("The app launch was interrupted and its effects could not be verified. Check the desktop before trying again.")
                if literal_action and not result.get("ok", False) and not result.get("paused"):
                    raise ModelError("The built-in app launch failed: " + str(result.get("error", "No application window was verified.")))
                if literal_action and result.get("ok") and result.get("verified"):
                    reply = f"Opened {direct_launch['args']['app']}; a new application window was verified."
                    self.emit("assistant", reply)
                    if settings.speak_replies:
                        if settings.voice_provider == "realtime":
                            self.voice.report_task_result(reply)
                        else:
                            self.voice.speak(reply)
                    outcome = "Complete"
                    break
                if not result.get("paused") and not result.get("ok", False):
                    failures = history[-3:]
                    if len(failures) == 3 and all(not h["result"].get("ok") for h in failures):
                        raise ModelError("Three actions failed in a row. Stopped to let you correct the task or target.")
                # Give the application time to render; no arbitrary long sleeps.
                self.cancel.wait(0.35)
            else:
                outcome = "Step limit reached"
                self.emit("assistant", "Reached the step limit. Review the activity before continuing.")
        except Exception as exc:
            outcome = "Needs attention"
            failure_detail = str(exc)
            if settings.api_key:
                failure_detail = failure_detail.replace(settings.api_key, "[API key]")
            self.emit("error", failure_detail)
        finally:
            with self.state_lock:
                self.running = False
                self.executing_action = False
            if settings.speak_replies and settings.voice_provider == "realtime" and outcome not in {"Complete", "Waiting for your instruction"}:
                detail = " Reason: " + failure_detail[:1500] if failure_detail else ""
                self.voice.report_task_result("Controller task outcome: " + outcome + "." + detail
                                            + " Do not assume the requested task completed.")
            self.emit("finished", outcome)

    def on_physical_input(self):
        now = time.monotonic()
        with self.state_lock:
            if not self.running or self.cancel.is_set() or self.closing.is_set():
                return
            # Any physical activity resets the idle period, including input in
            # Buddy while a takeover pause is already active.
            self.last_physical_input = now
            if not self.settings.pause_on_input or not self.resume_gate.is_set():
                return
            if self.desktop.is_buddy_foreground():
                return
            self.input_generation += 1
            self.pause_reason = "physical"
            self.desktop.request_pause()
            self.resume_gate.clear()
        self.emit("status", self.paused_status())
        self.emit("event", "Paused on physical input. Resumes after five seconds without mouse or keyboard activity.")

    def paused_status(self):
        if getattr(self, "pause_reason", None) == "physical":
            return "Paused — resumes after 5 seconds without mouse or keyboard input"
        return "Paused — click Resume when ready"

    @Slot()
    def check_input_idle(self):
        with self.state_lock:
            if (self.pause_reason != "physical" or not self.running
                    or self.cancel.is_set() or self.closing.is_set()
                    or self.resume_gate.is_set() or self.approval_pending or self.executing_action):
                return False
            if time.monotonic() - self.last_physical_input < INPUT_IDLE_SECONDS:
                return False
            # A held key/button or unavailable monitor cannot establish idle.
            if self.monitor.input_held():
                return False
            # Invalidate even a plan that began in the small window between
            # passing wait_unpaused and sampling the takeover generation.
            self.input_generation += 1
            self.pause_reason = None
            self.desktop.clear_pause()
            self.resume_gate.set()
        self.emit("event", "Five seconds without physical input. Resuming from a fresh desktop observation.")
        self.emit("status", "Resuming after 5 idle seconds…")
        return True

    def pause(self):
        self._pause(manual=True)

    def _pause(self, *, manual):
        with self.state_lock:
            if not manual and (self.pause_reason == "physical" or self.cancel.is_set() or self.closing.is_set()):
                return
            self.input_generation += 1
            self.pause_reason = "manual"
            self.desktop.request_pause()
            self.resume_gate.clear()
        self.emit("status", self.paused_status())

    def resume(self):
        with self.state_lock:
            self.pause_reason = None
            self.desktop.clear_pause()
            self.resume_gate.set()
        self.emit("status", "Resuming" if self.running else "Ready")

    def approve(self, allowed):
        self.approved = bool(allowed)
        # A review click is a deliberate handoff, not a competing desktop action.
        if allowed:
            with self.state_lock:
                self.pause_reason = None
                self.desktop.clear_pause()
                self.resume_gate.set()
        self.approval_gate.set()

    def stop(self):
        with self.state_lock:
            self.pause_reason = None
            self.cancel.set()
            self.desktop.request_pause()
            self.resume_gate.set()
        self.approval_gate.set()
        self.voice.stop()
        self.live = False
        self.window.set_realtime(False)
        self.window.set_recording(False)
        self.emit("status", "Stopping…" if self.running else "Stopped")

    def load_workflows(self):
        path = data_dir() / "workflows.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_workflow(self, name):
        name = name.strip()[:80]
        if not name or not self.last_task:
            self.emit("error", "Run a task first, then give the workflow a name.")
            return
        self.workflows[name] = self.last_task
        path = data_dir() / "workflows.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.workflows, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        self.window.set_workflows(sorted(self.workflows))
        self.emit("event", f"Saved workflow '{name}'. Replaying observes the desktop afresh.")

    def run_workflow(self, name):
        if name in self.workflows:
            self.run_task(self.workflows[name])

    def shutdown(self):
        self.inactivity_timer.stop()
        self.flush_api_key()
        self.closing.set()
        self.cancel.set()
        self.desktop.request_pause()
        if hasattr(self.desktop, "close"):
            self.desktop.close()
        self.resume_gate.set()
        self.approval_gate.set()
        self.voice.close()
        self.monitor.stop()
        from .runtime import shutdown
        shutdown()
