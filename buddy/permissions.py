"""User-selected, bounded exceptions to reviewing desktop actions.

The catalog grants concrete adapter actions, never arbitrary executables, code,
text entry, clicks, or a model's own claim that a task is harmless. New catalog
entries do not become enabled in an existing saved permission list.
"""

from dataclasses import dataclass
import math
import ntpath
import os


@dataclass(frozen=True)
class BasicTask:
    id: str
    label: str
    description: str


BASIC_TASKS = (
    BasicTask("open_chrome", "Open a Chrome window", "Open installed Google Chrome in a new blank window."),
    BasicTask("open_browser", "Open the default browser", "Open a blank page in your Windows default browser."),
    BasicTask("open_notepad", "Open Notepad", "Open the Windows text editor without entering or saving text."),
    BasicTask("open_calculator", "Open Calculator", "Open the Windows Calculator."),
    BasicTask("open_explorer", "Open File Explorer", "Open File Explorer without changing files."),
    BasicTask("open_paint", "Open Paint", "Open Windows Paint without editing or saving an image."),
    BasicTask("focus_observed_window", "Switch to an observed window", "Bring one window with an exact, unique observed title to the foreground."),
    BasicTask("read_screen", "Read the current screen", "Inspect visible windows and controls to understand the next step."),
    BasicTask("short_wait", "Wait briefly", "Pause for up to five seconds while an application responds."),
    BasicTask("browser_new_tab", "Open a blank browser tab", "Use Ctrl+T in an observed Chrome, Edge, or Firefox window at a standard installation location."),
    BasicTask("browser_address_bar", "Focus the browser address bar", "Use Ctrl+L to select the address bar without typing or opening an address."),
    BasicTask("browser_switch_tab", "Switch browser tabs", "Use Ctrl+Tab or Ctrl+Shift+Tab without closing any tabs."),
    BasicTask("browser_find", "Open browser Find", "Use Ctrl+F to open the browser's page search box without entering text."),
    BasicTask("notepad_select_text", "Select text in Notepad", "Use Ctrl+A only when an observed Notepad editor has keyboard focus."),
    BasicTask("notepad_copy_text", "Copy text from Notepad", "Use Ctrl+C only in a focused Notepad editor; existing clipboard content is replaced."),
    BasicTask("notepad_move_cursor", "Move the Notepad cursor", "Use arrow, Home, End, or Page keys in a focused Notepad editor without editing text."),
)

DEFAULT_ALLOWED_BASIC_TASKS = tuple(task.id for task in BASIC_TASKS)
_TASK_IDS = frozenset(DEFAULT_ALLOWED_BASIC_TASKS)
_APP_RULES = {"chrome": "open_chrome", "browser": "open_browser",
              "notepad": "open_notepad", "calculator": "open_calculator",
              "explorer": "open_explorer", "paint": "open_paint"}


def _trusted_foreground(observation: dict) -> str | None:
    """Use native image/class metadata, never a window title or model app label."""
    if not isinstance(observation, dict):
        return None
    foreground = observation.get("foreground")
    if not isinstance(foreground, dict):
        return None
    if any(not isinstance(foreground.get(key), int) or isinstance(foreground[key], bool)
           or foreground[key] <= 0 for key in ("hwnd", "pid")):
        return None
    image, class_name = foreground.get("executable"), foreground.get("class_name")
    if not isinstance(image, str) or not ntpath.isabs(image) or not isinstance(class_name, str):
        return None
    image = ntpath.normcase(ntpath.normpath(image))
    roots = [os.environ.get("ProgramFiles", r"C:\Program Files"),
             os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
             os.environ.get("LOCALAPPDATA", "")]
    for root in filter(None, roots):
        candidates = [("chrome", f"Google\\{channel}\\Application\\chrome.exe", "Chrome_WidgetWin_1")
                      for channel in ("Chrome", "Chrome SxS", "Chrome Beta", "Chrome Dev")]
        candidates.extend([("edge", "Microsoft\\Edge\\Application\\msedge.exe", "Chrome_WidgetWin_1"),
                           ("firefox", "Mozilla Firefox\\firefox.exe", "MozillaWindowClass")])
        for app, relative, expected_class in candidates:
            if image == ntpath.normcase(ntpath.normpath(ntpath.join(root, relative))) and class_name == expected_class:
                return app
    if class_name.casefold() == "notepad":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        if image == ntpath.normcase(ntpath.normpath(ntpath.join(system_root, "System32", "notepad.exe"))):
            return "notepad"
        # Modern Windows Notepad is an MSIX package, rather than the System32
        # launcher. Restrict it to that package under the native Program Files.
        package_root = ntpath.normcase(ntpath.join(roots[0], "WindowsApps")) + "\\"
        if image.startswith(package_root):
            parts = image[len(package_root):].split("\\")
            if len(parts) == 3 and parts[0].startswith("microsoft.windowsnotepad_") and parts[1:] == ["notepad", "notepad.exe"]:
                return "notepad"
    return None


