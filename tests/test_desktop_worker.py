"""Worker recovery uses synthetic drivers; no desktop, audio, model, or network."""

from functools import partial
import multiprocessing
import queue
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from buddy.automation import ActionError, PausedError, WindowsAutomation, _NativeDesktop
from buddy import desktop_worker
from buddy.desktop_worker import DesktopWorker, _SharedFlag, _TrackedKeyboard


def _until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Synthetic worker did not finish")
        time.sleep(0.01)


class _Pipe:
    def __init__(self, context):
        self.context = context
        self.responses = queue.Queue()
        self.closed = False
        self.sent = threading.Event()
        self.epoch = 0
        self.pressed = None

    def send(self, message):
        if self.closed:
            raise EOFError()
        operation, arguments = message
        self.context.calls.append((operation, arguments))
        self.sent.set()
        if self.context.hang == operation:
            if operation == "execute":
                self.pressed[17] = 1
            return
        if operation == "observe":
            identifier = f"w{self.epoch}_s{self.epoch * 100000 + 1}_c0"
            value = {"controls": [{"id": identifier, "control_id": identifier}],
                     "screen": {}, "foreground": None, "windows": []}
        else:
            value = {"ok": True, "action": arguments["action"]}
        self.responses.put({"value": value})

    def recv(self):
        value = self.responses.get()
        if value is None:
            raise EOFError()
        return value

    def close(self):
        self.closed = True
        self.responses.put(None)


class _ChildPipe:
    def close(self):
        pass


class _Process:
    def __init__(self, context, args):
        self.context = context
        self.alive = False
        self.closed = False
        self.terminated = False
        context.pipe.pressed = args[2]
        context.pipe.epoch = args[4]

    def start(self):
        self.alive = True

    def is_alive(self):
        return self.alive

    def terminate(self):
        self.terminated = True
        self.alive = False

    kill = terminate

    def join(self, timeout):
        assert timeout <= 0.3

    def close(self):
        self.closed = True


class _Context:
    def __init__(self):
        self.raw = multiprocessing.get_context("spawn")
        self.calls = []
        self.processes = []
        self.hang = None
        self.pipe = None

    def RawValue(self, *args):
        return self.raw.RawValue(*args)

    def RawArray(self, *args):
        return self.raw.RawArray(*args)

    def Pipe(self):
        self.pipe = _Pipe(self)
        return self.pipe, _ChildPipe()

    def Process(self, *, target, args, daemon):
        assert daemon is True
        process = _Process(self, args)
        self.processes.append(process)
        return process


@pytest.fixture
def proxy():
    context = _Context()
    released = []
    worker = DesktopWorker(context=context, observe_timeout=0.1, execute_timeout=0.1,
                           pause_grace=0.05, foreground_pid=lambda: 321, own_pid=321,
                           release_keys=lambda keys: released.append(
                               tuple(index for index, held in enumerate(keys) if held)))
    yield worker, context, released
    worker.close()
    _until(lambda: all(process.closed for process in context.processes))


def test_hung_observation_times_out_and_recovers_with_new_control_ids(proxy):
    worker, context, _ = proxy
    old = worker.observe()["controls"][0]["id"]
    context.hang = "observe"
    with pytest.raises(ActionError, match="Desktop worker timed out during observe"):
        worker.observe()
    assert context.processes[0].terminated
    assert worker.execute({"action": "open_app", "args": {"app": "chrome"}})["executed"] is False
    assert len(context.processes) == 1  # execute cannot implicitly restart or replay
    context.hang = None
    current = worker.observe()["controls"][0]["id"]
    assert old != current
    calls = len(context.calls)
    rejected = worker.execute({"action": "click", "args": {"control_id": old}})
    assert rejected["ok"] is False and rejected["executed"] is False
    assert len(context.calls) == calls
    assert worker.execute({"action": "click", "args": {"control_id": current}})["ok"] is True


def test_execute_timeout_does_not_replay_and_releases_only_injected_keys(proxy):
    worker, context, released = proxy
    worker.observe()
    context.hang = "execute"
    step = {"action": "press_key", "args": {"keys": ["ctrl", "l"]}}
    result = worker.execute(step)
    assert result["ok"] is False and result["executed"] is None and result["verified"] is False
    assert "timed out" in result["error"]
    assert released[-1] == (17,)
    assert [operation for operation, _ in context.calls].count("execute") == 1
    assert context.processes[0].terminated
    assert worker.execute(step)["executed"] is False
    assert [operation for operation, _ in context.calls].count("execute") == 1


