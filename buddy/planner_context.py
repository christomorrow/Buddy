"""Small, current desktop observations for the one-step planner."""

from __future__ import annotations

import json
import math


MAX_CONTEXT_CHARS = 8000
MAX_WINDOWS = 12
MAX_HISTORY = 6
_TRUNCATED = "[truncated]"
_FOREGROUND_KEYS = ("title", "hwnd", "pid", "executable", "class_name")
_RESULT_KEYS = ("ok", "error", "paused", "verified", "hwnd", "pid", "executable", "title", "input_method")
_ACTION_ARGS = {
    "open_app": ("app", "path"),
    "focus_window": ("title",),
    "type_text": ("text",),
    "press_key": ("keys",),
    "click": ("control_id", "x", "y"),
    "scroll": ("amount",),
    "wait": ("seconds",),
    "read_screen": (),
    "done": (),
    "ask_user": ("question",),
    "cloud_fallback": (),
}
_ACTIONABLE_TYPES = {
    "button", "edit", "tabitem", "menuitem", "combobox", "checkbox",
    "radiobutton", "hyperlink", "listitem", "treeitem", "dataitem",
    "slider", "spinner", "splitbutton",
}


class ContextTooLarge(ValueError):
    """The task and required current desktop identity exceed the context budget."""


class _Selection:
    def __init__(self):
        self.truncated = False

    def scalar(self, value, limit=None):
        if isinstance(value, str):
            if limit is not None and len(value) > limit:
                self.truncated = True
                return value[:limit - len(_TRUNCATED)] + _TRUNCATED
            return value
        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, float) and math.isfinite(value):
            return value
        self.truncated = True
        return None

    def fields(self, source, keys, *, string_limit=None):
        if not isinstance(source, dict):
            self.truncated = True
            return {}
        result = {}
        if source.keys() - set(keys):
            self.truncated = True
        for key in keys:
            if key in source:
                value = source[key]
                selected = self.scalar(value, string_limit)
                if selected is not None or value is None:
                    result[key] = selected
            else:
                self.truncated = True
        return result


def build_planner_context(task: str, observation: dict, history: list[dict]) -> str:
    """Return bounded JSON without changing the task or the supplied observation.

    Keep exact window titles and current control IDs so the planner can still
    focus and click observed targets. History is a summary of actions/results,
    never another complete observation. Keep the latest three actions while
    discarding background windows and the least useful current controls. The
    latest action is required even if its older history must also be dropped.
    """
    if not isinstance(task, str):
        raise TypeError("Planner task must be text.")
    if len(json.dumps(task, ensure_ascii=False)) > MAX_CONTEXT_CHARS:
        raise ContextTooLarge("The complete task exceeds the planner context budget.")

    selection = _Selection()
    source = observation if isinstance(observation, dict) else {}
    if source is not observation or source.keys() - {
        "screen", "foreground", "windows", "controls", "uia_available", "uia_error", "screenshot_error",
    }:
        selection.truncated = True
    desktop = {
        "screen": selection.fields(source.get("screen"), ("x", "y", "width", "height")),
        "foreground": None,
        "windows": [],
        "controls": [],
    }
    foreground = source.get("foreground")
    if foreground is not None:
        # A focusable title must remain exact. Other native identity strings do
        # not name a focus target and have a generous defensive upper bound.
        desktop["foreground"] = selection.fields(foreground, _FOREGROUND_KEYS)
        for key in ("executable", "class_name"):
            if key in desktop["foreground"]:
                desktop["foreground"][key] = selection.scalar(desktop["foreground"][key], 1000)
    elif "foreground" not in source:
        selection.truncated = True
    for key in ("uia_available", "uia_error", "screenshot_error"):
        if key in source:
            value = selection.scalar(source[key], 1000)
            if value is not None or source[key] is None:
                desktop[key] = value

    windows = source.get("windows", [])
    if not isinstance(windows, list):
        windows = []
        selection.truncated = True
    for window in windows:
        if not isinstance(window, dict) or not isinstance(window.get("title"), str):
            selection.truncated = True
            continue
        if len(desktop["windows"]) == MAX_WINDOWS:
            selection.truncated = True
            break
        desktop["windows"].append(selection.fields(window, ("title", "hwnd")))

    controls = source.get("controls", [])
    if not isinstance(controls, list):
        controls = []
        selection.truncated = True
    prioritized = []
    for index, control in enumerate(controls):
        if not isinstance(control, dict):
            selection.truncated = True
            continue
        identifier = control.get("id", control.get("control_id"))
        if not isinstance(identifier, str) or not identifier:
            selection.truncated = True
            continue
        compact = {"id": identifier}
        compact.update(selection.fields(control, ("name", "control_type", "has_keyboard_focus")))
        if "name" in compact:
            compact["name"] = selection.scalar(compact["name"], 300)
        if "control_type" in compact:
            compact["control_type"] = selection.scalar(compact["control_type"], 100)
        control_type = str(compact.get("control_type", "")).casefold()
        priority = (0 if compact.get("has_keyboard_focus") is True else
                    1 if control_type in _ACTIONABLE_TYPES else 2)
        prioritized.append((priority, index, compact))
    desktop["controls"] = [control for _, _, control in sorted(prioritized, key=lambda item: item[:2])]

    previous_steps = []
    records = history if isinstance(history, list) else []
    if records is not history or len(records) > MAX_HISTORY:
        selection.truncated = True
    for record in records[-MAX_HISTORY:]:
        if not isinstance(record, dict) or not isinstance(record.get("action"), str):
            selection.truncated = True
            continue
        action = record["action"]
        args_source = record.get("args", {})
        args = {}
        if isinstance(args_source, dict):
            allowed = _ACTION_ARGS.get(action, ())
            if args_source.keys() - set(allowed):
                selection.truncated = True
            for key in allowed:
                if key not in args_source:
                    continue
                value = args_source[key]
                if key == "keys" and isinstance(value, list):
                    args[key] = [selection.scalar(item, 1000) for item in value
                                 if isinstance(item, str)]
                    if len(args[key]) != len(value):
                        selection.truncated = True
                else:
                    selected = selection.scalar(value, 1000)
                    if selected is not None or value is None:
                        args[key] = selected
        else:
            selection.truncated = True
        result_source = record.get("result", {})
        result_keys = tuple(key for key in _RESULT_KEYS if isinstance(result_source, dict) and key in result_source)
        result = selection.fields(result_source, result_keys, string_limit=1000)
        if record.keys() - {"action", "args", "result"}:
            selection.truncated = True
        previous_steps.append({"action": selection.scalar(action, 1000), "args": args, "result": result})

    payload = {"task": task, "desktop": desktop, "previous_steps": previous_steps}
    while True:
        if selection.truncated:
            payload["context_truncated"] = True
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) <= MAX_CONTEXT_CHARS:
            return encoded
        selection.truncated = True
        if len(previous_steps) > 3:
            previous_steps.pop(0)
        elif desktop["windows"]:
            desktop["windows"].pop()
        elif desktop["controls"]:
            desktop["controls"].pop()
        elif len(previous_steps) > 1:
            previous_steps.pop(0)
        else:
            raise ContextTooLarge("The complete task, foreground identity, and latest action exceed the planner context budget.")
