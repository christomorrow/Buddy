"""Validation and handoff tests. No test sends input to the real desktop."""

import ctypes
from ctypes import wintypes
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from buddy.automation import (ActionError, ClipboardUnavailable, InputMonitor,
                              PausedError, WindowsAutomation, _find_chrome_executable,
                              _matches_builtin_window, _NativeDesktop, _WindowsClipboard)


class FakeDesktop:
    def __init__(self):
        self.items = {
            10: {"hwnd": 10, "title": "Scratch - Notepad", "pid": 77,
                 "bounds": {"left": 0, "top": 0, "right": 800, "bottom": 600}},
            20: {"hwnd": 20, "title": "Buddy", "pid": 999,
                 "bounds": {"left": 800, "top": 0, "right": 1200, "bottom": 600}},
            30: {"hwnd": 30, "title": "Other application", "pid": 88,
                 "bounds": {"left": 0, "top": 0, "right": 800, "bottom": 600}},
        }
        self.current = 10
        self.point_window = 10
        self.focus_calls = []
        self.unicode_calls = []

    def window(self, hwnd):
        return self.items.get(hwnd)

    def windows(self):
        return list(self.items.values())

    def foreground(self):
        return self.window(self.current)

    def foreground_pid(self):
        current = self.items.get(self.current)
        return current["pid"] if current else None

    def screen(self):
        return {"x": 0, "y": 0, "width": 1200, "height": 600,
                "left": 0, "top": 0, "right": 1200, "bottom": 600}

    def focus(self, hwnd, check=None):
        if check:
            check()
        self.focus_calls.append(hwnd)
        self.current = hwnd
        return True

    def window_at(self, x, y):
        return self.point_window

    def type_unicode(self, text, check):
        check()
        self.unicode_calls.append(text)


class FakeKeyboard:
    def __init__(self):
        self.calls = []
        self.on_down = None
        self.on_press = None

    def keyDown(self, key):
        self.calls.append(("down", key))
        if self.on_down:
            self.on_down(key)

    def keyUp(self, key):
        self.calls.append(("up", key))

    def press(self, key):
        self.calls.append(("press", key))
        if self.on_press:
            self.on_press(key)

    def click(self, **kwargs):
        self.calls.append(("click", kwargs))

    def scroll(self, amount):
        self.calls.append(("scroll", amount))


class FakeClipboard:
    def __init__(self, busy=False):
        self.busy = busy
        self.texts = []

    def paste(self, text, keyboard, check):
        check()
        if self.busy:
            raise ClipboardUnavailable()
        self.texts.append(text)


