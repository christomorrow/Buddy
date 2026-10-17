"""Own Buddy's bundled Ollama process, private port, models, and worker lifetime.

The global Ollama installation and server are never discovered or reused. A
Windows Job Object owns this server and all subsequently created model workers.
"""
from __future__ import annotations

import atexit
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

import requests

PORT = 11435
DEFAULT_URL = f"http://127.0.0.1:{PORT}"
OLLAMA_VERSION = "0.40.0"


def runtime_directory():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "runtime" / "ollama"
    return Path(__file__).resolve().parents[1] / ".cache" / "runtime" / "ollama"


def models_directory():
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / "BuddyMVP" / "models" / "ollama"


def validate_url(url):
    try:
        value = urlparse(url)
        valid = (value.scheme == "http" and value.hostname in {"127.0.0.1", "localhost"}
                 and value.port == PORT and not value.username and not value.password
                 and value.path in {"", "/"} and not value.query and not value.fragment)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise RuntimeError(f"Buddy's private local engine uses {DEFAULT_URL}. Update the local engine URL in Models.")
    return DEFAULT_URL  # Use one canonical IPv4 endpoint for ownership and readiness.


def listener_pid(port=PORT):
    """Return the PID owning an IPv4 listener without trusting its HTTP reply."""
    if os.name != "nt":
        raise RuntimeError("The bundled local engine currently requires Windows.")
    api = ctypes.WinDLL("iphlpapi", use_last_error=True)
    api.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
                                       wintypes.BOOL, wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    api.GetExtendedTcpTable.restype = wintypes.DWORD
    size = wintypes.DWORD()
    result = api.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 3, 0)
    if result not in (0, 122):  # AF_INET / TCP_TABLE_OWNER_PID_LISTENER
        raise RuntimeError("Windows could not inspect private-engine port ownership.")
    buffer = ctypes.create_string_buffer(size.value)
    result = api.GetExtendedTcpTable(buffer, ctypes.byref(size), False, 2, 3, 0)
    if result:
        raise RuntimeError("Windows could not inspect private-engine port ownership.")

    class Row(ctypes.Structure):
        _fields_ = [("state", wintypes.DWORD), ("local_address", wintypes.DWORD),
                    ("local_port", wintypes.DWORD), ("remote_address", wintypes.DWORD),
                    ("remote_port", wintypes.DWORD), ("pid", wintypes.DWORD)]

    count = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD)).contents.value
    if count > (size.value - 4) // ctypes.sizeof(Row):
        raise RuntimeError("Windows returned an invalid TCP ownership table.")
    rows = ctypes.cast(ctypes.addressof(buffer) + 4, ctypes.POINTER(Row))
    for index in range(count):
        if socket.ntohs(rows[index].local_port & 0xFFFF) == port:
            return int(rows[index].pid)
    return None


class _WindowsJob:
    """Closing this non-inheritable job handle kills only Buddy's process tree."""

    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("Private engine ownership currently requires Windows.")
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.api.CreateJobObjectW.restype = wintypes.HANDLE
        self.api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                    ctypes.c_void_p, wintypes.DWORD]
        self.api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.api.OpenProcess.restype = wintypes.HANDLE

        class Limits(ctypes.Structure):
            _fields_ = [("per_process_time", ctypes.c_int64), ("per_job_time", ctypes.c_int64),
                        ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                        ("max_working_set", ctypes.c_size_t), ("active_process_limit", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority_class", wintypes.DWORD),
                        ("scheduling_class", wintypes.DWORD)]

        class Counters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in
                        ("reads", "writes", "others", "read_bytes", "write_bytes", "other_bytes")]

        class Extended(ctypes.Structure):
            _fields_ = [("limits", Limits), ("counters", Counters),
                        ("process_memory_limit", ctypes.c_size_t), ("job_memory_limit", ctypes.c_size_t),
                        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t)]

        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise RuntimeError("Windows could not create private-engine process ownership.")
        limits = Extended()
        limits.limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self.close()
            raise RuntimeError("Windows could not configure private-engine process ownership.")

    def assign(self, process):
        # Popen retains the handle returned by CreateProcess. Reopening by PID
        # could accidentally select a different process if startup exited and
        # Windows reused that PID before job assignment.
        handle = getattr(process, "_handle", None)
        if not handle:
            raise RuntimeError("Windows could not access the retained owned-engine process handle.")
        if not self.api.AssignProcessToJobObject(self.handle, handle):
            raise RuntimeError("Windows could not isolate the engine process tree. No engine was left running.")

    def close(self):
        if getattr(self, "handle", None):
            handle, self.handle = self.handle, None
            self.api.TerminateJobObject(handle, 0)
            self.api.CloseHandle(handle)


