"""Speech-model inventory and measured Hugging Face download progress."""

from __future__ import annotations

import fnmatch
import io
import json
import multiprocessing
import os
from pathlib import Path
import queue
import threading
import time
from typing import Any, Callable


# Fallback only if a compatible faster-whisper release hides its repository registry.
# Normal operation obtains all names from available_models() in the installed version.
WHISPER_REPOSITORIES = {
    "tiny.en": "Systran/faster-whisper-tiny.en",
    "tiny": "Systran/faster-whisper-tiny",
    "base.en": "Systran/faster-whisper-base.en",
    "base": "Systran/faster-whisper-base",
    "small.en": "Systran/faster-whisper-small.en",
    "small": "Systran/faster-whisper-small",
    "medium.en": "Systran/faster-whisper-medium.en",
    "medium": "Systran/faster-whisper-medium",
    "large-v1": "Systran/faster-whisper-large-v1",
    "large-v2": "Systran/faster-whisper-large-v2",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large": "Systran/faster-whisper-large-v3",
    "distil-large-v2": "Systran/faster-distil-whisper-large-v2",
    "distil-medium.en": "Systran/faster-distil-whisper-medium.en",
    "distil-small.en": "Systran/faster-distil-whisper-small.en",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "distil-large-v3.5": "distil-whisper/distil-large-v3.5-ct2",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}
ALLOW_PATTERNS = ["config.json", "preprocessor_config.json", "model.bin",
                  "tokenizer.json", "vocabulary.*"]
REQUIRED_FILES = {"config.json", "model.bin", "tokenizer.json"}
MANIFEST_NAME = "buddy-model.json"


class ModelDownloadCancelled(RuntimeError):
    pass


class _DownloadProcessHandle:
    """Terminate the worker and every native thread/process owned by its job."""

    def __init__(self, process, job=None):
        self.process = process
        self.job = job
        self.lock = threading.Lock()

    def stop(self) -> None:
        with self.lock:
            try:
                if self.process.is_alive():
                    self.process.terminate()
            except (OSError, ValueError, AttributeError, AssertionError):
                pass
            if self.job is not None:
                self.job.close()
                self.job = None
            try:
                self.process.join(timeout=2)
                if self.process.is_alive():
                    self.process.kill()
                    self.process.join(timeout=2)
                if self.process.is_alive():
                    raise RuntimeError("Speech download worker could not be stopped")
            except (ValueError, AttributeError, AssertionError):
                pass  # Another cleanup path has already disposed of the process.


def _download_worker(name: str, path: str, updates) -> None:
    """Spawn target: no API key, microphone, Qt, or desktop controller is passed in."""
    try:
        result = download_whisper_model(name, Path(path),
                                       lambda payload: updates.put(("progress", payload)))
        updates.put(("result", result))
    except Exception as exc:
        updates.put(("failed", str(exc)))


def download_whisper_model_isolated(name: str, path: Path, progress: Callable[[dict], None],
                                    cancelled: Callable[[], bool] | None = None,
                                    on_process: Callable | None = None,
                                    *, _worker_target=None) -> str:
    """Forward progress from an isolated worker and stop it promptly on cancellation.

    Hugging Face uses native transfer threads and executor shutdown waits; isolating
    them avoids keeping Buddy alive after its window closes. Cached models need no
    worker or network. The private target override exercises cancellation offline.
    """
    cancelled = cancelled or (lambda: False)
    handle = None
    updates = None
    saw_error = False
    try:
        if cancelled():
            raise ModelDownloadCancelled("Speech model download cancelled")
        if validate_whisper_model(path):
            def cached_progress(payload):
                if cancelled():
                    raise ModelDownloadCancelled("Speech model download cancelled")
                progress(payload)
            return download_whisper_model(name, path, cached_progress)
        progress({"kind": "speech", "model": name, "state": "downloading",
                  "status": "Starting speech model download worker…"})
        if cancelled():
            raise ModelDownloadCancelled("Speech model download cancelled")
        context = multiprocessing.get_context("spawn")
        updates = context.Queue()
        process = context.Process(target=_worker_target or _download_worker,
                                  args=(name, str(path), updates),
                                  name="Buddy speech model download", daemon=True)
        job = None
        if os.name == "nt":
            from .runtime import _WindowsJob
            job = _WindowsJob()
        handle = _DownloadProcessHandle(process, job)
        try:
            process.start()
            if job is not None:
                # multiprocessing retains CreateProcess's handle in its _popen;
                # use that handle rather than reopening the potentially reused PID.
                job.assign(process._popen)
        except Exception:
            handle.stop()
            raise
        if on_process is not None:
            on_process(handle)
        while True:
            if cancelled():
                raise ModelDownloadCancelled("Speech model download cancelled; partial files can be resumed")
            try:
                kind, payload = updates.get(timeout=0.15)
            except queue.Empty:
                if not process.is_alive():
                    # A child that exits normally flushes its Queue before exiting.
                    # Drain anything that raced with is_alive() before flagging failure.
                    try:
                        kind, payload = updates.get(timeout=0.15)
                    except queue.Empty:
                        raise RuntimeError("Speech download worker exited before reporting a result")
                else:
                    continue
            if kind == "progress":
                if isinstance(payload, dict):
                    saw_error |= payload.get("state") == "error"
                    progress(payload)
            elif kind == "result":
                if cancelled():
                    raise ModelDownloadCancelled("Speech model download cancelled")
                return str(payload)
            elif kind == "failed":
                raise RuntimeError(str(payload))
    except Exception as exc:
        if not saw_error:
            progress({"kind": "speech", "model": name, "state": "error",
                      "status": str(exc), "cancelled": isinstance(exc, ModelDownloadCancelled)})
        raise
    finally:
        if handle is not None:
            handle.stop()
            if on_process is not None:
                on_process(None)
            try:
                handle.process.close()
            except (OSError, ValueError):
                pass
        if updates is not None:
            updates.cancel_join_thread()
            updates.close()