class Driver(WindowsAutomation):
    def __init__(self):
        self.native = FakeDesktop()
        self.keys = FakeKeyboard()
        self.clipboard = FakeClipboard()
        self.controls = [{"name": "Edit", "control_type": "Edit", "automation_id": "editor",
                          "hwnd": 12, "pid": 77, "window_hwnd": 10, "runtime_id": (42, 12),
                          "bounds": {"left": 10, "top": 20, "right": 110, "bottom": 80}}]
        self.uia_error = False
        super().__init__(native=self.native, keyboard=self.keys,
                         clipboard=self.clipboard, own_pid=999)

    def _uia_controls(self, window):
        if self.uia_error:
            raise RuntimeError("UIA offline")
        return [{**item, "bounds": item["bounds"].copy()} for item in self.controls]


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.driver = Driver()
        self.observation = self.driver.observe()

    def action(self, name, **args):
        return self.driver.execute({"action": name, "args": args, "explanation": "Test"})

    def test_unknown_tools_and_shell_are_rejected_without_side_effects(self):
        for name in ("shell", "powershell", "exec", "run_code", "typewrite", None):
            with self.subTest(name=name):
                self.assertFalse(self.action(name, command="echo nope")["ok"])
        self.assertEqual(self.driver.keys.calls, [])

    def test_argument_types_extras_and_bounds(self):
        invalid = [
            ("click", {"x": -1, "y": 10}), ("click", {"x": 1200, "y": 10}),
            ("click", {"x": 1.0, "y": 10}), ("click", {"x": True, "y": 10}),
            ("click", {"x": 1, "y": 10, "double": True}),
            ("click", {"x": 1}), ("scroll", {"amount": 100}),
            ("scroll", {"amount": "2"}), ("wait", {"seconds": 6}),
            ("wait", {"seconds": float("nan")}), ("wait", {"seconds": float("inf")}),
            ("type_text", {"text": 100}), ("type_text", {"text": "a\0b"}),
            ("type_text", {"text": "x" * 20001}), ("read_screen", {"foo": True}),
            ("press_key", {"keys": "ctrl+v"}), ("press_key", {"keys": ["ctrl", "unknown"]}),
            ("press_key", {"keys": ["ctrl", "ctrl"]}), ("press_key", {"keys": ["win", "r"]}),
            ("open_app", {"app": "notepad", "path": "a.exe"}),
        ]
        for name, args in invalid:
            with self.subTest(name=name, args=args):
                self.assertFalse(self.action(name, **args)["ok"])
        self.assertEqual(self.driver.keys.calls, [])

    def test_observation_excludes_buddy_and_exposes_controls(self):
        self.assertEqual([window["hwnd"] for window in self.observation["windows"]], [10, 30])
        self.assertEqual(self.observation["foreground"]["hwnd"], 10)
        self.assertEqual(self.observation["controls"][0]["id"], "s1_c0")
        self.assertNotIn("runtime_id", self.observation["controls"][0])

    def test_buddy_foreground_check_never_collects_window_metadata(self):
        self.driver.native.foreground = Mock(side_effect=AssertionError("Full metadata can wait for the GUI thread"))
        self.driver.native.window = Mock(side_effect=AssertionError("Window title queries are forbidden here"))
        self.driver.native.current = 20
        self.assertTrue(self.driver.is_buddy_foreground())
        self.driver.native.current = 10
        self.assertFalse(self.driver.is_buddy_foreground())
        self.driver.native.current = 0
        self.assertFalse(self.driver.is_buddy_foreground())
        self.driver.native.foreground.assert_not_called()
        self.driver.native.window.assert_not_called()

    def test_controls_expire_at_next_observation(self):
        old = self.observation["controls"][0]["id"]
        self.driver.observe()
        self.assertFalse(self.action("click", control_id=old)["ok"])
        self.assertEqual(self.driver.keys.calls, [])

    def test_observation_can_skip_controls_and_pixels_without_losing_native_metadata(self):
        self.driver.native.items[10].update(executable=r"C:\Windows\System32\notepad.exe",
                                            class_name="Notepad", package_family="")
        with patch.object(self.driver, "_uia_controls") as controls, patch("PIL.ImageGrab.grab") as capture:
            observation = self.driver.observe(include_screenshot=False, include_controls=False)
        controls.assert_not_called()
        capture.assert_not_called()
        self.assertEqual(observation["foreground"], self.driver.native.items[10])
        self.assertEqual(observation["windows"], [self.driver.native.items[10], self.driver.native.items[30]])
        self.assertEqual(observation["screen"], self.driver.native.screen())
        self.assertEqual(observation["controls"], [])
        self.assertNotIn("screenshot_base64", observation)

    def test_observation_without_controls_invalidates_old_ids_and_next_scan_restores_controls(self):
        old = self.observation["controls"][0]["id"]
        with patch.object(self.driver, "_uia_controls", wraps=self.driver._uia_controls) as controls:
            self.driver.observe(include_controls=False)
            controls.assert_not_called()
            self.assertFalse(self.action("click", control_id=old)["ok"])
            self.assertEqual(self.driver.keys.calls, [])
            fresh = self.driver.observe()
        controls.assert_called_once()
        current = fresh["controls"][0]["id"]
        self.assertNotEqual(current, old)
        self.assertTrue(self.action("click", control_id=current)["ok"])
        self.assertEqual(self.driver.keys.calls, [("click", {"x": 60, "y": 50})])

    def test_control_click_verified_and_uses_center(self):
        self.assertTrue(self.action("click", control_id="s1_c0")["ok"])
        self.assertEqual(self.driver.keys.calls, [("click", {"x": 60, "y": 50})])

    def test_layout_shift_and_disappeared_controls_reject_click(self):
        self.driver.controls[0]["bounds"]["left"] += 10
        self.assertFalse(self.action("click", control_id="s1_c0")["ok"])
        self.driver.controls.clear()
        self.assertFalse(self.action("click", control_id="s1_c0")["ok"])
        self.assertEqual(self.driver.keys.calls, [])

    def test_reused_window_handle_with_different_process_rejected(self):
        self.driver.native.items[10] = {**self.driver.native.items[10], "pid": 123}
        self.assertFalse(self.action("click", control_id="s1_c0")["ok"])

    def test_coordinate_click_cannot_target_other_window(self):
        self.assertFalse(self.action("click", x=900, y=50)["ok"])
        self.driver.native.point_window = 30
        self.assertFalse(self.action("click", x=50, y=50)["ok"])
        self.assertEqual(self.driver.keys.calls, [])

    def test_foreground_change_rejects_typing(self):
        self.driver.native.current = 30
        self.assertFalse(self.action("type_text", text="Scratch only")["ok"])
        self.assertEqual(self.driver.clipboard.texts, [])

    def test_approval_focus_restores_only_known_target(self):
        self.driver.native.current = 20
        self.driver.observe()
        self.assertTrue(self.action("type_text", text="Scratch only")["ok"])
        self.assertEqual(self.driver.native.focus_calls, [10])
        self.assertEqual(self.driver.clipboard.texts, ["Scratch only"])
        self.assertFalse(self.driver.restore_target(123456))

    def test_terminal_typing_disabled(self):
        self.driver.native.items[10]["title"] = "Administrator: Windows PowerShell"
        self.assertFalse(self.action("type_text", text="Remove-Item")["ok"])
        self.assertEqual(self.driver.clipboard.texts, [])

    def test_unicode_text_and_clipboard_fallback(self):
        text = "Hello 世界 — café 😀"
        result = self.action("type_text", text=text)
        self.assertEqual(result["input_method"], "clipboard")
        self.assertEqual(self.driver.clipboard.texts, [text])
        self.driver.clipboard.busy = True
        result = self.action("type_text", text=text)
        self.assertEqual(result["input_method"], "unicode_keyboard")
        self.assertEqual(self.driver.native.unicode_calls, [text])

    def test_pause_prevents_input_until_explicit_resume(self):
        self.driver.request_pause()
        for action, args in (("click", {"x": 30, "y": 30}),
                             ("type_text", {"text": "test"}), ("open_app", {"app": "notepad"})):
            self.assertTrue(self.action(action, **args)["paused"])
        self.assertEqual(self.driver.keys.calls, [])
        self.driver.clear_pause()
        self.assertTrue(self.action("click", x=30, y=30)["ok"])

    def test_pause_during_shortcut_releases_held_key(self):
        self.driver.keys.on_down = lambda key: self.driver.request_pause()
        result = self.action("press_key", keys=["ctrl", "a"])
        self.assertTrue(result["paused"])
        self.assertEqual(self.driver.keys.calls, [("down", "ctrl"), ("up", "ctrl")])

    def test_wait_is_interruptible(self):
        timer = threading.Timer(0.03, self.driver.request_pause)
        timer.start()
        started = time.monotonic()
        result = self.action("wait", seconds=3)
        timer.join()
        self.assertTrue(result["paused"])
        self.assertLess(time.monotonic() - started, 1)

    def test_uia_failure_keeps_native_observation(self):
        self.driver.uia_error = True
        observation = self.driver.observe()
        self.assertFalse(observation["uia_available"])
        self.assertEqual(observation["foreground"]["hwnd"], 10)
        self.assertEqual(observation["controls"], [])

    def test_open_app_rejects_shell_strings_and_scripts(self):
        for value in ("notepad && calc", "powershell -Command test", "C:\\foo.ps1", "https://example.com"):
            with self.subTest(value=value), patch("buddy.automation.subprocess.Popen") as popen:
                self.assertFalse(self.action("open_app", app=value)["ok"])
                popen.assert_not_called()

    def test_open_explicit_executable_uses_argv_without_shell(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample app.exe"
            path.write_bytes(b"Scratch fixture; never executed")
            with patch("buddy.automation.subprocess.Popen") as popen:
                popen.return_value.pid = 123
                self.assertTrue(self.action("open_app", app=str(path))["ok"])
                popen.assert_called_once_with([str(path)], shell=False)

    def test_chrome_launch_uses_only_fixed_blank_window_arguments_and_verifies_real_window(self):
        path = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        def launched(*args, **kwargs):
            self.driver.native.items[40] = {"hwnd": 40, "pid": 555,
                "title": "Blank - Google Chrome", "executable": str(path), "class_name": "Chrome_WidgetWin_1"}
            return SimpleNamespace(pid=123)  # Chrome delegated to an existing browser process.
        with patch("buddy.automation._find_chrome_executable", return_value=path), \
                patch("buddy.automation.subprocess.Popen", side_effect=launched) as popen:
            result = self.action("open_app", app="chrome")
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertEqual((result["pid"], result["launch_pid"], result["hwnd"]), (555, 123, 40))
        popen.assert_called_once_with([str(path), "--new-window", "about:blank"], shell=False)

    def test_missing_chrome_never_launches_browser_or_store(self):
        with patch("buddy.automation._find_chrome_executable", return_value=None), \
                patch("buddy.automation.subprocess.Popen") as popen, \
                patch("buddy.automation.webbrowser.open") as browser:
            result = self.action("open_app", app="chrome")
        self.assertFalse(result["ok"])
        self.assertIn("could not be located", result["error"])
        popen.assert_not_called()
        browser.assert_not_called()

    def test_launch_postcondition_does_not_accept_existing_chrome_or_a_store_window(self):
        path = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        self.driver.native.items[10]["executable"] = str(path)
        self.driver.native.items[40] = {"hwnd": 40, "pid": 555,
            "title": "Microsoft Store", "executable": r"C:\Other\Store.exe"}
        with self.assertRaisesRegex(ActionError, "no new Chrome window"):
            self.driver._verify_launched_window(path, {10, 20, 30}, timeout=0)

    def test_pause_after_launch_keeps_readonly_chrome_verification(self):
        path = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        def launched(*args, **kwargs):
            self.driver.request_pause()
            self.driver.native.items[40] = {"hwnd": 40, "pid": 555,
                "executable": str(path), "class_name": "Chrome_WidgetWin_1"}
            return SimpleNamespace(pid=123)
        with patch("buddy.automation._find_chrome_executable", return_value=path), \
                patch("buddy.automation.subprocess.Popen", side_effect=launched) as popen:
            result = self.action("open_app", app="chrome")
        self.assertTrue(result["ok"] and result["verified"])
        popen.assert_called_once()
        self.assertEqual(self.driver.keys.calls, [])

    def test_pause_before_launch_reports_no_effect_and_never_starts_chrome(self):
        self.driver.request_pause()
        with patch("buddy.automation.subprocess.Popen") as popen:
            result = self.action("open_app", app="chrome")
        self.assertTrue(result["paused"])
        self.assertIs(result["executed"], False)
        popen.assert_not_called()

    def test_basic_native_launch_verifies_new_classic_window_without_a_planner(self):
        cases = [("notepad", r"C:\Windows\System32\notepad.exe", "Notepad"),
                 ("calculator", r"C:\Windows\System32\calc.exe", "CalcFrame"),
                 ("paint", r"C:\Windows\System32\mspaint.exe", "MSPaintApp"),
                 ("explorer", r"C:\Windows\explorer.exe", "CabinetWClass")]
        for alias, image, class_name in cases:
            with self.subTest(alias=alias):
                driver = Driver()
                def launched(*args, **kwargs):
                    driver.native.items[40] = {"hwnd": 40, "pid": 777, "title": "Arbitrary localized app title",
                        "executable": image, "class_name": class_name}
                    return SimpleNamespace(pid=123)
                with patch.dict("os.environ", {"SystemRoot": r"C:\Windows"}), \
                        patch("buddy.automation.subprocess.Popen", side_effect=launched) as popen:
                    result = driver.execute({"action": "open_app", "args": {"app": alias}})
                self.assertTrue(result["ok"])
                self.assertTrue(result["verified"])
                self.assertEqual((result["pid"], result["launch_pid"], result["hwnd"]), (777, 123, 40))
                popen.assert_called_once_with([str(Path(image))], shell=False)

    def test_notepad_system_stub_verifies_the_new_packaged_process(self):
        image = r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad_11.0.0.0_x64__8wekyb3d8bbwe\Notepad\Notepad.exe"
        def launched(*args, **kwargs):
            self.driver.native.items[40] = {"hwnd": 40, "pid": 777, "title": "Localized editor",
                "executable": image, "class_name": "Notepad", "package_family": "Microsoft.WindowsNotepad_8wekyb3d8bbwe"}
            return SimpleNamespace(pid=123)
        with patch.dict("os.environ", {"SystemRoot": r"C:\Windows", "ProgramFiles": r"C:\Program Files"}), \
                patch("buddy.automation.subprocess.Popen", side_effect=launched):
            result = self.action("open_app", app="notepad")
        self.assertTrue(result["verified"])
        self.assertEqual(result["pid"], 777)

    def test_known_paint_and_calculator_msix_identity_matches_without_using_title(self):
        cases = [("paint", "Microsoft.Paint", r"PaintApp\mspaint.exe", "MSPaintApp"),
                 ("calculator", "Microsoft.WindowsCalculator", "CalculatorApp.exe", "WinUIDesktopWin32WindowClass")]
        with patch.dict("os.environ", {"ProgramFiles": r"C:\Program Files"}):
            for alias, package, relative_image, class_name in cases:
                with self.subTest(alias=alias):
                    window = {"executable": rf"C:\Program Files\WindowsApps\{package}_11.0.0.0_x64__8wekyb3d8bbwe\{relative_image}",
                        "class_name": class_name, "package_family": f"{package}_8wekyb3d8bbwe", "title": "No identifying app name"}
                    self.assertTrue(_matches_builtin_window(alias, window))
                    window["package_family"] = "Microsoft.WindowsStore_8wekyb3d8bbwe"
                    self.assertFalse(_matches_builtin_window(alias, window))

    def test_calculator_uwp_frame_requires_child_process_package_identity(self):
        frame = {"executable": r"C:\Windows\System32\ApplicationFrameHost.exe", "class_name": "ApplicationFrameWindow",
                 "title": "Calculator"}
        with patch.dict("os.environ", {"SystemRoot": r"C:\Windows", "ProgramFiles": r"C:\Program Files"}):
            self.assertFalse(_matches_builtin_window("calculator", frame))
            frame["hosted_application"] = {
                "pid": 555, "package_family": "Microsoft.WindowsCalculator_8wekyb3d8bbwe",
                "executable": r"C:\Program Files\WindowsApps\Microsoft.WindowsCalculator_11.0.0.0_x64__8wekyb3d8bbwe\CalculatorApp.exe"}
            self.assertTrue(_matches_builtin_window("calculator", frame))
            frame["hosted_application"]["package_family"] = "Microsoft.WindowsStore_8wekyb3d8bbwe"
            self.assertFalse(_matches_builtin_window("calculator", frame))

    def test_native_builtin_verification_excludes_existing_handles_and_lookalikes(self):
        self.driver.native.items[10].update(executable=r"C:\Windows\System32\notepad.exe", class_name="Notepad")
        self.driver.native.items[40] = {"hwnd": 40, "pid": 555, "title": "Notepad",
            "executable": r"C:\Untrusted\notepad.exe", "class_name": "Notepad"}
        with patch.dict("os.environ", {"SystemRoot": r"C:\Windows"}):
            self.assertIsNone(self.driver._verify_launched_builtin("notepad", {10, 20, 30}, timeout=0))
        self.driver.native.items[40]["executable"] = r"C:\Windows\System32\notepad.exe"
        self.driver.native.items[40]["class_name"] = "StoreDialog"
        self.assertIsNone(self.driver._verify_launched_builtin("notepad", {10, 20, 30}, timeout=0))

    def test_builtin_missing_native_metadata_preserves_unverified_launch_result(self):
        with patch("buddy.automation.subprocess.Popen", return_value=SimpleNamespace(pid=123)):
            result = self.action("open_app", app="notepad")
        self.assertTrue(result["ok"])
        self.assertNotIn("verified", result)
        self.assertEqual(result["pid"], 123)

    def test_pause_keeps_optional_builtin_verification_readonly(self):
        self.driver.request_pause()
        self.assertIsNone(self.driver._verify_launched_builtin("notepad", set(), timeout=0))
        self.assertEqual(self.driver.keys.calls, [])

    def test_keyboard_revalidates_native_executable_and_window_class(self):
        self.driver.native.items[10].update(executable=r"C:\Windows\System32\notepad.exe", class_name="Notepad")
        self.driver.observe()
        self.driver.native.items[10]["executable"] = r"C:\Other\different.exe"
        self.assertFalse(self.action("press_key", keys=["ctrl", "c"])["ok"])
        self.assertEqual(self.driver.keys.calls, [])
        self.driver.native.items[10]["executable"] = r"C:\Windows\System32\notepad.exe"
        self.driver.native.items[10]["class_name"] = "OtherClass"
        self.assertFalse(self.action("press_key", keys=["ctrl", "c"])["ok"])

    def test_chrome_locator_uses_registered_executable_without_command_arguments(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chrome.exe"
            path.write_bytes(b"Mock browser; never executed")
            with patch("winreg.OpenKey"), patch("winreg.QueryValueEx", return_value=(f'"{path}"', 1)), \
                    patch.dict("os.environ", {"LOCALAPPDATA": folder, "ProgramFiles": folder, "ProgramFiles(x86)": folder}):
                self.assertEqual(_find_chrome_executable(), path)
            with patch("winreg.OpenKey"), patch("winreg.QueryValueEx", return_value=(f'"{path}" --bad-command', 1)), \
                    patch.dict("os.environ", {"LOCALAPPDATA": folder, "ProgramFiles": folder, "ProgramFiles(x86)": folder}):
                self.assertIsNone(_find_chrome_executable())

    def test_chrome_locator_standard_user_install_when_registry_absent(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Google/Chrome/Application/chrome.exe"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"Mock browser; never executed")
            with patch("winreg.OpenKey", side_effect=FileNotFoundError), \
                    patch.dict("os.environ", {"LOCALAPPDATA": folder, "ProgramFiles": folder, "ProgramFiles(x86)": folder}):
                self.assertEqual(_find_chrome_executable(), path)

    def test_chrome_locator_prefers_stable_install_over_registered_canary(self):
        for stable_root in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
            with self.subTest(stable_root=stable_root), tempfile.TemporaryDirectory() as folder:
                roots = {name: str(Path(folder) / name)
                         for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")}
                stable = Path(roots[stable_root]) / "Google/Chrome/Application/chrome.exe"
                canary = Path(folder) / "Registered/Google/Chrome SxS/Application/chrome.exe"
                for executable in (stable, canary):
                    executable.parent.mkdir(parents=True)
                    executable.write_bytes(b"Mock browser; never executed")
                with patch.dict("os.environ", roots), patch("winreg.OpenKey"), \
                        patch("winreg.QueryValueEx", return_value=(str(canary), 1)):
                    self.assertEqual(_find_chrome_executable(), stable)

    def test_chrome_locator_uses_registry_before_known_channel_fallbacks(self):
        with tempfile.TemporaryDirectory() as folder:
            beta = Path(folder) / "Google/Chrome Beta/Application/chrome.exe"
            registered = Path(folder) / "Registered/Google/Chrome SxS/Application/chrome.exe"
            for executable in (beta, registered):
                executable.parent.mkdir(parents=True)
                executable.write_bytes(b"Mock browser; never executed")
            with patch.dict("os.environ", {"LOCALAPPDATA": folder, "ProgramFiles": folder, "ProgramFiles(x86)": folder}), \
                    patch("winreg.OpenKey"), patch("winreg.QueryValueEx", return_value=(str(registered), 1)):
                self.assertEqual(_find_chrome_executable(), registered)

    def test_chrome_locator_finds_known_channels_without_registry(self):
        for channel in ("Chrome Beta", "Chrome Dev", "Chrome SxS"):
            for channel_root in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
                with self.subTest(channel=channel, channel_root=channel_root), tempfile.TemporaryDirectory() as folder:
                    roots = {name: str(Path(folder) / name)
                             for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")}
                    executable = Path(roots[channel_root]) / "Google" / channel / "Application/chrome.exe"
                    executable.parent.mkdir(parents=True)
                    executable.write_bytes(b"Mock browser; never executed")
                    with patch.dict("os.environ", roots), patch("winreg.OpenKey", side_effect=FileNotFoundError):
                        self.assertEqual(_find_chrome_executable(), executable)

    def test_ambiguous_focus_requires_full_title(self):
        self.driver.native.items[30]["title"] = "Another Scratch - Notepad"
        self.assertFalse(self.action("focus_window", title="Notepad")["ok"])
        self.assertTrue(self.action("focus_window", title="Scratch - Notepad")["ok"])
        self.assertEqual(self.driver.native.focus_calls, [10])


class ClipboardApi:
    """In-memory native clipboard/global-memory stand-in."""

    def __init__(self):
        self.buffers = {}
        self.formats = {}
        self.sequence = 1
        self.next_handle = 1
        self.empty_calls = 0

    def GlobalAlloc(self, flags, size):
        handle = self.next_handle
        self.next_handle += 1
        self.buffers[handle] = ctypes.create_string_buffer(size)
        return handle

    def GlobalLock(self, handle):
        return ctypes.addressof(self.buffers[handle])

    def GlobalSize(self, handle):
        return ctypes.sizeof(self.buffers[handle])

    def GlobalUnlock(self, handle):
        return True

    def GlobalFree(self, handle):
        self.buffers.pop(handle, None)

    def OpenClipboard(self, owner):
        return True

    def CloseClipboard(self):
        return True

    def EmptyClipboard(self):
        self.formats.clear()
        self.empty_calls += 1
        self.sequence += 1
        return True

    def SetClipboardData(self, fmt, handle):
        self.formats[fmt] = handle
        self.sequence += 1
        return handle

    def GetClipboardData(self, fmt):
        return self.formats.get(fmt)

    def EnumClipboardFormats(self, current):
        keys = sorted(self.formats)
        if not current:
            return keys[0] if keys else 0
        index = keys.index(current) + 1
        return keys[index] if index < len(keys) else 0

    def GetClipboardSequenceNumber(self):
        return self.sequence

    def contents(self):
        return {fmt: self.buffers[handle].raw for fmt, handle in self.formats.items()}


class ClipboardTests(unittest.TestCase):
    def setUp(self):
        self.api = ClipboardApi()
        self.clipboard = _WindowsClipboard.__new__(_WindowsClipboard)
        self.clipboard.user32 = self.api
        self.clipboard.kernel32 = self.api
        self.clipboard._set(13, "Original 世界\0".encode("utf-16-le"))
        self.clipboard._set(0xC001, b"<p>Original HTML</p>\0")
        self.original = self.api.contents()
        self.keyboard = FakeKeyboard()

    def test_paste_restores_unicode_and_html_formats(self):
        during = []
        self.keyboard.on_press = lambda key: during.append(self.api.contents())
        with patch("buddy.automation.time.sleep"):
            self.clipboard.paste("New 😀 text", self.keyboard, lambda: None)
        self.assertEqual(during, [{13: "New 😀 text\0".encode("utf-16-le")}])
        self.assertEqual(self.api.contents(), self.original)

    def test_noncopyable_bitmap_leaves_original_clipboard_intact(self):
        self.api.formats[2] = 999
        snapshot = self.api.formats.copy()
        with self.assertRaises(ClipboardUnavailable):
            self.clipboard.paste("test", self.keyboard, lambda: None)
        self.assertEqual(self.api.formats, snapshot)
        self.assertEqual(self.api.empty_calls, 0)

    def test_clipboard_restored_when_paused_after_ctrl_down(self):
        from buddy.automation import PausedError
        paused = []
        self.keyboard.on_down = lambda key: paused.append(True)

        def check():
            if paused:
                raise PausedError("pause")

        with self.assertRaises(PausedError):
            self.clipboard.paste("test", self.keyboard, check)
        self.assertEqual(self.api.contents(), self.original)
        self.assertEqual(self.keyboard.calls, [("down", "ctrl"), ("up", "ctrl")])

    def test_new_user_clipboard_change_is_not_overwritten(self):
        def user_copy(key):
            self.api.EmptyClipboard()
            self.clipboard._set(13, "User's new copy\0".encode("utf-16-le"))
        self.keyboard.on_press = user_copy
        with patch("buddy.automation.time.sleep"):
            self.clipboard.paste("test", self.keyboard, lambda: None)
        self.assertEqual(self.api.contents(), {13: "User's new copy\0".encode("utf-16-le")})


class InputMonitorTests(unittest.TestCase):
    def active_monitor(self, query=None):
        monitor = InputMonitor(lambda: None)
        monitor._ready.set()
        monitor._thread = Mock()
        monitor._thread.is_alive.return_value = True
        monitor._state_query = query or (lambda key: 0)
        return monitor

    def test_injected_events_ignored_physical_events_reported(self):
        calls = []
        monitor = InputMonitor(lambda: calls.append(True))
        self.assertFalse(monitor._dispatch("keyboard", 0x10, 0x100))
        self.assertFalse(monitor._dispatch("mouse", 0x01, 0x200))
        self.assertTrue(monitor._dispatch("keyboard", 0, 0x100))
        self.assertTrue(monitor._dispatch("mouse", 0, 0x200))
        self.assertEqual(len(calls), 2)

    def test_optional_suppression_and_stop(self):
        calls = []
        monitor = InputMonitor(lambda: calls.append(True))
        monitor.set_suppressed(True)
        self.assertFalse(monitor._dispatch("keyboard", 0, 0x100))
        monitor.set_suppressed(False)
        self.assertTrue(monitor._dispatch("keyboard", 0, 0x100))
        monitor.stop()
        self.assertFalse(monitor._dispatch("keyboard", 0, 0x100))
        self.assertEqual(calls, [True])

    def test_physical_input_pauses_driver_in_flight(self):
        driver = Driver()
        driver.observe()
        monitor = InputMonitor(driver.request_pause)
        driver.keys.on_down = lambda key: monitor._dispatch("mouse", 0, 0x201)
        result = driver.execute({"action": "press_key", "args": {"keys": ["ctrl", "a"]}})
        self.assertTrue(result["paused"])
        self.assertNotIn(("press", "a"), driver.keys.calls)

    def test_callback_exception_does_not_escape_native_hook(self):
        def broken():
            raise RuntimeError("UI closed")
        monitor = InputMonitor(broken)
        self.assertTrue(monitor._dispatch("keyboard", 0, 0x100))
        self.assertIn("automatic resume remains paused", monitor.error)

    def test_physical_key_and_mouse_releases_report_last_activity(self):
        clock = [0.0]
        times = []
        monitor = InputMonitor(lambda: times.append(clock[0]))
        self.assertTrue(monitor._dispatch("keyboard", 0, 0x100))
        clock[0] = 4.5
        self.assertTrue(monitor._dispatch("keyboard", 0x80, 0x101))
        clock[0] = 8.0
        self.assertTrue(monitor._dispatch("mouse", 0, 0x202))
        self.assertEqual(times, [0.0, 4.5, 8.0])
        self.assertEqual(times[-1], 8.0)  # The release, not the press, resets idle.

    def test_all_physical_release_messages_are_activity_and_injected_releases_are_ignored(self):
        calls = []
        monitor = InputMonitor(lambda: calls.append(True))
        for kind, messages, injected_flags in (("keyboard", (0x101, 0x105), (0x10, 0x02)),
                                                ("mouse", (0x202, 0x205, 0x208, 0x20C), (0x01, 0x02))):
            for message in messages:
                self.assertTrue(monitor._dispatch(kind, 0, message))
                for flags in injected_flags:
                    self.assertFalse(monitor._dispatch(kind, flags, message))
        self.assertEqual(len(calls), 6)

    def test_activity_continues_reporting_when_driver_is_already_paused(self):
        driver = Driver()
        calls = []
        def physical_activity():
            calls.append(True)
            driver.request_pause()
        monitor = InputMonitor(physical_activity)
        for kind, message in (("mouse", 0x201), ("mouse", 0x200), ("keyboard", 0x100),
                              ("keyboard", 0x101), ("mouse", 0x202)):
            self.assertTrue(monitor._dispatch(kind, 0, message))
        self.assertEqual(len(calls), 5)
        self.assertTrue(driver._paused.is_set())

    def test_input_held_checks_keyboard_modifiers_and_mouse_buttons(self):
        for held in (1, 2, 4, 5, 6, 0x11, 0xA2, 0xA3, 0x41):
            with self.subTest(held=held):
                monitor = self.active_monitor(lambda key: -32768 if key == held else 0)
                self.assertTrue(monitor.input_held())
        monitor = self.active_monitor(lambda key: 1)  # Recent press low bit is not a held key.
        self.assertFalse(monitor.input_held())

    def test_held_query_covers_all_virtual_keys_without_retaining_key_values(self):
        queried = []
        monitor = self.active_monitor(lambda key: queried.append(key) or 0)
        self.assertFalse(monitor.input_held())
        self.assertEqual(queried, list(range(1, 256)))
        self.assertNotIn("held_keys", vars(monitor))
        self.assertNotIn("key_history", vars(monitor))

    def test_inactive_or_failed_monitor_holds_auto_resume_without_querying_keyboard(self):
        scenarios = ("not-ready", "dead-thread", "error", "stopped", "suppressed")
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                query = Mock(return_value=0)
                monitor = self.active_monitor(query)
                if scenario == "not-ready":
                    monitor._ready.clear()
                elif scenario == "dead-thread":
                    monitor._thread.is_alive.return_value = False
                elif scenario == "error":
                    monitor.error = "Hooks unavailable"
                elif scenario == "stopped":
                    monitor._stop.set()
                else:
                    monitor.set_suppressed(True)
                self.assertTrue(monitor.input_held())
                query.assert_not_called()
        self.assertTrue(InputMonitor(lambda: None).input_held())

    def test_native_state_query_failure_remains_fail_safe_and_does_not_leak_exception(self):
        query = Mock(side_effect=RuntimeError("Private state details"))
        monitor = self.active_monitor(query)
        self.assertTrue(monitor.input_held())
        self.assertIn("automatic resume remains paused", monitor.error)
        self.assertNotIn("Private state details", monitor.error)
        self.assertTrue(monitor.input_held())
        query.assert_called_once()

    def test_failed_activity_callback_holds_idle_resume_even_with_keys_released(self):
        query = Mock(return_value=0)
        monitor = self.active_monitor(query)
        monitor.on_input = Mock(side_effect=RuntimeError("Lost GUI signal"))
        self.assertTrue(monitor._dispatch("keyboard", 0x80, 0x101))
        self.assertTrue(monitor.input_held())
        query.assert_not_called()


class NativeForegroundPidTests(unittest.TestCase):
    def setUp(self):
        self.native = _NativeDesktop.__new__(_NativeDesktop)
        self.native.window = Mock(side_effect=AssertionError("No metadata lookup"))
        self.native.foreground = Mock(side_effect=AssertionError("No full foreground lookup"))
        # Deliberately expose only the two APIs allowed in this ownership check.
        self.native.user32 = SimpleNamespace(GetForegroundWindow=Mock(return_value=10),
                                            GetWindowThreadProcessId=Mock(side_effect=self.query_pid))

    @staticmethod
    def query_pid(hwnd, output):
        ctypes.cast(output, ctypes.POINTER(wintypes.DWORD)).contents.value = 999
        return 42

    def test_foreground_pid_uses_only_window_handle_and_owner_query(self):
        self.assertEqual(self.native.foreground_pid(), 999)
        self.native.user32.GetForegroundWindow.assert_called_once_with()
        self.assertEqual(self.native.user32.GetWindowThreadProcessId.call_args.args[0], 10)
        self.native.user32.GetWindowThreadProcessId.assert_called_once()
        self.native.foreground.assert_not_called()
        self.native.window.assert_not_called()

    def test_no_foreground_window_skips_owner_query(self):
        self.native.user32.GetForegroundWindow.return_value = 0
        self.assertIsNone(self.native.foreground_pid())
        self.native.user32.GetWindowThreadProcessId.assert_not_called()

    def test_failed_owner_query_or_zero_pid_returns_none(self):
        self.native.user32.GetWindowThreadProcessId.side_effect = None
        self.native.user32.GetWindowThreadProcessId.return_value = 0
        self.assertIsNone(self.native.foreground_pid())
        self.native.user32.GetWindowThreadProcessId.return_value = 42
        self.assertIsNone(self.native.foreground_pid())


class NativeFocusTests(unittest.TestCase):
    """Exercise thread-queue handoff without any real Windows focus changes."""

    def setUp(self):
        self.current = 20
        self.direct_allowed = False
        self.attached = set()
        self.attach_calls = []
        self.fail_attach = None
        self.deny_foreground = False
        self.windows = {
            10: {"hwnd": 10, "pid": 77, "title": "Owned scratch"},
            20: {"hwnd": 20, "pid": 88, "title": "Original foreground"},
            30: {"hwnd": 30, "pid": 99, "title": "Human takeover"},
        }
        self.native = _NativeDesktop.__new__(_NativeDesktop)
        self.native.window = lambda hwnd: self.windows.get(hwnd)
        self.native.foreground = lambda: self.windows.get(self.current)
        self.native.kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 1)
        self.native.user32 = SimpleNamespace(
            ShowWindow=Mock(), BringWindowToTop=Mock(), PeekMessageW=Mock(),
            GetWindowThreadProcessId=lambda hwnd, _: {10: 3, 20: 2, 30: 4}[hwnd],
            AttachThreadInput=self.attach, SetForegroundWindow=self.set_foreground,
        )

    def attach(self, own, other, enabled):
        self.attach_calls.append((own, other, enabled))
        if enabled:
            if other == self.fail_attach:
                return False
            self.attached.add(other)
        else:
            self.attached.discard(other)
        return True

    def set_foreground(self, hwnd):
        if self.direct_allowed or (not self.deny_foreground and self.attached == {2, 3}):
            self.current = hwnd
            return True
        return False

    def test_direct_foreground_success_does_not_attach_input_queues(self):
        self.direct_allowed = True
        self.assertTrue(self.native.focus(10))
        self.assertEqual(self.attach_calls, [])

    def test_background_worker_focus_attaches_and_always_detaches(self):
        with patch("buddy.automation.time.sleep"):
            self.assertTrue(self.native.focus(10))
        self.assertEqual(self.current, 10)
        self.assertEqual(self.attach_calls, [(1, 3, True), (1, 2, True),
                                            (1, 2, False), (1, 3, False)])
        self.assertEqual(self.attached, set())

    def test_partial_attachment_failure_detaches_completed_attachment(self):
        self.fail_attach = 2
        with patch("buddy.automation.time.sleep"):
            self.assertFalse(self.native.focus(10))
        self.assertEqual(self.attach_calls, [(1, 3, True), (1, 2, True), (1, 3, False)])
        self.assertEqual(self.attached, set())

    def test_windows_denial_returns_failure_and_detaches(self):
        self.deny_foreground = True
        with patch("buddy.automation.time.sleep"):
            self.assertFalse(self.native.focus(10))
        self.assertEqual(self.current, 20)
        self.assertEqual(self.attached, set())

    def test_human_foreground_change_prevents_fallback_focus(self):
        def takeover(*args):
            self.current = 30
        with patch("buddy.automation.time.sleep", side_effect=takeover):
            self.assertFalse(self.native.focus(10))
        self.assertEqual(self.attach_calls, [])
        self.assertEqual(self.current, 30)

    def test_pause_during_focus_wait_prevents_input_queue_handoff(self):
        from buddy.automation import PausedError
        checks = []

        def check():
            checks.append(True)
            if len(checks) == 3:
                raise PausedError("Physical takeover")

        with patch("buddy.automation.time.sleep"), self.assertRaises(PausedError):
            self.native.focus(10, check)
        self.assertEqual(self.attach_calls, [])
        self.assertEqual(self.current, 20)


if __name__ == "__main__":
    unittest.main()
