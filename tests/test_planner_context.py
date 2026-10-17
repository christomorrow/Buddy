import copy
import json

import pytest

from buddy.planner_context import ContextTooLarge, MAX_CONTEXT_CHARS, build_planner_context


def observation():
    return {
        "screen": {"x": -1920, "y": 0, "width": 4880, "height": 2560,
                   "left": -1920, "right": 2960, "top": 0, "bottom": 2560},
        "foreground": {"title": "Amazon.com - Google Chrome", "hwnd": 123, "pid": 234,
                       "executable": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                       "class_name": "Chrome_WidgetWin_1", "bounds": {"left": 0, "top": 0}},
        "windows": [],
        "controls": [],
        "uia_available": True,
    }


def test_large_desktop_is_bounded_preserves_task_and_current_control_ids():
    desktop = observation()
    desktop["windows"] = [{"title": f"Window {index}: " + "title " * 100, "hwnd": index,
                           "pid": index, "executable": "background.exe"} for index in range(32)]
    desktop["controls"] = [
        {"id": f"s17_c{index}", "control_id": f"s17_c{index}", "name": "N" * 300,
         "control_type": "Text", "has_keyboard_focus": False, "automation_id": "repeated",
         "pid": 234, "window_hwnd": 123, "bounds": {"left": 0, "right": 400}}
        for index in range(71)
    ]
    desktop["controls"][-1].update(name="Search Amazon", control_type="Edit", has_keyboard_focus=True)
    desktop["controls"][-2].update(name="Go", control_type="Button")
    desktop["screenshot_base64"] = "FAKE_SCREENSHOT" * 10000
    history = [{"action": "type_text", "args": {"text": "old text " * 1000},
                "result": {"ok": True, "observation": desktop}} for _ in range(12)]
    original = copy.deepcopy((desktop, history))
    task = "Open Chrome and search Amazon for noise-cancelling headphones; don't buy anything."

    encoded = build_planner_context(task, desktop, history)
    payload = json.loads(encoded)

    assert len(encoded) <= MAX_CONTEXT_CHARS
    assert payload["task"] == task
    assert payload["context_truncated"] is True
    assert payload["desktop"]["foreground"]["title"] == desktop["foreground"]["title"]
    assert payload["desktop"]["screen"] == {"x": -1920, "y": 0, "width": 4880, "height": 2560}
    assert payload["desktop"]["controls"][0]["id"] == "s17_c70"
    assert payload["desktop"]["controls"][1]["id"] == "s17_c69"
    assert all(set(control) == {"id", "name", "control_type", "has_keyboard_focus"}
               for control in payload["desktop"]["controls"])
    assert len(payload["desktop"]["windows"]) <= 12
    assert len(payload["previous_steps"]) <= 6
    assert (desktop, history) == original
    assert "FAKE_SCREENSHOT" not in encoded
    assert '"observation"' not in encoded


def test_control_priority_is_focus_then_actionable_then_text_and_stable():
    desktop = observation()
    desktop["controls"] = [
        {"id": "text", "name": "body", "control_type": "Text", "has_keyboard_focus": False},
        {"id": "button", "name": "Go", "control_type": "Button", "has_keyboard_focus": False},
        {"control_id": "focused", "name": "body", "control_type": "Text", "has_keyboard_focus": True},
        {"id": "edit", "name": "Search", "control_type": "Edit", "has_keyboard_focus": False},
    ]
    controls = json.loads(build_planner_context("Search Amazon", desktop, []))["desktop"]["controls"]
    assert [control["id"] for control in controls] == ["focused", "button", "edit", "text"]


def test_dense_chrome_observation_retains_recent_actions_and_focused_control():
    desktop = observation()
    desktop["windows"] = [{"title": f"Background {index} " + "title " * 100, "hwnd": index}
                          for index in range(32)]
    desktop["controls"] = [
        {"id": f"s23_c{index}", "name": "page text " * 30, "control_type": "Text",
         "has_keyboard_focus": False}
        for index in range(71)
    ]
    desktop["controls"][-1].update(name="Address and search bar", control_type="Edit", has_keyboard_focus=True)
    history = [
        {"action": "read_screen", "args": {}, "result": {"ok": True}},
        {"action": "open_app", "args": {"app": "chrome"},
         "result": {"ok": True, "verified": True, "hwnd": 123, "executable": "chrome.exe"}},
        {"action": "press_key", "args": {"keys": ["ctrl", "l"]}, "result": {"ok": True}},
        {"action": "type_text", "args": {"text": "https://www.amazon.com"},
         "result": {"ok": True, "input_method": "clipboard"}},
    ]

    encoded = build_planner_context("Open Chrome and search Amazon for headphones", desktop, history)
    payload = json.loads(encoded)

    assert len(encoded) <= MAX_CONTEXT_CHARS
    assert [step["action"] for step in payload["previous_steps"]] == ["open_app", "press_key", "type_text"]
    assert payload["previous_steps"][0]["result"]["verified"] is True
    assert payload["previous_steps"][-1]["result"] == {"ok": True, "input_method": "clipboard"}
    assert payload["desktop"]["controls"][0]["id"] == "s23_c70"
    assert payload["context_truncated"] is True


