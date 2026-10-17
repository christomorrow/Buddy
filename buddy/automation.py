"""Small, deliberately constrained Windows desktop automation adapter.

No action accepts a command line, script, or model generated code. UIA observations
are ephemeral: control identifiers belong to exactly one observation. Importing
this module does not install hooks or take control of the desktop.
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
from contextlib import contextmanager
import io
import math
import ntpath
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Callable
import webbrowser


class ActionError(ValueError):
    """An action cannot be safely applied to the current desktop."""


class PausedError(ActionError):
    pass


class ClipboardUnavailable(RuntimeError):
    pass


def _find_chrome_executable() -> Path | None:
    """Locate the installed browser without accepting a command line or PATH."""
    roots = [os.environ.get(name) for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")]
    # Unqualified Chrome means the stable browser, even if another channel
    # most recently replaced the shared App Paths registration.
    candidates = [str(Path(root) / "Google/Chrome/Application/chrome.exe") for root in roots if root]
    if os.name == "nt":
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
                                        0, winreg.KEY_READ | view) as key:
                        value, _ = winreg.QueryValueEx(key, None)
                        if isinstance(value, str):
                            candidates.append(os.path.expandvars(value.strip().strip('"')))
                except OSError:
                    continue
    for channel in ("Chrome Beta", "Chrome Dev", "Chrome SxS"):
        candidates.extend(str(Path(root) / f"Google/{channel}/Application/chrome.exe") for root in roots if root)
    for value in candidates:
        executable = Path(value)
        if executable.is_absolute() and executable.name.casefold() == "chrome.exe" and executable.is_file():
            return executable
    return None


def _matches_builtin_window(alias, window):
    """Recognize a native Windows app by image, class, and package identity."""
    image, class_name = window.get("executable", ""), window.get("class_name", "")
    if not isinstance(image, str) or not ntpath.isabs(image) or not isinstance(class_name, str):
        return False
    image = ntpath.normcase(ntpath.normpath(image))
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    classic = {"notepad": ("System32\\notepad.exe", {"Notepad"}),
               "calculator": ("System32\\calc.exe", {"CalcFrame"}),
               "paint": ("System32\\mspaint.exe", {"MSPaintApp"}),
               "explorer": ("explorer.exe", {"CabinetWClass", "ExploreWClass"})}
    if alias not in classic:
        return False
    relative, classes = classic[alias]
    if image == ntpath.normcase(ntpath.normpath(ntpath.join(system_root, relative))) and class_name in classes:
        return True
    packages = {"notepad": ("Microsoft.WindowsNotepad", {"Notepad"}, {"notepad\\notepad.exe", "notepad.exe"}),
                "calculator": ("Microsoft.WindowsCalculator", {"ApplicationFrameWindow", "Windows.UI.Core.CoreWindow", "WinUIDesktopWin32WindowClass"},
                               {"calculatorapp.exe", "calculator.exe"}),
                "paint": ("Microsoft.Paint", {"MSPaintApp", "WinUIDesktopWin32WindowClass"},
                          {"paintapp\\mspaint.exe", "mspaint.exe"})}
    if alias not in packages:
        return False
    package_name, classes, relative_images = packages[alias]
    if class_name not in classes:
        return False
    family = window.get("package_family", "")
    expected_family = f"{package_name}_8wekyb3d8bbwe".casefold()
    if family and (not isinstance(family, str) or family.casefold() != expected_family):
        return False
    # Older UWP apps expose an ApplicationFrameHost top-level process. Its
    # child HWNDs identify the actual packaged app; a generic frame alone is
    # insufficient, even if its title happens to say "Calculator".
    frame_host = ntpath.normcase(ntpath.join(system_root, "System32", "ApplicationFrameHost.exe"))
    if image == frame_host and class_name == "ApplicationFrameWindow":
        hosted = window.get("hosted_application")
        return isinstance(hosted, dict) and _matches_builtin_window(alias, {
            **hosted, "class_name": "Windows.UI.Core.CoreWindow"})
    package_root = ntpath.normcase(ntpath.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "WindowsApps")) + "\\"
    if not image.startswith(package_root):
        return False
    parts = image[len(package_root):].split("\\", 1)
    return (len(parts) == 2 and parts[0].startswith(package_name.casefold() + "_")
            and parts[0].endswith("_8wekyb3d8bbwe") and parts[1] in relative_images)


@contextmanager
def _com_apartment():
    """Initialize COM on the thread actually performing a UIA operation."""
    if os.name != "nt":
        yield
        return
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    result = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    if result < 0 and result != -2147417850:  # An existing STA is also usable.
        raise RuntimeError(f"COM initialization failed ({result}).")
    try:
        yield
    finally:
        if result in (0, 1):
            ole32.CoUninitialize()


class _NativeDesktop:
    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("Desktop automation currently requires Windows.")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        self.kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel32.OpenProcess.restype = wintypes.HANDLE
        self.kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                            wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        self.kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self.kernel32.GetPackageFamilyName.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR]
        self.kernel32.GetPackageFamilyName.restype = wintypes.LONG
        self.kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel32.CloseHandle.restype = wintypes.BOOL
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user32.IsWindow.argtypes = [wintypes.HWND]
        self.user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        self.user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        self.user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user32.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        self.user32.AttachThreadInput.restype = wintypes.BOOL
        self.user32.BringWindowToTop.argtypes = [wintypes.HWND]
        self.user32.BringWindowToTop.restype = wintypes.BOOL
        self.user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                           wintypes.UINT, wintypes.UINT, wintypes.UINT]

    def _process_executable(self, pid):
        process = self.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            return buffer.value if self.kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)) else ""
        finally:
            self.kernel32.CloseHandle(process)

    def _process_package_family(self, pid):
        process = self.kernel32.OpenProcess(0x1000, False, pid)
        if not process:
            return ""
        try:
            size = wintypes.DWORD()
            if self.kernel32.GetPackageFamilyName(process, ctypes.byref(size), None) != 122 or not 0 < size.value <= 32768:
                return ""  # ERROR_INSUFFICIENT_BUFFER is the normal size query.
            buffer = ctypes.create_unicode_buffer(size.value)
            return buffer.value if self.kernel32.GetPackageFamilyName(process, ctypes.byref(size), buffer) == 0 else ""
        finally:
            self.kernel32.CloseHandle(process)

    def _hosted_application(self, hwnd, frame_pid):
        result = {}
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        @callback_type
        def child(child_hwnd, _):
            pid = wintypes.DWORD()
            self.user32.GetWindowThreadProcessId(child_hwnd, ctypes.byref(pid))
            if pid.value and pid.value != frame_pid:
                family = self._process_package_family(pid.value)
                if family:
                    result.update(pid=pid.value, package_family=family,
                                  executable=self._process_executable(pid.value))
                    return False
            return True
        self.user32.EnumChildWindows.argtypes = [wintypes.HWND, callback_type, wintypes.LPARAM]
        self.user32.EnumChildWindows(hwnd, child, 0)
        return result

    def window(self, hwnd):
        if not hwnd or not self.user32.IsWindow(hwnd):
            return None
        pid = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        length = self.user32.GetWindowTextLengthW(hwnd)
        title = ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(hwnd, title, length + 1)
        class_name = ctypes.create_unicode_buffer(256)
        self.user32.GetClassNameW(hwnd, class_name, len(class_name))
        rect = wintypes.RECT()
        self.user32.GetWindowRect(hwnd, ctypes.byref(rect))
        result = {"hwnd": int(hwnd), "title": title.value, "pid": pid.value,
                "executable": self._process_executable(pid.value), "class_name": class_name.value,
                "package_family": self._process_package_family(pid.value),
                "bounds": {"left": rect.left, "top": rect.top,
                           "right": rect.right, "bottom": rect.bottom}}
        if class_name.value == "ApplicationFrameWindow":
            result["hosted_application"] = self._hosted_application(hwnd, pid.value)
        return result

    def foreground(self):
        return self.window(self.user32.GetForegroundWindow())

    def foreground_pid(self):
        """Inspect ownership without sending text messages to the GUI thread."""
        hwnd = self.user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        if not self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return None
        return pid.value or None

    def windows(self):
        result = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @callback_type
        def visit(hwnd, _):
            if self.user32.IsWindowVisible(hwnd):
                item = self.window(hwnd)
                if item and item["title"]:
                    result.append(item)
            return True

        self.user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        self.user32.EnumWindows(visit, 0)
        return result

    def screen(self):
        get = self.user32.GetSystemMetrics
        x, y, width, height = (get(value) for value in (76, 77, 78, 79))
        return {"x": x, "y": y, "width": width, "height": height,
                "left": x, "top": y, "right": x + width, "bottom": y + height}

    def window_at(self, x, y):
        self.user32.WindowFromPoint.argtypes = [wintypes.POINT]
        self.user32.WindowFromPoint.restype = wintypes.HWND
        self.user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user32.GetAncestor.restype = wintypes.HWND
        child = self.user32.WindowFromPoint(wintypes.POINT(x, y))
        return int(self.user32.GetAncestor(child, 2) or child or 0)  # GA_ROOT

    def focus(self, hwnd, check=None):
        check = check or (lambda: None)
        check()
        target = self.window(hwnd)
        if not target:
            return False
        original = self.foreground()
        self.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        self.user32.SetForegroundWindow(hwnd)
        for _ in range(10):
            check()
            current = self.foreground()
            if current and current["hwnd"] == hwnd and current["pid"] == target["pid"]:
                return True
            time.sleep(0.02)
        # A Qt worker does not own its GUI thread's input queue. Attach queues
        # briefly for a deliberate focus action, then always detach. This uses
        # no synthetic Alt press and leaves Windows' foreground/UIPI checks in
        # effect. If another application took over meanwhile, do not retarget.
        current = self.foreground()
        check()
        if current != original or self.window(hwnd) != target:
            return False
        own_thread = self.kernel32.GetCurrentThreadId()
        target_thread = self.user32.GetWindowThreadProcessId(hwnd, None)
        foreground_thread = (self.user32.GetWindowThreadProcessId(current["hwnd"], None)
                             if current else 0)
        message = wintypes.MSG()
        self.user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)  # Ensure a message queue.
        attached = []
        try:
            for thread_id in dict.fromkeys((target_thread, foreground_thread)):
                check()
                if thread_id and thread_id != own_thread:
                    if not self.user32.AttachThreadInput(own_thread, thread_id, True):
                        return False
                    attached.append(thread_id)
            self.user32.BringWindowToTop(hwnd)
            check()
            self.user32.SetForegroundWindow(hwnd)
            for _ in range(10):
                check()
                current = self.foreground()
                if current and current["hwnd"] == hwnd and current["pid"] == target["pid"]:
                    return True
                time.sleep(0.02)
            return False
        finally:
            for thread_id in reversed(attached):
                self.user32.AttachThreadInput(own_thread, thread_id, False)

    def type_unicode(self, text, check):
        # Used when the clipboard is locked or contains formats that cannot be
        # copied safely. Its contents then remain entirely untouched.
        class MouseInput(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class KeyInput(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        class HardwareInput(ctypes.Structure):
            _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

        class InputUnion(ctypes.Union):
            _fields_ = [("mi", MouseInput), ("ki", KeyInput), ("hi", HardwareInput)]

        class Input(ctypes.Structure):
            _anonymous_ = ("value",)
            _fields_ = [("type", wintypes.DWORD), ("value", InputUnion)]

        self.user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
        encoded = text.encode("utf-16-le")
        for offset in range(0, len(encoded), 2):
            check()
            unit = int.from_bytes(encoded[offset:offset + 2], "little")
            events = (Input * 2)(Input(type=1, ki=KeyInput(wScan=unit, dwFlags=4)),
                                 Input(type=1, ki=KeyInput(wScan=unit, dwFlags=6)))
            if self.user32.SendInput(2, events, ctypes.sizeof(Input)) != 2:
                raise ActionError("Windows blocked keyboard input to this application.")


class _WindowsClipboard:
    """Preserve every copyable clipboard format, including HTML and file lists."""

    _HANDLE_FORMATS = {2, 3, 9, 14, 0x80, 0x82, 0x83, 0x8E}

    def __init__(self):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32.OpenClipboard.argtypes = [wintypes.HWND]
        self.user32.GetClipboardData.argtypes = [wintypes.UINT]
        self.user32.GetClipboardData.restype = wintypes.HANDLE
        self.user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        self.user32.SetClipboardData.restype = wintypes.HANDLE
        self.kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self.kernel32.GlobalAlloc.restype = wintypes.HANDLE
        self.kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
        self.kernel32.GlobalLock.restype = ctypes.c_void_p
        self.kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
        self.kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
        self.kernel32.GlobalSize.restype = ctypes.c_size_t
        self.kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
        self.user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

    def _open(self):
        for _ in range(10):
            if self.user32.OpenClipboard(None):
                return
            time.sleep(0.02)
        raise ClipboardUnavailable("Clipboard is busy.")

    def _snapshot(self):
        result = []
        fmt = self.user32.EnumClipboardFormats(0)
        while fmt:
            if fmt in self._HANDLE_FORMATS or len(result) >= 100:
                raise ClipboardUnavailable("Clipboard contains a noncopyable format.")
            handle = self.user32.GetClipboardData(fmt)
            size = self.kernel32.GlobalSize(handle) if handle else 0
            if not size or size > 64 * 1024 * 1024:
                raise ClipboardUnavailable("Clipboard data cannot be preserved safely.")
            address = self.kernel32.GlobalLock(handle)
            if not address:
                raise ClipboardUnavailable("Clipboard data cannot be read.")
            try:
                result.append((fmt, ctypes.string_at(address, size)))
            finally:
                self.kernel32.GlobalUnlock(handle)
            fmt = self.user32.EnumClipboardFormats(fmt)
        return result

    def _set(self, fmt, data):
        handle = self.kernel32.GlobalAlloc(2, len(data))  # GMEM_MOVEABLE
        if not handle:
            raise ClipboardUnavailable("Clipboard allocation failed.")
        address = self.kernel32.GlobalLock(handle)
        if not address:
            self.kernel32.GlobalFree(handle)
            raise ClipboardUnavailable("Clipboard allocation failed.")
        ctypes.memmove(address, data, len(data))
        self.kernel32.GlobalUnlock(handle)
        if not self.user32.SetClipboardData(fmt, handle):
            self.kernel32.GlobalFree(handle)
            raise ClipboardUnavailable("Clipboard write failed.")

    def paste(self, text, keyboard, check):
        self._open()
        snapshot = None
        modified = False
        sequence = None
        try:
            snapshot = self._snapshot()  # Never empty clipboard until preservation succeeds.
            check()
            if not self.user32.EmptyClipboard():
                raise ClipboardUnavailable("Clipboard could not be opened for writing.")
            modified = True
            self._set(13, (text + "\0").encode("utf-16-le"))  # CF_UNICODETEXT
            sequence = self.user32.GetClipboardSequenceNumber()
        except BaseException:
            if modified and snapshot is not None:
                self.user32.EmptyClipboard()
                for fmt, data in snapshot:
                    self._set(fmt, data)
            raise
        finally:
            self.user32.CloseClipboard()
        try:
            check()
            keyboard.keyDown("ctrl")
            try:
                check()
                keyboard.press("v")
            finally:
                keyboard.keyUp("ctrl")
            time.sleep(0.2)  # Give the target message loop time to consume CF_UNICODETEXT.
        finally:
            try:
                self._open()
                try:
                    # Respect a clipboard change made by the user while the paste ran.
                    if self.user32.GetClipboardSequenceNumber() == sequence:
                        self.user32.EmptyClipboard()
                        for fmt, data in snapshot:
                            self._set(fmt, data)
                finally:
                    self.user32.CloseClipboard()
            except ClipboardUnavailable as error:
                # A paste may already have happened. Never fall back to typing
                # here, which would silently insert the same command twice.
                raise ActionError("Input was sent, but Windows blocked clipboard restoration.") from error


class WindowsAutomation:
    """One native desktop driver, with injectable dependencies for safe tests."""

    _ARGS = {
        "open_app": {"app", "path"}, "focus_window": {"title"},
        "type_text": {"text"}, "press_key": {"keys"},
        "click": {"control_id", "x", "y"}, "scroll": {"amount"},
        "wait": {"seconds"}, "read_screen": set(), "done": set(),
        "ask_user": {"question"},
    }
    _KEYS = {"enter", "tab", "escape", "esc", "backspace", "delete", "space",
             "up", "down", "left", "right", "home", "end", "pageup", "pagedown",
             "ctrl", "alt", "shift", "win", "winleft", "winright"}
    _KEYS.update("abcdefghijklmnopqrstuvwxyz0123456789")
    _KEYS.update(f"f{n}" for n in range(1, 13))

    def __init__(self, *, native=None, keyboard=None, clipboard=None, own_pid=None):
        self._native = native if native is not None else _NativeDesktop()
        self._keyboard = keyboard
        self._clipboard = clipboard
        self._own_pid = os.getpid() if own_pid is None else own_pid
        self._paused = threading.Event()
        self._generation = 0
        self._controls = {}
        self._observed_windows = {}
        self._target = None
        self._last_screen = self._native.screen()

    def request_pause(self):
        self._paused.set()

    def clear_pause(self):
        self._paused.clear()

    def _check_pause(self):
        if self._paused.is_set():
            raise PausedError("Automation is paused. Resume it before continuing.")

    def _keys(self):
        if self._keyboard is None:
            import pyautogui
            pyautogui.FAILSAFE = True
            pyautogui.PAUSE = 0.04
            self._keyboard = pyautogui
        return self._keyboard

    def is_buddy_foreground(self):
        return self._native.foreground_pid() == self._own_pid

    def restore_target(self, hwnd):
        saved = self._observed_windows.get(hwnd)
        if self._target and self._target["hwnd"] == hwnd:
            saved = self._target
        current = self._native.window(hwnd)
        if not saved or not current or current["pid"] != saved["pid"] or current["pid"] == self._own_pid:
            return False
        return self._native.focus(hwnd, self._check_pause)

    def _require_target(self):
        self._check_pause()
        if self._target is None:
            raise ActionError("Observe or focus a target application before sending input.")
        current = self._native.foreground()
        if current and current["pid"] == self._own_pid:
            if not self.restore_target(self._target["hwnd"]):
                raise ActionError("Windows could not restore the target application.")
            current = self._native.foreground()
        if not current or current["hwnd"] != self._target["hwnd"] or current["pid"] != self._target["pid"]:
            raise ActionError("The foreground application changed. Observe it again before continuing.")
        for key in ("executable", "class_name"):
            if key in self._target and str(current.get(key, "")).casefold() != str(self._target[key]).casefold():
                raise ActionError("The foreground application's identity changed. Observe it again before continuing.")
        if self._unsafe_title(current.get("title", "")):
            raise ActionError("Typing into a terminal, command prompt, or Run dialog is disabled in this MVP.")
        return current

    @staticmethod
    def _unsafe_title(title):
        value = title.casefold()
        return value == "run" or any(item in value for item in (
            "powershell", "command prompt", "windows terminal", "administrator: cmd", "cmd.exe"))

    def _uia_controls(self, window):
        from pywinauto import Desktop
        with _com_apartment():
            root = Desktop(backend="uia").window(handle=window["hwnd"]).wrapper_object()
            result = []
            if window.get("class_name") in {"Chrome_WidgetWin_1", "MozillaWindowClass"}:
                # Web inputs can sit below the desktop traversal depth. Fetch
                # native descendants once and cap before creating wrappers;
                # parent-depth filtering also races with changing web pages.
                wrappers = [root.backend.generic_wrapper_class(info)
                            for info in root.element_info.descendants()[:200]]
            else:
                wrappers = root.descendants(depth=8)[:200]
            for wrapper in wrappers:
                try:
                    if not wrapper.is_visible() or not wrapper.is_enabled():
                        continue
                    info = wrapper.element_info
                    rect = info.rectangle
                    if rect.right <= rect.left or rect.bottom <= rect.top:
                        continue
                    runtime_id = tuple(info.runtime_id or ())
                    result.append({"name": info.name[:300], "control_type": info.control_type,
                                   "has_keyboard_focus": bool(wrapper.has_keyboard_focus()),
                                   "automation_id": info.automation_id,
                                   "hwnd": int(info.handle or 0), "pid": window["pid"],
                                   "window_hwnd": window["hwnd"], "runtime_id": runtime_id,
                                   "bounds": {"left": rect.left, "top": rect.top,
                                              "right": rect.right, "bottom": rect.bottom}})
                except Exception:
                    continue
            return result

    def observe(self, include_screenshot=False, include_controls=True):
        self._generation += 1
        self._controls.clear()
        windows = [window for window in self._native.windows()
                   if window["pid"] != self._own_pid][:50]
        self._observed_windows = {window["hwnd"]: window for window in windows}
        foreground = self._native.foreground()
        if foreground and foreground["pid"] == self._own_pid:
            foreground = None
        elif foreground:
            self._target = foreground.copy()
        screen = self._native.screen()
        self._last_screen = screen
        observation = {"windows": windows, "foreground": foreground,
                       "controls": [], "screen": screen, "uia_available": True}
        if foreground and include_controls:
            try:
                for index, control in enumerate(self._uia_controls(foreground)):
                    identifier = f"s{self._generation}_c{index}"
                    self._controls[identifier] = control
                    observation["controls"].append({"id": identifier, "control_id": identifier,
                                                    **{key: value for key, value in control.items()
                                                       if key != "runtime_id"}})
            except Exception as error:
                observation["uia_available"] = False
                observation["uia_error"] = f"UI Automation unavailable: {type(error).__name__}"
        if include_screenshot:
            try:
                from PIL import ImageGrab
                screenshot = ImageGrab.grab(all_screens=True)
                buffer = io.BytesIO()
                screenshot.save(buffer, format="PNG")
                observation["screenshot_base64"] = base64.b64encode(buffer.getvalue()).decode("ascii")
            except Exception as error:
                observation["screenshot_error"] = f"Screenshot unavailable: {type(error).__name__}"
        return observation

    @staticmethod
    def _number(value, name, *, integer=False):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ActionError(f"{name} must be a finite number.")
        if integer and not isinstance(value, int):
            raise ActionError(f"{name} must be an integer.")
        return value

    def _validate(self, action):
        if not isinstance(action, dict):
            raise ActionError("Action must be an object.")
        name, args = action.get("action"), action.get("args", {})
        if not isinstance(name, str) or name not in self._ARGS:
            raise ActionError("Unknown action. Shell and code execution are not supported.")
        if not isinstance(args, dict) or set(args) - self._ARGS[name]:
            raise ActionError(f"Invalid arguments for {name}.")
        if "explanation" in action and not isinstance(action["explanation"], str):
            raise ActionError("Action explanation must be text.")
        if name == "open_app":
            if len(args) != 1 or not isinstance(args.get("app", args.get("path")), str):
                raise ActionError("open_app needs one app name or executable path.")
            app = args.get("app", args.get("path", "")).strip()
            if not app or len(app) > 4096 or any(ch in app for ch in "\r\n\0"):
                raise ActionError("Invalid application name or path.")
        elif name == "focus_window":
            if not isinstance(args.get("title"), str) or not args["title"].strip():
                raise ActionError("focus_window needs a nonempty title.")
        elif name == "type_text":
            if not isinstance(args.get("text"), str) or len(args["text"]) > 20000 or "\0" in args["text"]:
                raise ActionError("type_text needs text of at most 20,000 characters without NUL.")
        elif name == "press_key":
            keys = args.get("keys")
            if not isinstance(keys, list) or not 1 <= len(keys) <= 4:
                raise ActionError("press_key needs an array of one to four allowed keys.")
            if any(not isinstance(key, str) or key.casefold() not in self._KEYS for key in keys):
                raise ActionError("Unknown keyboard key.")
            normalized = {key.casefold() for key in keys}
            if normalized.intersection({"win", "winleft", "winright"}) and normalized.intersection({"r", "x"}):
                raise ActionError("Opening Run or administrative command shortcuts is disabled.")
            if len(normalized) != len(keys):
                raise ActionError("Repeated keys in a shortcut are not allowed.")
        elif name == "click":
            if "control_id" in args:
                if len(args) != 1 or not isinstance(args["control_id"], str) or args["control_id"] not in self._controls:
                    raise ActionError("Unknown or expired control identifier. Observe the screen again.")
            else:
                if set(args) != {"x", "y"}:
                    raise ActionError("click needs control_id or both x and y coordinates.")
                x = self._number(args["x"], "x", integer=True)
                y = self._number(args["y"], "y", integer=True)
                self._check_coordinates(x, y)
        elif name == "scroll":
            amount = self._number(args.get("amount"), "amount", integer=True)
            if not -20 <= amount <= 20 or amount == 0:
                raise ActionError("Scroll amount must be between -20 and 20 and nonzero.")
        elif name == "wait":
            seconds = self._number(args.get("seconds"), "seconds")
            if not 0 <= seconds <= 5:
                raise ActionError("Wait must be between 0 and 5 seconds.")
        elif name == "ask_user":
            if not isinstance(args.get("question"), str) or not args["question"].strip():
                raise ActionError("ask_user needs a question.")
        return name, args

    def _check_coordinates(self, x, y):
        screen = self._last_screen
        if not (screen["left"] <= x < screen["right"] and screen["top"] <= y < screen["bottom"]):
            raise ActionError("Click is outside the observed desktop bounds.")

    def _open_app(self, app):
        aliases = {"notepad": "notepad.exe", "calculator": "calc.exe",
                   "explorer": "explorer.exe", "paint": "mspaint.exe"}
        alias = app.casefold()
        if alias == "browser":
            self._check_launch_pause()
            if not webbrowser.open("about:blank", new=1):
                raise ActionError("No default browser could be opened.")
            return {"app": "browser"}
        if alias == "chrome":
            executable = _find_chrome_executable()
            if executable is None:
                raise ActionError("Google Chrome is not installed or could not be located. Use the browser app to open your default browser.")
            before = {window["hwnd"] for window in self._native.windows()}
            self._check_launch_pause()
            process = subprocess.Popen([str(executable), "--new-window", "about:blank"], shell=False)
            window = self._verify_launched_window(executable, before)
            return {"app": "chrome", "pid": window["pid"], "launch_pid": process.pid,
                    "hwnd": window["hwnd"], "executable": str(executable), "verified": True}
        if alias in aliases:
            system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
            executable = system_root / ("explorer.exe" if alias == "explorer" else f"System32/{aliases[alias]}")
            before = {window["hwnd"] for window in self._native.windows()}
        else:
            executable = Path(app)
            if not executable.is_absolute() or executable.suffix.casefold() != ".exe" or not executable.is_file():
                raise ActionError("Use a built-in app name or an existing absolute .exe path, without arguments.")
            stem = executable.stem.casefold()
            if stem in {"cmd", "powershell", "pwsh", "wscript", "cscript", "mshta", "rundll32", "regsvr32", "bash", "wsl"}:
                raise ActionError("Command interpreters and script hosts are disabled in this MVP.")
        self._check_launch_pause()
        process = subprocess.Popen([str(executable)], shell=False)
        if alias in aliases:
            window = self._verify_launched_builtin(alias, before)
            if window:
                return {"app": app, "pid": window["pid"], "launch_pid": process.pid,
                        "hwnd": window["hwnd"], "verified": True}
        return {"app": app, "pid": process.pid}

    def _check_launch_pause(self):
        try:
            self._check_pause()
        except PausedError as error:
            error.executed = False
            raise

    def _verify_launched_builtin(self, alias, before_handles, timeout=3.0):
        """Optional evidence for basic launches; metadata failure never fabricates it."""
        deadline = time.monotonic() + timeout
        while True:
            windows = self._native.windows()
            for window in windows:
                if (window["hwnd"] not in before_handles and window["pid"] != self._own_pid
                        and _matches_builtin_window(alias, window)):
                    return window
            # Injectable/older adapters may have no native identity metadata.
            # Preserve their original launch result instead of waiting on data
            # that cannot support a verified completion.
            if not any("executable" in window and "class_name" in window for window in windows):
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(0.1, remaining))

    def _verify_launched_window(self, executable, before_handles, timeout=10.0):
        """After launch, collect read-only evidence even if input is paused."""
        expected = os.path.normcase(os.path.normpath(str(executable)))
        deadline = time.monotonic() + timeout
        while True:
            for window in self._native.windows():
                image = window.get("executable", "")
                if (window["hwnd"] not in before_handles and window["pid"] != self._own_pid
                        and image and os.path.normcase(os.path.normpath(image)) == expected):
                    return window
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ActionError("Chrome was started, but no new Chrome window could be verified. It may have been blocked or redirected; check the desktop and retry.")
            time.sleep(min(0.1, remaining))

    def _fresh_control(self, identifier):
        saved = self._controls[identifier]
        window = self._native.window(saved["window_hwnd"])
        if not window or window["pid"] != saved["pid"]:
            raise ActionError("The observed control's application is no longer available.")
        try:
            candidates = self._uia_controls(window)
        except Exception as error:
            raise ActionError("The control could not be verified. Observe again or use coordinates.") from error
        for control in candidates:
            if saved["runtime_id"]:
                matches = control["runtime_id"] == saved["runtime_id"]
            else:
                matches = bool(saved["hwnd"]) and all(control[key] == saved[key]
                    for key in ("hwnd", "automation_id", "control_type", "name"))
            if matches:
                # A layout shift invalidates the click rather than silently retargeting it.
                if control["bounds"] != saved["bounds"]:
                    raise ActionError("The control moved since observation. Observe the screen again.")
                return control
        raise ActionError("The observed control no longer exists. Observe the screen again.")

    def execute(self, action):
        name = action.get("action", "unknown") if isinstance(action, dict) else "unknown"
        started = False
        try:
            name, args = self._validate(action)
            self._check_pause()
            started = True
            details = {}
            if name == "read_screen":
                details["observation"] = self.observe()
            elif name == "open_app":
                details = self._open_app(args.get("app", args.get("path")).strip())
            elif name == "focus_window":
                title = args["title"].strip().casefold()
                windows = [window for window in self._native.windows() if window["pid"] != self._own_pid]
                exact = [window for window in windows if window["title"].casefold() == title]
                matches = exact or [window for window in windows if title in window["title"].casefold()]
                if len(matches) != 1:
                    raise ActionError("Window title is missing or ambiguous. Use its full observed title.")
                self._check_pause()
                if not self._native.focus(matches[0]["hwnd"], self._check_pause):
                    raise ActionError("Windows could not bring that application to the foreground.")
                self._target = matches[0].copy()
                self._controls.clear()
                details["hwnd"] = self._target["hwnd"]
            elif name in {"type_text", "press_key", "click", "scroll"}:
                target = self._require_target()
                keyboard = self._keys()
                if name == "type_text":
                    if self._clipboard is None:
                        self._clipboard = _WindowsClipboard()
                    try:
                        self._clipboard.paste(args["text"], keyboard, self._require_target)
                        details["input_method"] = "clipboard"
                    except ClipboardUnavailable:
                        self._native.type_unicode(args["text"], self._require_target)
                        details["input_method"] = "unicode_keyboard"
                elif name == "press_key":
                    keys = [key.casefold() for key in args["keys"]]
                    keys = ["winleft" if key == "win" else key for key in keys]
                    held = []
                    try:
                        for key in keys[:-1]:
                            self._require_target()
                            keyboard.keyDown(key)
                            held.append(key)
                        self._require_target()
                        keyboard.press(keys[-1])
                    finally:
                        for key in reversed(held):
                            keyboard.keyUp(key)
                elif name == "click":
                    if "control_id" in args:
                        control = self._fresh_control(args["control_id"])
                        if control["window_hwnd"] != target["hwnd"]:
                            raise ActionError("The control is not in the foreground target application.")
                        rect = control["bounds"]
                        x, y = (rect["left"] + rect["right"]) // 2, (rect["top"] + rect["bottom"]) // 2
                    else:
                        x, y = args["x"], args["y"]
                    self._check_coordinates(x, y)
                    self._require_target()
                    rect = target["bounds"]
                    if not (rect["left"] <= x < rect["right"] and rect["top"] <= y < rect["bottom"]):
                        raise ActionError("The click is outside the foreground target window.")
                    if self._native.window_at(x, y) != target["hwnd"]:
                        raise ActionError("Another window covers the click target. Observe the screen again.")
                    keyboard.click(x=x, y=y)
                elif name == "scroll":
                    self._require_target()
                    keyboard.scroll(args["amount"])
            elif name == "wait":
                if self._paused.wait(args["seconds"]):
                    self._check_pause()
            elif name == "ask_user":
                details["question"] = args["question"]
            return {"ok": True, "action": name, **details}
        except PausedError as error:
            return {"ok": False, "action": name, "paused": True,
                    "executed": getattr(error, "executed", None if started else False),
                    "error": str(error)}
        except Exception as error:
            return {"ok": False, "action": name, "executed": None if started else False,
                    "error": str(error)}


class InputMonitor:
    """Low-level hooks report physical activity; synthetic input is ignored."""

    _KEY_MESSAGES = {0x100, 0x101, 0x104, 0x105}  # Key and system-key down/up.
    _MOUSE_MESSAGES = {0x200, 0x201, 0x202, 0x204, 0x205, 0x207, 0x208,
                       0x20A, 0x20B, 0x20C, 0x20E}  # Move, button down/up, wheels.

    def __init__(self, on_input: Callable[[], None]):
        self.on_input = on_input
        self._thread = None
        self._thread_id = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._suppressed = threading.Event()
        self._state_user32 = None
        self._state_query = None
        self.error = None

    def input_held(self) -> bool:
        """Fail-safe aggregate state for resuming after physical input goes idle.

        Only a boolean is retained. This includes mouse buttons and modifiers,
        including a key held before the hooks started; no keystrokes are logged.
        """
        if (self.error or os.name != "nt" or self._stop.is_set() or self._suppressed.is_set()
                or not self._ready.is_set() or not self._thread or not self._thread.is_alive()):
            return True
        try:
            if self._state_query is None:
                self._state_user32 = ctypes.WinDLL("user32", use_last_error=True)
                self._state_query = self._state_user32.GetAsyncKeyState
                self._state_query.argtypes = [ctypes.c_int]
                self._state_query.restype = ctypes.c_short
            # The high bit is the current state; the low bit is unreliable and
            # says only that the key was pressed since a previous query.
            return any(self._state_query(virtual_key) & 0x8000 for virtual_key in range(1, 256))
        except Exception:
            self.error = "Physical input state is unavailable; automatic resume remains paused."
            return True

    def set_suppressed(self, value):
        if value:
            self._suppressed.set()
        else:
            self._suppressed.clear()

    def _dispatch(self, kind, flags, message):
        injected = flags & (0x12 if kind == "keyboard" else 0x03)
        messages = self._KEY_MESSAGES if kind == "keyboard" else self._MOUSE_MESSAGES
        if injected or message not in messages or self._suppressed.is_set() or self._stop.is_set():
            return False
        try:
            self.on_input()
        except Exception:
            # Exceptions must not escape the hook, but a lost timestamp update
            # must never let the idle timer silently resume automation.
            self.error = "Physical input reporting is unavailable; automatic resume remains paused."
        return True

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        if os.name != "nt":
            self.error = "Physical input monitoring requires Windows."
            return
        self._stop.clear()
        self._ready.clear()
        self.error = None
        self._thread = threading.Thread(target=self._run, name="buddy-input-monitor", daemon=True)
        self._thread.start()
        self._ready.wait(2)

    def _run(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._thread_id = kernel32.GetCurrentThreadId()
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, callback_type, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HANDLE
        user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        class KeyboardData(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        class MouseData(ctypes.Structure):
            _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        @callback_type
        def keyboard_hook(code, message, pointer):
            if code >= 0:
                data = ctypes.cast(pointer, ctypes.POINTER(KeyboardData)).contents
                self._dispatch("keyboard", data.flags, message)
            return user32.CallNextHookEx(None, code, message, pointer)

        @callback_type
        def mouse_hook(code, message, pointer):
            if code >= 0:
                data = ctypes.cast(pointer, ctypes.POINTER(MouseData)).contents
                self._dispatch("mouse", data.flags, message)
            return user32.CallNextHookEx(None, code, message, pointer)

        hooks = []
        try:
            module = kernel32.GetModuleHandleW(None)
            for hook_id, callback in ((13, keyboard_hook), (14, mouse_hook)):
                handle = user32.SetWindowsHookExW(hook_id, callback, module, 0)
                if not handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                hooks.append(handle)
            self._ready.set()
            message = wintypes.MSG()
            # PeekMessage creates the queue before stop() can post WM_QUIT.
            user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            while not self._stop.is_set():
                status = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if status <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except Exception as error:
            self.error = f"Physical input monitoring unavailable: {error}"
            self._ready.set()
        finally:
            for handle in hooks:
                user32.UnhookWindowsHookEx(handle)
            self._thread_id = None

    def stop(self):
        self._stop.set()
        if self._thread_id and os.name == "nt":
            ctypes.WinDLL("user32").PostThreadMessageW(self._thread_id, 0x12, 0, 0)  # WM_QUIT
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)


if __name__ == "__main__":
    # Read-only integration smoke: no mouse movement, typing, or applications opened.
    import json
    print(json.dumps(WindowsAutomation().observe(), ensure_ascii=False, indent=2))