def _focused_notepad_editor(observation: dict) -> bool:
    foreground = observation.get("foreground", {})
    controls = observation.get("controls", [])
    if not isinstance(controls, list):
        return False
    return any(isinstance(control, dict) and control.get("has_keyboard_focus") is True
               and control.get("control_type") in ("Edit", "Document")
               and control.get("window_hwnd") == foreground.get("hwnd")
               and control.get("pid") == foreground.get("pid") for control in controls)


def normalize_allowed_tasks(value) -> list[str]:
    """Ignore malformed or retired IDs without expanding the user's authority."""
    if not isinstance(value, (list, tuple)):
        return []
    return list(dict.fromkeys(item for item in value if isinstance(item, str) and item in _TASK_IDS))


def basic_task_id(step: dict, observation: dict) -> str | None:
    """Match only exact argument shapes understood by the desktop adapter."""
    if not isinstance(step, dict):
        return None
    action, args = step.get("action"), step.get("args", {})
    if not isinstance(args, dict):
        return None
    if action == "open_app" and set(args) == {"app"} and isinstance(args["app"], str):
        return _APP_RULES.get(args["app"].strip().casefold())
    if action == "read_screen" and not args:
        return "read_screen"
    if action == "wait" and set(args) == {"seconds"}:
        seconds = args["seconds"]
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and 0 <= seconds <= 5 and math.isfinite(seconds):
            return "short_wait"
    if action == "press_key" and set(args) == {"keys"}:
        keys = args["keys"]
        if isinstance(keys, list) and all(isinstance(key, str) for key in keys):
            keys = tuple(key.casefold() for key in keys)
            app = _trusted_foreground(observation)
            if app in {"chrome", "edge", "firefox"}:
                browser_shortcuts = {("ctrl", "t"): "browser_new_tab", ("ctrl", "l"): "browser_address_bar",
                                     ("ctrl", "tab"): "browser_switch_tab", ("ctrl", "shift", "tab"): "browser_switch_tab",
                                     ("ctrl", "f"): "browser_find"}
                return browser_shortcuts.get(keys)
            if app == "notepad" and _focused_notepad_editor(observation):
                if keys == ("ctrl", "a"):
                    return "notepad_select_text"
                if keys == ("ctrl", "c"):
                    return "notepad_copy_text"
                if len(keys) == 1 and keys[0] in {"up", "down", "left", "right", "home", "end", "pageup", "pagedown"}:
                    return "notepad_move_cursor"
    if action == "focus_window" and set(args) == {"title"} and isinstance(args["title"], str) and isinstance(observation, dict):
        title = args["title"].strip().casefold()
        windows = observation.get("windows", [])
        if title and isinstance(windows, list):
            matches = [window for window in windows if isinstance(window, dict)
                       and isinstance(window.get("title"), str)
                       and window["title"].casefold() == title
                       and isinstance(window.get("hwnd"), int)
                       and not isinstance(window["hwnd"], bool) and window["hwnd"] > 0]
            if len(matches) == 1:
                return "focus_observed_window"
    return None


def requires_approval(step: dict, preview_actions: bool, observation: dict,
                      allowed_basic_tasks=None) -> bool:
    """The global review override wins; every unlisted action still needs review."""
    if preview_actions:
        return True
    enabled = normalize_allowed_tasks(DEFAULT_ALLOWED_BASIC_TASKS if allowed_basic_tasks is None else allowed_basic_tasks)
    rule = basic_task_id(step, observation)
    return rule is None or rule not in enabled