def test_oversized_history_drops_older_records_but_preserves_latest_outcome():
    desktop = observation()
    desktop["controls"] = [{"id": "s24_c0", "name": "Search", "control_type": "Edit", "has_keyboard_focus": True}]
    history = [
        {"action": "type_text", "args": {"text": f"record {index}: " + "text " * 300},
         "result": {"ok": False, "error": "Input failed " * 150,
                    "title": "long title " * 150, "executable": "long path " * 150,
                    "input_method": "unicode_keyboard"}}
        for index in range(6)
    ]

    encoded = build_planner_context("Try the search again", desktop, history)
    payload = json.loads(encoded)

    assert len(encoded) <= MAX_CONTEXT_CHARS
    assert len(payload["previous_steps"]) == 1
    latest = payload["previous_steps"][-1]
    assert latest["args"]["text"].startswith("record 5: ")
    assert latest["result"]["ok"] is False
    assert latest["result"]["input_method"] == "unicode_keyboard"
    assert latest["result"]["error"].endswith("[truncated]")


def test_history_keeps_last_six_actions_bounded_text_and_selected_outcomes_only():
    desktop = observation()
    history = [{"step": index, "action": "type_text", "args": {"text": str(index)},
                "result": {"ok": True}} for index in range(8)]
    history[-1] = {
        "action": "type_text", "args": {"text": "long text " * 200, "images": ["SECRET_IMAGE"]},
        "result": {"ok": True, "verified": True, "hwnd": 123, "pid": 234,
                   "executable": "chrome.exe", "title": "Amazon", "input_method": "clipboard",
                   "observation": {"screenshot_base64": "SECRET_SCREENSHOT", "controls": []},
                   "system_userdata": "SECRET_USERDATA", "images": ["SECRET_RESULT_IMAGE"]},
    }
    encoded = build_planner_context("Use the search box", desktop, history)
    payload = json.loads(encoded)
    assert len(payload["previous_steps"]) == 6
    assert payload["previous_steps"][0]["args"]["text"] == "2"
    last = payload["previous_steps"][-1]
    assert len(last["args"]["text"]) == 1000
    assert last["args"]["text"].endswith("[truncated]")
    assert last["result"] == {"ok": True, "verified": True, "hwnd": 123, "pid": 234,
                              "executable": "chrome.exe", "title": "Amazon", "input_method": "clipboard"}
    assert "SECRET" not in encoded
    assert "system_userdata" not in encoded
    assert "observation" not in encoded
    assert "images" not in encoded


def test_window_titles_are_exact_or_omitted_and_foreground_is_never_dropped():
    desktop = observation()
    desktop["windows"] = [{"title": "Exact focus target " + "large " * 1800, "hwnd": 999}]
    desktop["controls"] = [{"id": "s1_c0", "name": "Search", "control_type": "Edit", "has_keyboard_focus": True}]
    payload = json.loads(build_planner_context("Search", desktop, []))
    assert payload["desktop"]["windows"] == []
    assert payload["desktop"]["foreground"]["title"] == "Amazon.com - Google Chrome"
    assert payload["desktop"]["controls"][0]["id"] == "s1_c0"
    assert payload["context_truncated"] is True


def test_normal_task_including_unicode_is_preserved_and_errors_remain_visible():
    desktop = observation()
    desktop.update(uia_available=False, uia_error="UI Automation unavailable: RuntimeError",
                   screenshot_error="Screenshot unavailable: OSError")
    task = 'Type exactly: café 日本語\n"quotes" and \\literal\\'
    encoded = build_planner_context(task, desktop, [])
    payload = json.loads(encoded)
    assert payload["task"] == task
    assert "日本語" in encoded
    assert payload["desktop"]["uia_available"] is False
    assert payload["desktop"]["uia_error"] == desktop["uia_error"]
    assert payload["desktop"]["screenshot_error"] == desktop["screenshot_error"]
    assert encoded == json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


@pytest.mark.parametrize("task", ["X" * (MAX_CONTEXT_CHARS + 1), "\\" * MAX_CONTEXT_CHARS])
def test_unreasonably_large_task_raises_instead_of_silently_truncating(task):
    with pytest.raises(ContextTooLarge):
        build_planner_context(task, observation(), [])


def test_large_mandatory_foreground_identity_also_raises():
    desktop = observation()
    desktop["foreground"]["title"] = "Exact foreground title " + "X" * MAX_CONTEXT_CHARS
    with pytest.raises(ContextTooLarge):
        build_planner_context("Keep the complete task", desktop, [])


def test_latest_action_cannot_vanish_to_make_an_oversized_context_fit():
    desktop = observation()
    task = "X" * 6500
    # This task fits by itself, but its last failure must also stay visible.
    assert len(build_planner_context(task, desktop, [])) <= MAX_CONTEXT_CHARS
    history = [{"action": "type_text", "args": {"text": "typed " * 300},
                "result": {"ok": False, "error": "Failed to insert text " * 100}}]
    with pytest.raises(ContextTooLarge):
        build_planner_context(task, desktop, history)
