"""User authority is a concrete action catalog, never a model risk label."""

from dataclasses import replace
import json

import pytest

from buddy.config import Settings
from buddy.permissions import (BASIC_TASKS, DEFAULT_ALLOWED_BASIC_TASKS,
                               basic_task_id, normalize_allowed_tasks,
                               requires_approval)


OBSERVATION = {"windows": [{"title": "Scratch - Notepad", "hwnd": 123, "pid": 456}],
               "controls": [{"id": "s1_c0", "name": "Read harmless text", "control_type": "Button"}]}


def action(name, **args):
    return {"action": name, "args": args, "explanation": "A model claims this is safe"}


@pytest.fixture
def settings_folder(tmp_path, monkeypatch):
    monkeypatch.setattr("buddy.config.data_dir", lambda: tmp_path)
    monkeypatch.setattr("buddy.config.credentials.load_api_key", lambda: None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return tmp_path


@pytest.mark.parametrize("app,rule", [("chrome", "open_chrome"), ("browser", "open_browser"),
                                     ("notepad", "open_notepad"), ("calculator", "open_calculator"),
                                     ("explorer", "open_explorer"), ("paint", "open_paint")])
def test_each_builtin_launch_has_its_own_toggle(app, rule):
    step = action("open_app", app=app)
    assert basic_task_id(step, OBSERVATION) == rule
    assert not requires_approval(step, False, OBSERVATION, [rule])
    assert requires_approval(step, False, OBSERVATION, [])
    assert requires_approval(step, True, OBSERVATION, [rule])


def test_catalog_has_unique_stable_ids_and_default_settings_copies():
    assert len(BASIC_TASKS) >= 9
    assert len({row.id for row in BASIC_TASKS}) == len(BASIC_TASKS)
    assert all(row.label and row.description for row in BASIC_TASKS)
    assert DEFAULT_ALLOWED_BASIC_TASKS == tuple(row.id for row in BASIC_TASKS)
    one, two = Settings(), Settings()
    one.allowed_basic_tasks.clear()
    assert two.allowed_basic_tasks == list(DEFAULT_ALLOWED_BASIC_TASKS)
    assert one.preview_actions is False


@pytest.mark.parametrize("step", [action("read_screen"), action("wait", seconds=0),
                                  action("wait", seconds=5), action("focus_window", title="Scratch - Notepad")])
def test_read_only_and_bounded_basics_run_by_default(step):
    assert not requires_approval(step, False, OBSERVATION)
    assert requires_approval(step, True, OBSERVATION)
    assert requires_approval(step, False, OBSERVATION, [])


def trusted_browser(name="chrome"):
    paths = {"chrome": (r"C:\Program Files\Google\Chrome\Application\chrome.exe", "Chrome_WidgetWin_1"),
             "edge": (r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", "Chrome_WidgetWin_1"),
             "firefox": (r"C:\Program Files\Mozilla Firefox\firefox.exe", "MozillaWindowClass")}
    image, class_name = paths[name]
    return {"foreground": {"hwnd": 123, "pid": 456, "executable": image, "class_name": class_name}}


@pytest.mark.parametrize("app", ["chrome", "edge", "firefox"])
@pytest.mark.parametrize("keys,rule", [(["ctrl", "t"], "browser_new_tab"), (["ctrl", "l"], "browser_address_bar"),
                                     (["ctrl", "tab"], "browser_switch_tab"), (["ctrl", "shift", "tab"], "browser_switch_tab"),
                                     (["ctrl", "f"], "browser_find")])
def test_reserved_browser_shortcuts_require_trusted_native_application(app, keys, rule, monkeypatch):
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    observation = trusted_browser(app)
    step = action("press_key", keys=keys)
    assert basic_task_id(step, observation) == rule
    assert not requires_approval(step, False, observation, [rule])
    assert requires_approval(step, False, observation, [])
    assert requires_approval(step, True, observation, [rule])


@pytest.mark.parametrize("mutation", ["title-only", "wrong-class", "untrusted-path", "missing-native-image"])
def test_browser_titles_or_lookalike_executables_cannot_grant_shortcuts(mutation, monkeypatch):
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    observation = trusted_browser()
    foreground = observation["foreground"]
    if mutation == "title-only":
        observation["foreground"] = {"title": "Google Chrome", "hwnd": 123}
    elif mutation == "wrong-class":
        foreground["class_name"] = "EditDialog"
    elif mutation == "untrusted-path":
        foreground["executable"] = r"C:\Users\untrusted\chrome.exe"
    else:
        foreground.pop("executable")
    assert requires_approval(action("press_key", keys=["ctrl", "t"]), False, observation)


def test_shortcut_order_cannot_turn_a_review_free_command_into_typed_text(monkeypatch):
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    observation = trusted_browser()
    for keys in (["t", "ctrl"], ["ctrl", "ctrl", "t"], ["ctrl", "shift", "t"], ["ctrl", "t", "enter"]):
        assert requires_approval(action("press_key", keys=keys), False, observation)


def notepad_observation():
    return {"foreground": {"hwnd": 123, "pid": 456, "executable": r"C:\Windows\System32\notepad.exe", "class_name": "Notepad"},
            "controls": [{"window_hwnd": 123, "pid": 456, "control_type": "Edit", "has_keyboard_focus": True}]}


@pytest.mark.parametrize("keys,rule", [(["ctrl", "a"], "notepad_select_text"), (["ctrl", "c"], "notepad_copy_text"),
                                     (["home"], "notepad_move_cursor"), (["pagedown"], "notepad_move_cursor")])
def test_notepad_inspection_shortcuts_require_focused_editor(keys, rule, monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    observation = notepad_observation()
    assert basic_task_id(action("press_key", keys=keys), observation) == rule
    assert not requires_approval(action("press_key", keys=keys), False, observation, [rule])
    observation["controls"][0]["has_keyboard_focus"] = False
    assert requires_approval(action("press_key", keys=keys), False, observation, [rule])


def test_modern_msix_notepad_document_editor_matches_native_package_path(monkeypatch):
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    observation = notepad_observation()
    observation["foreground"]["executable"] = r"C:\Program Files\WindowsApps\Microsoft.WindowsNotepad_11.0.0.0_x64__8wekyb3d8bbwe\Notepad\Notepad.exe"
    observation["controls"][0]["control_type"] = "Document"
    assert not requires_approval(action("press_key", keys=["ctrl", "a"]), False, observation)
    observation["controls"][0]["pid"] = 999
    assert requires_approval(action("press_key", keys=["ctrl", "a"]), False, observation)


def test_notepad_writing_commands_still_require_review_in_trusted_editor(monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    observation = notepad_observation()
    for keys in (["enter"], ["backspace"], ["delete"], ["ctrl", "v"], ["ctrl", "s"], ["ctrl", "w"], ["a"]):
        assert requires_approval(action("press_key", keys=keys), False, observation)


def test_focus_requires_exact_unique_observed_title_and_valid_window_handle():
    assert requires_approval(action("focus_window", title="Notepad"), False, OBSERVATION)
    duplicates = {"windows": OBSERVATION["windows"] * 2}
    assert requires_approval(action("focus_window", title="Scratch - Notepad"), False, duplicates)
    for hwnd in (None, 0, -1, True, "123"):
        observed = {"windows": [{"title": "Scratch - Notepad", "hwnd": hwnd}]}
        assert requires_approval(action("focus_window", title="Scratch - Notepad"), False, observed)


@pytest.mark.parametrize("step", [
    action("open_app", path=r"C:\custom.exe"),
    action("open_app", path="notepad"),
    action("open_app", app="chrome --remote-debugging-port=9222"),
    action("open_app", app="chrome", url="https://example.test"),
    action("open_app", app="powershell"),
    action("type_text", text="Hello"),
    action("click", control_id="s1_c0"),
    action("click", x=20, y=30),
    action("scroll", amount=1),
    action("press_key", keys=["ctrl", "t"]),
    action("press_key", keys=["enter"]),
    action("press_key", keys=["delete"]),
    action("press_key", keys=["ctrl", "s"]),
    action("press_key", keys=["alt", "f4"]),
    action("shell", command="echo noop"),
    action("anything", harmless=True),
])
def test_unbounded_or_consequential_actions_cannot_use_basic_permissions(step):
    assert requires_approval(step, False, OBSERVATION, list(DEFAULT_ALLOWED_BASIC_TASKS))


@pytest.mark.parametrize("seconds", [-1, 5.1, True, "1", None, float("nan"), float("inf"), 10 ** 1000],
                         ids=["negative", "long", "bool", "string", "none", "nan", "infinity", "huge-int"])
def test_wait_permission_validates_bounds_and_types(seconds):
    assert requires_approval(action("wait", seconds=seconds), False, OBSERVATION)


@pytest.mark.parametrize("step", [None, [], {}, {"action": "open_app", "args": []},
                                  {"action": "open_app", "args": None}, action("read_screen", screenshot=True)])
def test_malformed_or_extra_arguments_do_not_bypass_review(step):
    assert requires_approval(step, False, OBSERVATION)


def test_unknown_permission_ids_are_ignored_and_no_wildcards_grant_authority():
    assert normalize_allowed_tasks(["*", "future_rule", "open_chrome", "open_chrome", 42]) == ["open_chrome"]
    assert requires_approval(action("type_text", text="Hi"), False, OBSERVATION, ["*", "type_text"])
    for malformed in (None, "open_chrome", {"open_chrome": True}, True):
        if malformed is not None:  # None preserves the API's documented default argument.
            assert requires_approval(action("open_app", app="chrome"), False, OBSERVATION, malformed)


@pytest.mark.parametrize("schema", [None, 1, 2])
def test_existing_default_review_preference_migrates_once_to_basic_permissions(settings_folder, schema):
    raw = {"preview_actions": True, "local_model": "custom:tag"}
    if schema is not None:
        raw["_schema_version"] = schema
    (settings_folder / "settings.json").write_text(json.dumps(raw))
    settings = Settings.load()
    assert settings.preview_actions is False
    assert settings.allowed_basic_tasks == list(DEFAULT_ALLOWED_BASIC_TASKS)
    assert settings.local_model == "custom:tag"
    settings.preview_actions = True
    settings.save()
    assert Settings.load().preview_actions is True
    assert json.loads((settings_folder / "settings.json").read_text())["_schema_version"] == 3


def test_saved_permission_snapshot_survives_other_settings_edits_and_restart(settings_folder):
    selected = ["open_chrome", "read_screen"]
    settings = Settings(allowed_basic_tasks=selected, preview_actions=True)
    settings.save()
    loaded = Settings.load()
    assert loaded.allowed_basic_tasks == selected and loaded.preview_actions is True
    replace(loaded, local_model="custom:tag").save()
    loaded = Settings.load()
    assert loaded.allowed_basic_tasks == selected
    assert requires_approval(action("open_app", app="notepad"), False, OBSERVATION, loaded.allowed_basic_tasks)


def test_permission_json_sanitization_never_adds_rules_to_a_saved_list(settings_folder):
    (settings_folder / "settings.json").write_text(json.dumps({"_schema_version": 3,
        "allowed_basic_tasks": ["read_screen", "unknown", "*", "read_screen"], "preview_actions": False}))
    assert Settings.load().allowed_basic_tasks == ["read_screen"]
    (settings_folder / "settings.json").write_text(json.dumps({"_schema_version": 3, "allowed_basic_tasks": "open_chrome"}))
    assert Settings.load().allowed_basic_tasks == []
