"""Native Windows entry point, with an optional offscreen UI smoke screenshot."""

from __future__ import annotations

import argparse
import os
import sys


def main():
    # Divert spawned download and desktop workers before parsing GUI args.
    import multiprocessing
    multiprocessing.freeze_support()
    from . import __version__
    parser = argparse.ArgumentParser(description="Buddy desktop MVP")
    parser.add_argument("--version", action="version", version="Buddy " + __version__)
    parser.add_argument("--launch-smoke-report", help="Explicitly open one blank Chrome window through the controller and write a JSON result; no audio or model calls")
    parser.add_argument("--launch-smoke-request", default="Open the Chrome browser again.", help="Standalone Chrome wording to check with --launch-smoke-report")
    parser.add_argument("--gui-smoke-report", help="Explicitly test Chrome through Buddy's real GUI and isolated desktop worker, writing a JSON report; no audio or model calls")
    parser.add_argument("--gui-smoke-request", default="Open the Chrome browser again.")
    parser.add_argument("--gui-smoke-repeat", type=int, default=2)
    parser.add_argument("--gui-smoke-stall", action="store_true", help="Use a synthetic stalled desktop worker to check GUI responsiveness instead of opening Chrome")
    parser.add_argument("--screenshot", help="Render UI offscreen to this PNG and exit; no audio/network/actions")
    parser.add_argument("--screenshot-tab", choices=("assistant", "settings", "allowed"), default="assistant",
                        help="Select the tab for an offscreen UI fixture")
    parser.add_argument("--diagnostics", help="Write a read-only hardware/dependency check as JSON and exit")
    parser.add_argument("--download-smoke", metavar="WHISPER_MODEL", help="Explicitly download a speech model without opening audio or the GUI")
    parser.add_argument("--download-report", help="JSON output for the explicit download smoke test")
    parser.add_argument("--cancel-after", type=float, default=0, help="Cancel the download smoke test after this many seconds")
    parser.add_argument("--credential-smoke-report", help="Check isolated synthetic credential persistence and write a status-only JSON report")
    parser.add_argument("--credential-smoke-operation", choices=("write", "read", "delete"), help=argparse.SUPPRESS)
    parser.add_argument("--credential-smoke-target", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.launch_smoke_report:
        from .launch_smoke import run_launch_smoke
        result = run_launch_smoke(args.launch_smoke_report, args.launch_smoke_request)
        return 0 if result["passed"] else 1
    if args.credential_smoke_operation or args.credential_smoke_target:
        if not (args.credential_smoke_operation and args.credential_smoke_target and args.credential_smoke_report):
            parser.error("Credential smoke child operations require an operation, isolated target, and report")
    if args.credential_smoke_report:
        from .credential_smoke import run_credential_smoke, run_credential_smoke_operation
        if args.credential_smoke_operation:
            result = run_credential_smoke_operation(args.credential_smoke_operation,
                                                    args.credential_smoke_target, args.credential_smoke_report)
        else:
            result = run_credential_smoke(args.credential_smoke_report)
        return 0 if result["ok"] else 1
    if args.download_smoke:
        if not args.download_report:
            parser.error("--download-smoke requires --download-report")
        import json
        from pathlib import Path
        import threading
        import time
        from .config import Settings
        from .voice import VoiceService
        voice = VoiceService(Settings(speak_replies=False), lambda *_: None)
        cancel = threading.Event()
        events = []
        timer = threading.Timer(args.cancel_after, cancel.set) if args.cancel_after > 0 else None
        started = time.monotonic()
        result = {"version": __version__, "model": args.download_smoke,
                  "microphone_used": False, "cloud_inference": False}
        try:
            if timer:
                timer.start()
            result["path"] = voice.download_model(args.download_smoke, events.append, cancel=cancel)
            result["result"] = "ready"
        except Exception as exc:
            result.update(result="cancelled" if cancel.is_set() else "error", error=str(exc))
        finally:
            if timer:
                timer.cancel()
            voice.close()
            result["events"] = events
            result["elapsed_seconds"] = round(time.monotonic() - started, 2)
            target = Path(args.download_report).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(result, indent=2), encoding="utf-8")
        return 0 if result["result"] in {"ready", "cancelled"} else 1
    if args.screenshot:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
    if args.gui_smoke_report:
        from .gui_smoke import run_gui_smoke
        result = run_gui_smoke(args.gui_smoke_report, args.gui_smoke_request,
                               repeat=args.gui_smoke_repeat, stall=args.gui_smoke_stall)
        return 0 if result["passed"] else 1
    if args.diagnostics:
        import json
        import io
        from pathlib import Path
        from .automation import WindowsAutomation, InputMonitor
        from .config import Settings
        from .voice import VoiceService, _wav_bytes
        import faster_whisper
        import ctranslate2
        import numpy as np
        from faster_whisper.audio import decode_audio
        voice = VoiceService(Settings(), lambda *_: None)
        monitor = InputMonitor(lambda: None)
        try:
            devices = voice.devices()
            observation = WindowsAutomation().observe()
            monitor.start()
            silence = np.zeros(16000, dtype=np.float32)
            decoded = decode_audio(io.BytesIO(_wav_bytes(silence, 16000)))
            cached_inference = "not tested (tiny.en not cached)"
            if (voice._model_path("tiny.en") / "model.bin").is_file():
                voice._local_transcribe(silence, Settings(whisper_model="tiny.en", speak_replies=False))
                cached_inference = "passed (synthetic silence with VAD)"
            result = {
                "program_version": __version__,
                "microphones": len(devices),
                "visible_windows": len(observation["windows"]),
                "ui_automation_available": observation.get("uia_available", False),
                "physical_input_monitor": monitor.error or "available",
                "ctranslate2_version": ctranslate2.__version__,
                "local_transcriber_import": faster_whisper.__version__,
                "audio_decoder": "available" if len(decoded) == 16000 else "unexpected output",
                "cached_local_inference": cached_inference,
                "audio_captured": False,
                "network_requests": False,
                "desktop_actions": False,
            }
            target = Path(args.diagnostics).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(result, indent=2), encoding="utf-8")
        finally:
            monitor.stop()
            voice.close()
        return 0
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QFont, QFontDatabase
    from PySide6.QtWidgets import QApplication
    from .config import Settings
    from .ui import BuddyWindow

    app = QApplication(sys.argv[:1])
    if args.screenshot and sys.platform == "win32":
        from pathlib import Path
        font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for font in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(font_dir / font))
    app.setApplicationName("Buddy")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("BuddyMVP")
    app.setFont(QFont("Segoe UI", 10))
    # Offscreen fixtures must never load the user's saved credential.
    settings = Settings() if args.screenshot else Settings.load()
    window = BuddyWindow(settings)
    if args.screenshot:
        window.append_message("You", "Open Notepad and type Hello from Buddy.")
        window.append_message("Buddy", "Opening Notepad is allowed. Review the text insertion, then I’ll check the result.")
        window.append_event("01 · Desktop observed · Notepad available")
        window.show_approval({"action": "type_text", "args": {"text": "Hello from Buddy."}, "explanation": "Insert the requested text into the observed Notepad editor."})
        window.set_status("Review the next action")
        window.tabs.setCurrentIndex({"assistant": 0, "settings": 1, "allowed": 2}[args.screenshot_tab])
        window.show()
        def save():
            from pathlib import Path
            target = Path(args.screenshot).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            window.grab().save(str(target))
            app.quit()
        QTimer.singleShot(500, save)
    else:
        from .controller import Controller
        controller = Controller(window, settings)
        app.aboutToQuit.connect(controller.shutdown)
        window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