class RuntimeManager:
    def __init__(self, *, runtime_dir=None, models_dir=None, process_factory=None,
                 job_factory=None, port_owner=None, version_probe=None, startup_timeout=45):
        self.runtime_dir = Path(runtime_dir) if runtime_dir is not None else runtime_directory()
        self.models_dir = Path(models_dir) if models_dir is not None else models_directory()
        self.executable = self.runtime_dir / "ollama.exe"
        self._spawn = process_factory or subprocess.Popen
        self._job_factory = job_factory or _WindowsJob
        self._port_owner = port_owner or listener_pid
        self._version_probe = version_probe or self._read_version
        self._startup_timeout = startup_timeout
        self._process = None
        self._job = None
        self._start_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._closed = threading.Event()
        self._state = "not_started"
        self._error = None
        self._session = requests.Session()
        self._session.trust_env = False  # Loopback requests must never use an inherited proxy.

    def _read_version(self):
        response = self._session.get(DEFAULT_URL + "/api/version", timeout=(0.5, 1))
        response.raise_for_status()
        version = response.json().get("version")
        if not isinstance(version, str):
            raise RuntimeError("Private engine returned an invalid version.")
        return version.removeprefix("v")

    def _update(self, state, error=None):
        with self._state_lock:
            self._state, self._error = state, error

    def status(self):
        with self._state_lock:
            process = self._process  # Keep a stable reference during concurrent shutdown.
            running = bool(process and process.poll() is None)
            return {"state": self._state, "ready": self._state == "ready" and running,
                    "running": running, "owned": running, "bundled": self.executable.is_file(),
                    "url": DEFAULT_URL, "port": PORT, "version": OLLAMA_VERSION,
                    "pid": process.pid if running else None,
                    "models_dir": str(self.models_dir), "runtime_dir": str(self.runtime_dir),
                    "error": self._error}

    def _stop_owned(self):
        process, job = self._process, self._job
        self._process = self._job = None
        if job:
            job.close()  # Includes every model worker created within this owned job.
        if process and process.poll() is None:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()  # This retained process handle cannot kill a reused PID.
                process.wait(timeout=3)

    def ensure_running(self, url=DEFAULT_URL):
        validate_url(url)
        with self._start_lock:
            if self._closed.is_set():
                raise RuntimeError("Buddy's private engine has shut down.")
            try:
                if self._process and self._process.poll() is None:
                    owner = self._port_owner(PORT)
                    if owner != self._process.pid:
                        raise RuntimeError("The private port is no longer owned by Buddy's engine. Close the conflicting app and retry.")
                    if self._version_probe() != OLLAMA_VERSION:
                        raise RuntimeError("The running private engine version does not match the bundled runtime.")
                    self._update("ready")
                    return self.status()
                self._stop_owned()
                owner = self._port_owner(PORT)
                if owner is not None:
                    raise RuntimeError(f"Port {PORT} is occupied by another process. Close the other Buddy instance or conflicting app; Buddy will not reuse or stop that server.")
                if not self.executable.is_file():
                    raise RuntimeError("Buddy's bundled Ollama runtime is missing. Reinstall Buddy, or run scripts/fetch_ollama_runtime.py for the source checkout.")
                self.models_dir.mkdir(parents=True, exist_ok=True)
                self._update("starting")
                environment = {key: value for key, value in os.environ.items() if not key.startswith("OLLAMA_")}
                environment.update({"OLLAMA_HOST": f"127.0.0.1:{PORT}",
                                    "OLLAMA_MODELS": str(self.models_dir.resolve()),
                                    "OLLAMA_NO_CLOUD": "1", "OLLAMA_KEEP_ALIVE": "5m"})
                self._job = self._job_factory()
                self._process = self._spawn([str(self.executable), "serve"], env=environment,
                    cwd=str(self.runtime_dir), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self._job.assign(self._process)
                deadline = time.monotonic() + self._startup_timeout
                while time.monotonic() < deadline:
                    if self._closed.is_set():
                        raise RuntimeError("Private engine startup cancelled because Buddy is closing.")
                    code = self._process.poll()
                    if code is not None:
                        raise RuntimeError(f"Bundled Ollama exited during startup (code {code}).")
                    owner = self._port_owner(PORT)
                    if owner is not None and owner != self._process.pid:
                        raise RuntimeError("Another process claimed Buddy's private port during startup.")
                    if owner == self._process.pid:
                        try:
                            version = self._version_probe()
                        except (requests.RequestException, ValueError):
                            version = None
                        if version is not None:
                            if version != OLLAMA_VERSION:
                                raise RuntimeError("Bundled Ollama reported an unexpected version.")
                            self._update("ready")
                            return self.status()
                    self._closed.wait(0.1)
                raise RuntimeError("The bundled local engine did not become ready. Close other Buddy instances and retry.")
            except Exception as error:
                self._stop_owned()
                self._update("error", str(error))
                if isinstance(error, RuntimeError):
                    raise
                raise RuntimeError(f"Could not start Buddy's private engine: {error}") from error

    def shutdown(self):
        self._closed.set()  # Cancels a startup loop before waiting on its lock.
        with self._start_lock:
            self._update("shutting_down")
            self._stop_owned()
            self._session.close()
            self._update("stopped")


_manager = None
_manager_lock = threading.Lock()
_module_closed = threading.Event()


def _instance():
    global _manager
    with _manager_lock:
        if _module_closed.is_set():
            raise RuntimeError("Buddy's private engine has shut down.")
        if _manager is None:
            _manager = RuntimeManager()
        return _manager


def ensure_running(url=DEFAULT_URL):
    return _instance().ensure_running(url)


def get_runtime_status():
    with _manager_lock:
        manager, closed = _manager, _module_closed.is_set()
    if manager is not None:
        return manager.status()
    # Status is read-only, including while shutdown races a lazy initializer.
    directory = runtime_directory()
    return {"state": "stopped" if closed else "not_started", "ready": False,
            "running": False, "owned": False, "bundled": (directory / "ollama.exe").is_file(),
            "url": DEFAULT_URL, "port": PORT, "version": OLLAMA_VERSION, "pid": None,
            "models_dir": str(models_directory()), "runtime_dir": str(directory), "error": None}


def shutdown():
    with _manager_lock:
        _module_closed.set()  # Block a late lazy initializer after GUI shutdown.
        manager = _manager
    if manager is not None:
        manager.shutdown()


atexit.register(shutdown)