@pytest.mark.parametrize("operation", ["observe", "execute"])
def test_pause_never_waits_for_blocked_rpc_and_unknown_action_stays_unknown(proxy, operation):
    worker, context, _ = proxy
    worker.observe()
    context.hang = operation
    context.pipe.sent.clear()
    outcomes = []

    def call():
        try:
            value = (worker.observe() if operation == "observe" else
                     worker.execute({"action": "open_app", "args": {"app": "chrome"}}))
        except Exception as exc:
            value = exc
        outcomes.append(value)

    thread = threading.Thread(target=call)
    thread.start()
    assert context.pipe.sent.wait(1)
    started = time.monotonic()
    worker.request_pause()
    assert worker.is_buddy_foreground() is True
    assert time.monotonic() - started < 0.2
    thread.join(timeout=1)
    assert not thread.is_alive()
    if operation == "observe":
        assert isinstance(outcomes[0], PausedError)
    else:
        assert outcomes[0]["paused"] is True and outcomes[0]["executed"] is None
    worker.clear_pause()
    context.hang = None
    worker.observe()


def test_close_is_immediate_while_pipe_receive_is_blocked(proxy):
    worker, context, _ = proxy
    worker.observe()
    context.hang = "observe"
    worker.observe_timeout = 5
    context.pipe.sent.clear()
    failures = []

    def call():
        try:
            worker.observe()
        except ActionError as exc:
            failures.append(str(exc))

    thread = threading.Thread(target=call)
    thread.start()
    assert context.pipe.sent.wait(1)
    started = time.monotonic()
    worker.close()
    assert time.monotonic() - started < 0.2
    thread.join(timeout=1)
    assert not thread.is_alive() and failures
    assert worker.execute({"action": "open_app", "args": {"app": "chrome"}})["executed"] is False
    assert len(context.processes) == 1


def test_preexisting_pause_never_starts_a_child_or_dispatches_action(proxy):
    worker, context, _ = proxy
    worker.request_pause()
    with pytest.raises(PausedError):
        worker.observe()
    assert context.processes == [] and context.calls == []
    worker.clear_pause()
    worker.observe()
    worker.request_pause()
    result = worker.execute({"action": "open_app", "args": {"app": "chrome"}})
    assert result["paused"] is True and result["executed"] is False
    assert len(context.calls) == 1


def test_foreground_pid_and_close_are_available_without_a_worker(proxy):
    worker, context, _ = proxy
    assert worker.is_buddy_foreground() is True
    worker._foreground_pid = lambda: 555
    assert worker.is_buddy_foreground() is False
    worker.close()
    assert context.processes == []


def test_shared_pause_flag_uses_no_synchronized_multiprocessing_lock():
    raw = multiprocessing.get_context("spawn").RawValue("b", 0)
    flag = _SharedFlag(raw)
    assert not hasattr(raw, "get_lock")
    assert flag.wait(0.01) is False
    flag.set()
    assert flag.wait(0) is True
    flag.clear()
    assert not flag.is_set()


def test_key_tracker_records_only_injected_keys_and_retains_interrupted_modifiers(monkeypatch):
    pressed = multiprocessing.get_context("spawn").RawArray("B", 256)
    keyboard = _TrackedKeyboard(pressed)
    events = []

    def down(key):
        events.append(("down", key, tuple(index for index, value in enumerate(pressed) if value)))
        if key == "modified":
            raise RuntimeError("Synthetic interruption during key injection")

    def up(key):
        events.append(("up", key))

    keyboard.keyboard = SimpleNamespace(keyDown=down, keyUp=up, isShiftCharacter=lambda key: False)
    monkeypatch.setitem(sys.modules, "pyautogui._pyautogui_win", SimpleNamespace(
        keyboardMapping={"ctrl": 17, "l": 76, "modified": 0x600 + 65}))
    keyboard.keyDown("ctrl")
    keyboard.press("l")
    assert pressed[17] == 1 and pressed[76] == 0
    assert events[:3] == [("down", "ctrl", (17,)), ("down", "l", (17, 76)), ("up", "l")]
    keyboard.keyUp("ctrl")
    assert not any(pressed)
    with pytest.raises(RuntimeError, match="Synthetic interruption"):
        keyboard.keyDown("modified")
    assert tuple(index for index, held in enumerate(pressed) if held) == (17, 18, 65)


def test_failsafe_before_injection_restores_flags_without_losing_previously_injected_keys(monkeypatch):
    class FailSafe(Exception):
        pass

    def reject(key):
        raise FailSafe("Synthetic rejection before any input")

    pressed = multiprocessing.get_context("spawn").RawArray("B", 256)
    keyboard = _TrackedKeyboard(pressed)
    keyboard.keyboard = SimpleNamespace(keyDown=reject, keyUp=reject, FailSafeException=FailSafe,
                                        isShiftCharacter=lambda key: False)
    monkeypatch.setitem(sys.modules, "pyautogui._pyautogui_win", SimpleNamespace(
        keyboardMapping={"ctrl": 17, "modified": 0x600 + 65}))
    with pytest.raises(FailSafe):
        keyboard.keyDown("modified")
    assert not any(pressed)  # cleanup must not release a user's physical Ctrl/Alt
    released = []
    keyboard.keyboard.keyUp = released.append
    with pytest.raises(FailSafe):
        keyboard.press("ctrl")
    assert released == [] and not any(pressed)  # no key-up after rejected key-down
    keyboard.keyboard.keyUp = reject
    pressed[17] = 1  # an earlier successful injection still requires cleanup
    with pytest.raises(FailSafe):
        keyboard.keyUp("ctrl")
    assert tuple(index for index, held in enumerate(pressed) if held) == (17,)


