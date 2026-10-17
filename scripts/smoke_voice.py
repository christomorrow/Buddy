"""Offline speech smoke test with synthetic Windows SAPI audio.

Run with the project's .venv Python. This deliberately downloads tiny.en when
uncached. No microphone is opened, no audio is played, no planner runs, and no
cloud inference is called. The temporary synthetic WAV is removed on exit.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from buddy.config import Settings
from buddy.voice import VoiceService


SENTENCE = "Open Notepad and type Hello from Buddy"


def synthesize_windows_speech(path: Path) -> str:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    voice = stream = None
    try:
        voice = win32com.client.gencache.EnsureDispatch("SAPI.SpVoice")
        stream = win32com.client.gencache.EnsureDispatch("SAPI.SpFileStream")
        stream.Format.Type = win32com.client.constants.SAFT16kHz16BitMono
        stream.Open(str(path), win32com.client.constants.SSFMCreateForWrite)
        voice.AudioOutputStream = stream
        voice.Rate = 0
        description = voice.Voice.GetDescription()
        voice.Speak(SENTENCE, 0)
        stream.Close()
        stream = None
        return description
    finally:
        if stream is not None:
            stream.Close()
        voice = stream = None
        pythoncom.CoUninitialize()


def normalized(text: str) -> str:
    """Ignore case, punctuation, and spacing for the single smoke sentence."""
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def main() -> int:
    settings = Settings(voice_provider="local", whisper_model="tiny.en",
                        whisper_device="cpu", language="en", api_key="",
                        speak_replies=False)
    service = VoiceService(settings, lambda kind, text: print(f"{kind}: {text}", flush=True)
                           if kind in {"status", "error"} else None)
    started = time.perf_counter()
    try:
        with tempfile.TemporaryDirectory(prefix="buddy-synthetic-voice-") as temporary:
            wav = Path(temporary) / "command.wav"
            try:
                voice_name = synthesize_windows_speech(wav)
            except Exception as exc:
                print(json.dumps({"result": "sapi_unavailable", "error": str(exc)}, indent=2))
                return 2
            print(f"Synthetic voice: {voice_name}", flush=True)
            print(f"Synthetic WAV size: {wav.stat().st_size} bytes", flush=True)
            model_path = service.download_model("tiny.en", lambda message: print(message, flush=True))
            inference_started = time.perf_counter()
            transcript = service.transcribe_file(str(wav))
            inference_seconds = time.perf_counter() - inference_started
            matched = normalized(transcript) == normalized(SENTENCE)
            print(json.dumps({
                "result": "pass" if matched else "transcript_mismatch",
                "expected": SENTENCE,
                "transcript": transcript,
                "model": "tiny.en",
                "device": "cpu",
                "model_path": model_path,
                "transcription_seconds": round(inference_seconds, 2),
                "total_seconds": round(time.perf_counter() - started, 2),
                "note": "Synthetic sentence smoke test; not an accuracy benchmark.",
            }, indent=2))
            return 0 if matched else 1
    except Exception as exc:
        traceback.print_exc()
        print(json.dumps({"result": "error", "error": str(exc)}, indent=2))
        return 2
    finally:
        service.stop()


if __name__ == "__main__":
    raise SystemExit(main())
