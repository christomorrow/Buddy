"""Keep blocking native desktop calls out of the GUI process."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import multiprocessing
import os
import queue
import threading
import time

from .automation import ActionError, ClipboardUnavailable, PausedError, WindowsAutomation


class _SharedFlag:
    """Event-like cancellation without a lock a terminated child can retain."""

    def __init__(self, value):
        self.value = value

    def set(self):
        self.value.value = 1

    def clear(self):
        self.value.value = 0

    def is_set(self):
        return bool(self.value.value)

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.01 if deadline is None else min(0.01, max(0, deadline - time.monotonic())))
        return True


class _WorkerPaused(PausedError):
    def __init__(self, message, executed):
        super().__init__(message)
        self.executed = executed


class _TrackedKeyboard:
    """Record only keys injected by this worker for interrupted-action cleanup."""

    def __init__(self, pressed):
        self.pressed = pressed
        self.keyboard = None

    def _load(self):
        if self.keyboard is None:
            import pyautogui
            pyautogui.FAILSAFE = True
            pyautogui.PAUSE = 0.04
            self.keyboard = pyautogui
        return self.keyboard

    def _key_codes(self, key):
        self._load()
        from pyautogui._pyautogui_win import keyboardMapping
        value = keyboardMapping.get(key)
        if not isinstance(value, int) or value < 0:
            return None, []
        modifiers = [code for mask, code in ((4, 18), (2, 17), (1, 16))
                     if (value >> 8) & mask]
        if self.keyboard.isShiftCharacter(key) and 16 not in modifiers:
            modifiers.append(16)
        return value & 255, modifiers

    def _key(self, method, key, held):
        code, modifiers = self._key_codes(key)
        previous = {modifier: self.pressed[modifier] for modifier in modifiers}
        previous_code = self.pressed[code] if code is not None else 0
        for modifier in modifiers:
            self.pressed[modifier] = 1
        if code is not None:
            self.pressed[code] = 1
        try:
            getattr(self.keyboard, method)(key)
        except Exception as exc:
            if isinstance(exc, getattr(self.keyboard, "FailSafeException", ())):
                # PyAutoGUI checks this before injecting anything. Do not
                # mistake a physical key for one injected by this attempt.
                for modifier, was_held in previous.items():
                    self.pressed[modifier] = was_held
                if code is not None:
                    self.pressed[code] = previous_code
            raise
        for modifier, was_held in previous.items():
            self.pressed[modifier] = was_held
        if code is not None:
            self.pressed[code] = int(held)

    def keyDown(self, key):
        self._key("keyDown", key, True)

    def keyUp(self, key):
        self._key("keyUp", key, False)

    def press(self, key):
        try:
            self.keyDown(key)
        except Exception as exc:
            if not isinstance(exc, getattr(self.keyboard, "FailSafeException", ())):
                self.keyUp(key)
            raise
        else:
            self.keyUp(key)

    def click(self, **kwargs):
        return self._load().click(**kwargs)

    def scroll(self, amount):
        return self._load().scroll(amount)


class _WorkerClipboard:
    def paste(self, text, keyboard, check):
        # A killed child cannot run clipboard restoration in a finally block.
        # Use the native paired Unicode input path without borrowing clipboard.
        raise ClipboardUnavailable("Isolated desktop input leaves the clipboard untouched.")


def _make_driver(own_pid, pressed):
    # Frozen children enter before app.main's DPI setup. Keep their screenshot
    # coordinates and native window rectangles in the same physical space.
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        pass
    return WindowsAutomation(own_pid=own_pid, keyboard=_TrackedKeyboard(pressed),
                             clipboard=_WorkerClipboard())


def _prefix_controls(driver, observation, epoch):
    """A restarted worker cannot accept IDs issued by a previous process."""
    if not isinstance(observation, dict):
        return
    for control in observation.get("controls", []):
        identifier = control.get("id", control.get("control_id"))
        if not isinstance(identifier, str):
            continue
        prefixed = f"w{epoch}_{identifier}"
        if identifier in driver._controls:
            driver._controls[prefixed] = driver._controls.pop(identifier)
        control["id"] = control["control_id"] = prefixed


def _serve(connection, paused, pressed, own_pid, epoch, driver_factory):
    """Spawn entry point; IPC exposes only the existing observe/execute adapter."""
    try:
        driver = driver_factory(own_pid, pressed)
        driver._paused = _SharedFlag(paused)
        driver._generation = epoch * 100000
        while True:
            operation, arguments = connection.recv()
            try:
                if operation == "observe":
                    value = driver.observe(**arguments)
                    _prefix_controls(driver, value, epoch)
                elif operation == "execute":
                    value = driver.execute(arguments)
                    if isinstance(value, dict) and "observation" in value:
                        _prefix_controls(driver, value["observation"], epoch)
                else:
                    raise ActionError("Unsupported desktop worker operation.")
                connection.send({"value": value})
            except Exception as exc:
                connection.send({"error": str(exc)[:1500]})
    except (EOFError, OSError):
        pass
    finally:
        connection.close()


def _foreground_pid():
    if os.name != "nt":
        return 0
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    identifier = wintypes.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(identifier))
    return identifier.value


def _release_keys(pressed):
    if os.name == "nt":
        for code, injected in enumerate(pressed):
            if injected:
                ctypes.windll.user32.keybd_event(code, 0, 0x0002, 0)  # KEYEVENTF_KEYUP
                pressed[code] = 0


class DesktopWorker:
    """Persistent lazy worker; GUI pause/close methods never wait for native IPC."""

    def __init__(self, *, own_pid=None, context=None, driver_factory=None,
                 foreground_pid=None, release_keys=None, observe_timeout=12.0,
                 execute_timeout=15.0, pause_grace=2.0):
        self._own_pid = os.getpid() if own_pid is None else own_pid
        self._context = context or multiprocessing.get_context("spawn")
        self._driver_factory = driver_factory or _make_driver
        self._foreground_pid = foreground_pid or _foreground_pid
        self._release_keys = release_keys or _release_keys
        self._paused = _SharedFlag(self._context.RawValue("b", 0))
        self._closed = threading.Event()
        self._rpc_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._worker = None
        self._unsafe_worker = False
        self._epoch = 0
        self._observed = False
        self._control_ids = set()
        self.observe_timeout = observe_timeout
        self.execute_timeout = execute_timeout
        self.pause_grace = pause_grace

    def request_pause(self):
        self._paused.set()

    def clear_pause(self):
        self._paused.clear()

    def is_buddy_foreground(self):
        return self._foreground_pid() == self._own_pid

    def _start(self):
        with self._lifecycle_lock:
            if self._closed.is_set():
                raise ActionError("Desktop worker is closed.")
            if self._unsafe_worker:
                raise ActionError("Desktop worker could not be stopped safely. Restart Buddy before another action.")
            if self._worker is None:
                self._epoch += 1
                parent, child = self._context.Pipe()
                pressed = self._context.RawArray("B", 256)
                process = self._context.Process(target=_serve, args=(
                    child, self._paused.value, pressed, self._own_pid,
                    self._epoch, self._driver_factory), daemon=True)
                try:
                    process.start()
                except Exception:
                    parent.close()
                    child.close()
                    raise
                child.close()
                self._worker = (process, parent, pressed)
            return self._worker

    def _dispose(self, expected=None):
        with self._lifecycle_lock:
            worker = self._worker
            if worker is None or (expected is not None and worker is not expected):
                return
            self._worker = None
            self._observed = False
            self._control_ids.clear()
        process, connection, pressed = worker
        try:
            if process.is_alive():
                process.terminate()
            process.join(timeout=0.3)
            if process.is_alive():
                process.kill()
                process.join(timeout=0.3)
            if not process.is_alive():
                self._release_keys(pressed)
                process.close()
            else:
                self._unsafe_worker = True
        except Exception:
            # Never create a second driver if termination was unsuccessful.
            self._unsafe_worker = True
        finally:
            connection.close()

    def _rpc(self, operation, arguments, timeout):
        # Only task worker threads enter this lock; all GUI controls bypass it.
        with self._rpc_lock:
            deadline = time.monotonic() + timeout
            if self._paused.is_set():
                raise _WorkerPaused("Desktop worker is paused. Observe again after resuming.", False)
            worker = self._start()
            process, connection, _ = worker
            if self._closed.is_set() or time.monotonic() >= deadline:
                self._dispose(worker)
                raise ActionError("Desktop worker startup was interrupted or timed out.")
            replies = queue.Queue(maxsize=1)

            def exchange():
                try:
                    connection.send((operation, arguments))
                    reply = connection.recv()
                except Exception as exc:
                    reply = {"error": "Desktop worker connection failed: " + str(exc)[:1000]}
                replies.put(reply)

            pause_deadline = None
            try:
                # A partial pipe transfer must not defeat cancellation or the deadline.
                threading.Thread(target=exchange, daemon=True, name="desktop-rpc").start()
                while True:
                    if self._closed.is_set():
                        raise ActionError("Desktop worker closed; the interrupted action was not replayed.")
                    if self._paused.is_set():
                        if operation == "observe":
                            raise _WorkerPaused("Desktop observation interrupted by pause. Observe again after resuming.", False)
                        if pause_deadline is None:
                            pause_deadline = time.monotonic() + self.pause_grace
                        if time.monotonic() >= pause_deadline:
                            raise _WorkerPaused("Desktop action interrupted by pause; its effects are unknown and it was not replayed. Observe again after resuming.", None)
                    if time.monotonic() >= deadline:
                        raise ActionError("Desktop worker timed out during " + operation
                                          + "; it was stopped. Observe again before another action.")
                    try:
                        reply = replies.get(timeout=0.05)
                    except queue.Empty:
                        if not process.is_alive():
                            raise ActionError("Desktop worker exited during " + operation
                                              + "; the interrupted action was not replayed.")
                        continue
                    if not isinstance(reply, dict) or "value" not in reply:
                        raise ActionError(str(reply.get("error", "Invalid desktop worker response"))
                                          if isinstance(reply, dict) else "Invalid desktop worker response")
                    if operation == "execute":
                        self._release_keys(worker[2])
                    return reply["value"]
            except Exception:
                self._dispose(worker)
                raise

    def observe(self, include_screenshot=False, include_controls=True):
        value = self._rpc("observe", {"include_screenshot": include_screenshot,
                                      "include_controls": include_controls}, self.observe_timeout)
        if not isinstance(value, dict):
            self._dispose()
            raise ActionError("Desktop worker returned an invalid observation.")
        self._observed = True
        self._control_ids = {item.get("id", item.get("control_id"))
                             for item in value.get("controls", []) if isinstance(item, dict)}
        return value

    def execute(self, step):
        name = step.get("action", "unknown") if isinstance(step, dict) else "unknown"
        dispatched = False
        try:
            if self._closed.is_set() or not self._observed:
                raise ActionError("Observe the desktop again before executing an action.")
            args = step.get("args", {}) if isinstance(step, dict) else {}
            if name == "click" and isinstance(args, dict) and "control_id" in args:
                if args["control_id"] not in self._control_ids:
                    raise ActionError("The control belongs to an old observation. Observe again.")
            dispatched = True
            value = self._rpc("execute", step, self.execute_timeout)
            if not isinstance(value, dict):
                self._dispose()
                raise ActionError("Desktop worker returned an invalid action result.")
            return value
        except PausedError as exc:
            return {"ok": False, "action": name, "paused": True, "verified": False,
                    "executed": getattr(exc, "executed", None), "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "action": name, "verified": False,
                    "executed": None if dispatched else False, "error": str(exc)}

    def close(self):
        self._closed.set()
        self.request_pause()
        threading.Thread(target=self._dispose, daemon=True, name="desktop-cleanup").start()

    shutdown = close
