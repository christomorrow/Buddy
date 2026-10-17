from unittest.mock import Mock

from buddy.launch_smoke import run_launch_smoke


def test_reported_request_completes_through_controller_without_model_or_input(tmp_path, monkeypatch):
    desktop = Mock()
    desktop.observe.return_value = {"windows": [], "controls": [], "foreground": {}, "screen": {}}
    desktop.execute.return_value = {"ok": True, "verified": True, "app": "chrome", "hwnd": 42}
    monkeypatch.setattr("buddy.launch_smoke._LaunchDesktop", lambda: desktop)
    report = run_launch_smoke(tmp_path / "launch.json")
    assert report["passed"] and report["outcome"] == "Complete"
    assert report["model_calls"] == 0
    assert desktop.execute.call_args.args[0]["args"] == {"app": "chrome"}


def test_compound_request_cannot_create_desktop_or_execute(tmp_path, monkeypatch):
    desktop = Mock()
    monkeypatch.setattr("buddy.launch_smoke._LaunchDesktop", desktop)
    report = run_launch_smoke(tmp_path / "launch.json", "Open Chrome and type a password")
    assert not report["passed"]
    desktop.assert_not_called()


def test_native_failure_keeps_actual_error_and_does_not_claim_completion(tmp_path, monkeypatch):
    desktop = Mock()
    desktop.observe.return_value = {"windows": [], "controls": [], "foreground": {}, "screen": {}}
    desktop.execute.return_value = {"ok": False, "error": "Chrome was blocked by Windows"}
    monkeypatch.setattr("buddy.launch_smoke._LaunchDesktop", lambda: desktop)
    report = run_launch_smoke(tmp_path / "launch.json")
    assert not report["passed"] and report["outcome"] == "Needs attention"
    assert report["model_calls"] == 0
    assert "Chrome was blocked by Windows" in report["errors"][0]
