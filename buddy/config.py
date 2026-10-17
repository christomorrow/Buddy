"""Local preferences with secrets kept separately in Windows Credential Manager."""

from dataclasses import dataclass, field, fields
import json
import os
from pathlib import Path
import unicodedata

from . import credentials
from .permissions import DEFAULT_ALLOWED_BASIC_TASKS, normalize_allowed_tasks


DEFAULT_LIVE_RESPONSE_INSTRUCTIONS = "Keep replies brief. Avoid extra explanation unless I ask."
MAX_LIVE_RESPONSE_INSTRUCTIONS = 4000


def normalize_live_response_instructions(value: object) -> str:
    if not isinstance(value, str):
        return DEFAULT_LIVE_RESPONSE_INSTRUCTIONS
    text = "".join(character for character in value
                   if character in "\n\t" or not unicodedata.category(character).startswith("C"))
    return text.strip()[:MAX_LIVE_RESPONSE_INSTRUCTIONS].rstrip()


def data_dir() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "share"))) / "BuddyMVP"
    root.mkdir(parents=True, exist_ok=True)
    return root


@dataclass
class Settings:
    planner_provider: str = "local"  # local, cloud, hybrid
    ollama_url: str = "http://127.0.0.1:11435"
    local_model: str = "qwen3.5:9b"
    cloud_model: str = "gpt-6.1-sol"
    api_key: str = field(default="", repr=False, metadata={"persist": False})
    use_environment_api_key: bool = True
    credential_error: str = field(default="", repr=False, compare=False, metadata={"persist": False})
    api_key_source: str = field(default="none", repr=False, compare=False, metadata={"persist": False})
    voice_provider: str = "local"  # local, cloud, realtime
    whisper_model: str = "small.en"
    whisper_device: str = "cpu"
    transcription_model: str = "gpt-transcribe"
    realtime_model: str = "gpt-realtime-2.1"
    realtime_voice: str = "marin"
    live_response_instructions: str = DEFAULT_LIVE_RESPONSE_INSTRUCTIONS
    microphone: int = -1
    language: str = "en"
    speak_replies: bool = True
    voice_echo_guard: bool = True
    preview_actions: bool = False
    allowed_basic_tasks: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWED_BASIC_TASKS))
    pause_on_input: bool = True
    share_screenshots: bool = False
    max_steps: int = 20

    def __post_init__(self) -> None:
        self.live_response_instructions = normalize_live_response_instructions(self.live_response_instructions)

    @classmethod
    def load(cls) -> "Settings":
        path = data_dir() / "settings.json"
        allowed = {f.name for f in fields(cls) if f.metadata.get("persist", True)}
        try:
            raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if not isinstance(raw, dict):
                raise ValueError("Settings must be a JSON object")
            obj = cls(**{k: v for k, v in raw.items() if k in allowed})
            # Old releases enabled review for every action by default. Adopt
            # the new basic-task defaults once, then honor the user's new
            # "Always ask" override on subsequent schema-3 saves.
            schema = raw.get("_schema_version", 0)
            if not isinstance(schema, int) or isinstance(schema, bool) or schema < 3:
                obj.preview_actions = False
        except (OSError, TypeError, ValueError):
            obj = cls()
        # v0.2 owns its bundled engine; the URL is read-only in Settings.
        obj.ollama_url = cls().ollama_url
        obj.allowed_basic_tasks = normalize_allowed_tasks(obj.allowed_basic_tasks)
        try:
            saved_key = credentials.load_api_key()
        except credentials.CredentialError as exc:
            # Startup still shows the GUI. The controller reports this error;
            # silently using a different environment key could mask the failure.
            obj.credential_error = str(exc)
            obj.api_key_source = "none"
        else:
            if saved_key is not None:
                obj.api_key = saved_key
                obj.api_key_source = "credential"
            else:
                obj.api_key = os.environ.get("OPENAI_API_KEY", "").strip() if obj.use_environment_api_key is True else ""
                obj.api_key_source = "environment" if obj.api_key else "none"
        return obj

    def save(self, *, persist_api_key: bool = False) -> None:
        # Unrelated setting edits must neither copy an environment key to the
        # vault nor erase a credential that failed to load. The controller opts
        # in only when the user explicitly enters or clears the key.
        if persist_api_key:
            credentials.save_api_key(self.api_key)
            self.credential_error = ""
            self.api_key_source = "credential" if self.api_key.strip() else "none"
            # An explicit clear should remain cleared after restart, even if
            # OPENAI_API_KEY is present in the launching shell's environment.
            self.use_environment_api_key = bool(self.api_key.strip())
        self.live_response_instructions = normalize_live_response_instructions(self.live_response_instructions)
        payload = {f.name: getattr(self, f.name) for f in fields(self) if f.metadata.get("persist", True)}
        payload["allowed_basic_tasks"] = normalize_allowed_tasks(self.allowed_basic_tasks)
        payload["_schema_version"] = 3
        path = data_dir() / "settings.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)