def whisper_registry() -> dict[str, str]:
    """Read the installed backend's complete catalog without contacting the network."""
    try:
        from faster_whisper import utils
    except ImportError:
        return dict(WHISPER_REPOSITORIES)
    available = list(utils.available_models())
    registry = getattr(utils, "_MODELS", {})
    registry = registry if isinstance(registry, dict) else {}
    return {name: registry.get(name, WHISPER_REPOSITORIES.get(name, ""))
            for name in available if isinstance(name, str)}


def validate_whisper_model(path: Path, expected_sizes: dict[str, int] | None = None) -> bool:
    """Check complete usable files without loading multi-gigabyte model weights."""
    try:
        for name in REQUIRED_FILES:
            file = path / name
            if not file.is_file() or file.stat().st_size == 0:
                return False
        config = json.loads((path / "config.json").read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            return False
        # Native tokenizer parsing verifies its entire structure, not just JSON syntax.
        from tokenizers import Tokenizer
        Tokenizer.from_file(str(path / "tokenizer.json"))
        model_file = path / "model.bin"
        with model_file.open("rb") as binary:
            if model_file.stat().st_size < 256 or b"WhisperSpec" not in binary.read(128):
                return False
        sizes = expected_sizes
        if sizes is None and (path / MANIFEST_NAME).is_file():
            manifest = json.loads((path / MANIFEST_NAME).read_text(encoding="utf-8"))
            sizes = manifest.get("files")
            if not isinstance(sizes, dict) or not REQUIRED_FILES.issubset(sizes):
                return False
        if sizes is not None:
            for name, expected in sizes.items():
                if (not isinstance(name, str) or Path(name).name != name
                        or not isinstance(expected, int) or expected <= 0
                        or not (path / name).is_file()
                        or (path / name).stat().st_size != expected):
                    return False
        preprocessor = path / "preprocessor_config.json"
        if preprocessor.exists() and not isinstance(
                json.loads(preprocessor.read_text(encoding="utf-8")), dict):
            return False
        return True
    except Exception:
        # tokenizers raises its own native Exception on malformed tokenizer content.
        return False


class _DownloadProgress:
    def __init__(self, model: str, callback: Callable[[dict], None],
                 total: int | None, cached_bytes: int):
        self.model = model
        self.callback = callback
        self.total = total
        self.cached_bytes = cached_bytes
        self.completed = cached_bytes
        self._bar_values: dict[int, int] = {}
        self._last_emit = 0.0
        self._lock = threading.RLock()

    def emit(self, status: str, *, state: str = "downloading", force: bool = False) -> None:
        with self._lock:
            now = time.monotonic()
            if not force and now - self._last_emit < 0.1:
                return
            self._last_emit = now
            event: dict[str, Any] = {"kind": "speech", "model": self.model,
                                     "state": state, "status": status,
                                     "completed": self.completed}
            if self.total is not None and self.total > 0:
                event["total"] = self.total
                event["percent"] = min(100.0, self.completed * 100 / self.total)
            self.callback(event)

    def update_bar(self, bar: Any, *, force: bool = False) -> None:
        if getattr(bar, "unit", "") != "B":
            return  # A count of fetched files is not a byte percentage.
        name = getattr(bar, "_buddy_name", "")
        if name.endswith(".transfer"):
            return  # Xet network bytes can be compressed/deduplicated.
        with self._lock:
            value = max(0, int(getattr(bar, "n", 0) or 0))
            if name == "huggingface_hub.snapshot_download":
                measured = self.cached_bytes + value
            elif not name:
                # Older hub versions expose separate per-file byte bars.
                self._bar_values[id(bar)] = value
                measured = self.cached_bytes + sum(self._bar_values.values())
            else:
                return
            self.completed = max(self.completed, measured)
            if self.total is not None:
                self.completed = min(self.completed, self.total)
            megabytes = self.completed / (1024 * 1024)
            status = f"Downloading Whisper {self.model}: {megabytes:.1f} MiB reconstructed"
            if self.total is not None:
                status += f" of {self.total / (1024 * 1024):.1f} MiB"
            self.emit(status, force=force)

    def tqdm_class(self):
        from huggingface_hub.utils import tqdm as HubTqdm
        from tqdm.auto import tqdm as BaseTqdm
        tracker = self

        class BuddyDownloadTqdm(HubTqdm):
            def __init__(self, *args, **kwargs):
                self._buddy_name = kwargs.pop("name", "")
                # Keep counters running even in a windowed exe / non-TTY process.
                # Use the base initializer to bypass Hub's global display-disable flag.
                kwargs["disable"] = False
                kwargs["file"] = io.StringIO()
                BaseTqdm.__init__(self, *args, **kwargs)

            def display(self, *args, **kwargs):
                tracker.update_bar(self)
                return True

            def update(self, n=1):
                result = BaseTqdm.update(self, n)
                tracker.update_bar(self)
                return result

            def close(self):
                if hasattr(self, "n"):
                    tracker.update_bar(self, force=True)
                BaseTqdm.close(self)

        return BuddyDownloadTqdm


def download_whisper_model(name: str, path: Path, progress: Callable[[dict], None]) -> str:
    """Download a pinned snapshot and emit real measured byte progress, then validate."""
    tracker = _DownloadProgress(name, progress, total=None, cached_bytes=0)
    tracker.emit(f"Resolving Whisper {name} download…", force=True)
    try:
        registry = whisper_registry()
        repo = registry.get(name)
        if not repo:
            raise ValueError("This Whisper model has no supported download repository")
        if validate_whisper_model(path):
            sizes = {file.name: file.stat().st_size for file in path.iterdir()
                     if file.is_file() and any(fnmatch.fnmatch(file.name, pattern) for pattern in ALLOW_PATTERNS)}
            tracker.total = tracker.completed = sum(sizes.values())
            tracker.emit(f"Whisper {name} is already installed and ready.", state="ready", force=True)
            return str(path)

        from huggingface_hub import HfApi, snapshot_download
        # The complete metadata gives one accurate total before parallel transfers
        # begin; pin the same commit so a changed branch cannot change that total.
        info = HfApi().model_info(repo, files_metadata=True, token=False)
        files = [file for file in info.siblings
                 if any(fnmatch.fnmatch(file.rfilename, pattern) for pattern in ALLOW_PATTERNS)]
        names = {file.rfilename for file in files}
        if not REQUIRED_FILES.issubset(names):
            raise RuntimeError("The speech model repository is missing required model/tokenizer/config files")
        known_sizes = {file.rfilename: file.size for file in files
                       if isinstance(file.size, int) and file.size > 0}
        total_known = len(known_sizes) == len(files)
        tracker.total = sum(known_sizes.values()) if total_known else None
        # A user-requested retry must also repair files whose cache metadata still
        # says they are complete, despite failed local content/size validation.
        repair_invalid = all((path / name).is_file() for name in REQUIRED_FILES)
        tracker.cached_bytes = tracker.completed = sum(
            size for filename, size in known_sizes.items()
            if not repair_invalid and (path / filename).is_file()
            and (path / filename).stat().st_size == size)
        tracker.emit(f"Downloading Whisper {name} from Hugging Face…", force=True)
        path.mkdir(parents=True, exist_ok=True)
        result = snapshot_download(repo, revision=info.sha, local_dir=str(path),
                                   token=False, allow_patterns=ALLOW_PATTERNS,
                                   force_download=repair_invalid, max_workers=4,
                                   tqdm_class=tracker.tqdm_class())
        tracker.emit(f"Verifying Whisper {name} model files…", force=True)
        if not validate_whisper_model(path, known_sizes):
            raise RuntimeError("The speech model download is incomplete or invalid. Retry Download speech model.")
        # Record actual final sizes, also for metadata-less endpoints, so later
        # partial/truncated files will be recognized without another network call.
        actual_sizes = {file.rfilename: (path / file.rfilename).stat().st_size for file in files}
        if not validate_whisper_model(path, actual_sizes):
            raise RuntimeError("The speech model download contains missing or empty model files. Retry Download speech model.")
        manifest = {"repository": repo, "revision": info.sha, "files": actual_sizes}
        temp = path / (MANIFEST_NAME + ".tmp")
        temp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        temp.replace(path / MANIFEST_NAME)
        tracker.total = tracker.completed = sum(actual_sizes.values())
        tracker.emit(f"Whisper {name} is installed and ready for local transcription.",
                     state="ready", force=True)
        return str(result)
    except Exception as exc:
        tracker.emit(f"Whisper {name} download failed: {exc}", state="error", force=True)
        raise