def test_production_factory_types_unicode_without_opening_or_mutating_clipboard(monkeypatch):
    window = {"title": "Synthetic scratch", "hwnd": 10, "pid": 77,
              "class_name": "Synthetic", "executable": r"C:\synthetic.exe",
              "bounds": {"left": 0, "top": 0, "right": 100, "bottom": 100}}
    typed = []
    native = SimpleNamespace(screen=lambda: {"x": 0, "y": 0, "width": 100, "height": 100},
                             windows=lambda: [window.copy()], foreground=lambda: window.copy(),
                             type_unicode=lambda text, check: (check(), typed.append(text)))
    monkeypatch.setattr(desktop_worker.ctypes, "windll", SimpleNamespace(
        shcore=SimpleNamespace(SetProcessDpiAwareness=lambda value: None)), raising=False)
    monkeypatch.setattr(desktop_worker, "WindowsAutomation",
                        lambda **kwargs: WindowsAutomation(native=native, **kwargs))

    def forbidden_clipboard():
        raise AssertionError("Worker must not instantiate the system clipboard adapter")

    monkeypatch.setattr("buddy.automation._WindowsClipboard", forbidden_clipboard)
    pressed = multiprocessing.get_context("spawn").RawArray("B", 256)
    driver = desktop_worker._make_driver(321, pressed)
    driver.observe(include_controls=False)
    text = "café 日本語 🎧"
    result = driver.execute({"action": "type_text", "args": {"text": text}})
    assert result["ok"] is True and result["input_method"] == "unicode_keyboard"
    assert typed == [text] and not any(pressed)
    assert driver._keyboard.keyboard is None  # no shortcut or keyboard backend used


def test_unicode_fallback_sends_each_utf16_down_up_pair_in_one_native_call():
    calls = []
    checks = []

    class SendInput:
        def __call__(self, count, events, size):
            calls.append((count, [(event.ki.wVk, event.ki.wScan, event.ki.dwFlags)
                                  for event in events]))
            return count

    native = _NativeDesktop.__new__(_NativeDesktop)
    native.user32 = SimpleNamespace(SendInput=SendInput())
    text = "A🎧"
    native.type_unicode(text, lambda: checks.append(True))
    encoded = text.encode("utf-16-le")
    units = [int.from_bytes(encoded[index:index + 2], "little") for index in range(0, len(encoded), 2)]
    assert calls == [(2, [(0, unit, 4), (0, unit, 6)]) for unit in units]
    assert len(checks) == len(units) == 3  # pause/target check between paired calls


class _SyntheticDriver:
    """Spawnable fake: its hang is killed as a process, never a desktop action."""

    def __init__(self, own_pid, pressed, *, state):
        self.state = state
        self.state[2] = own_pid
        self._controls = {}
        self._generation = 0

    def observe(self, include_screenshot=False, include_controls=True):
        self.state[0] += 1
        while self.state[3] == 1:
            time.sleep(0.01)
        self._generation += 1
        identifier = f"s{self._generation}_c0"
        self._controls = {identifier: {"synthetic": True}}
        return {"controls": [{"id": identifier}], "windows": [], "foreground": None,
                "screen": {}, "requested": [include_screenshot, include_controls]}

    def execute(self, step):
        self.state[1] += 1
        if step["action"] == "click":
            return {"ok": step["args"]["control_id"] in self._controls, "action": "click"}
        return {"ok": True, "action": step["action"]}


def test_real_spawn_persistent_driver_recovers_after_hang_without_native_calls():
    context = multiprocessing.get_context("spawn")
    state = context.RawArray("i", 4)
    worker = DesktopWorker(context=context, own_pid=4321, observe_timeout=5,
                           driver_factory=partial(_SyntheticDriver, state=state),
                           foreground_pid=lambda: 0, release_keys=lambda keys: None)
    try:
        first = worker.observe(include_screenshot=True, include_controls=False)
        assert first["requested"] == [True, False] and state[2] == 4321
        identifier = first["controls"][0]["id"]
        assert identifier.startswith("w1_")
        assert worker.execute({"action": "click", "args": {"control_id": identifier}})["ok"] is True
        assert worker._epoch == 1 and state[1] == 1
        state[3] = 1
        worker.observe_timeout = 0.15
        with pytest.raises(ActionError, match="timed out"):
            worker.observe()
        assert worker.execute({"action": "open_app", "args": {"app": "chrome"}})["executed"] is False
        assert state[1] == 1
        state[3] = 0
        worker.observe_timeout = 5
        second = worker.observe()
        fresh = second["controls"][0]["id"]
        assert fresh.startswith("w2_") and fresh != identifier
        assert worker.execute({"action": "click", "args": {"control_id": identifier}})["executed"] is False
        assert worker.execute({"action": "click", "args": {"control_id": fresh}})["ok"] is True
        assert state[1] == 2
    finally:
        worker.close()
        _until(lambda: worker._worker is None)
