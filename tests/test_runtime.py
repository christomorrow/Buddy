"""Private runtime ownership, lifecycle, routing, and archive containment tests."""
import os
import json
import ctypes
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
import zipfile

from buddy.runtime import (DEFAULT_URL, OLLAMA_VERSION, PORT, RuntimeManager,
                           _WindowsJob, listener_pid, validate_url)
from scripts.fetch_ollama_runtime import extract_checked, safe_member


class Process:
    pid = 12345

    def __init__(self):
        self.code = None
        self.killed = False

    def poll(self):
        return self.code

    def wait(self, timeout):
        if self.code is None:
            raise subprocess.TimeoutExpired("mock-owned-server", timeout)
        return self.code

    def kill(self):
        self.killed = True
        self.code = 0


class Job:
    def __init__(self):
        self.process = None
        self.close_count = 0
        self.worker_alive = False

    def assign(self, process):
        self.process = process
        self.worker_alive = True

    def close(self):
        self.close_count += 1
        if self.process:
            self.process.code = 0
        self.worker_alive = False


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.runtime = self.root / "runtime"
        self.runtime.mkdir()
        (self.runtime / "ollama.exe").write_bytes(b"Mock binary, never executed")
        self.processes = []
        self.jobs = []
        self.spawn_calls = []

        def spawn(*args, **kwargs):
            self.spawn_calls.append((args, kwargs))
            process = Process()
            self.processes.append(process)
            return process

        def job():
            result = Job()
            self.jobs.append(result)
            return result

        def owner(port):
            self.assertEqual(port, PORT)
            return self.processes[-1].pid if self.processes and self.processes[-1].poll() is None else None

        self.manager = RuntimeManager(runtime_dir=self.runtime, models_dir=self.root / "models",
            process_factory=spawn, job_factory=job, port_owner=owner,
            version_probe=lambda: OLLAMA_VERSION, startup_timeout=1)
        self.addCleanup(self.manager.shutdown)

    def test_start_owns_private_port_models_and_process_tree(self):
        status = self.manager.ensure_running(DEFAULT_URL)
        self.assertTrue(status["ready"])
        self.assertTrue(status["owned"])
        self.assertEqual(status["version"], OLLAMA_VERSION)
        args, kwargs = self.spawn_calls[0]
        self.assertEqual(args[0], [str(self.runtime / "ollama.exe"), "serve"])
        self.assertEqual(kwargs["env"]["OLLAMA_HOST"], "127.0.0.1:11435")
        self.assertEqual(kwargs["env"]["OLLAMA_MODELS"], str((self.root / "models").resolve()))
        self.assertEqual(kwargs["env"]["OLLAMA_NO_CLOUD"], "1")
        self.assertTrue(self.jobs[0].worker_alive)
        self.manager.shutdown()
        self.assertFalse(self.jobs[0].worker_alive)
        self.assertEqual(self.jobs[0].close_count, 1)
        self.assertFalse(self.manager.status()["running"])

    def test_existing_owned_engine_is_reused_without_duplicate_spawn(self):
        self.manager.ensure_running()
        self.manager.ensure_running("http://localhost:11435/")
        self.assertEqual(len(self.processes), 1)

    def test_status_survives_concurrent_process_reference_clear(self):
        self.manager.ensure_running()

        def poll_while_stopping():
            self.manager._process = None
            return None

        self.processes[0].poll = poll_while_stopping
        self.assertEqual(self.manager.status()["pid"], Process.pid)

    def test_unowned_occupied_private_port_is_never_reused_or_stopped(self):
        self.manager._port_owner = lambda port: 99999
        with self.assertRaisesRegex(RuntimeError, "occupied"):
            self.manager.ensure_running()
        self.assertEqual(self.processes, [])
        self.assertEqual(self.jobs, [])
        self.assertFalse(self.manager.status()["owned"])

    def test_port_claimed_by_other_process_during_startup_stops_only_owned_job(self):
        calls = []

        def owner(port):
            calls.append(port)
            return None if len(calls) == 1 else 99999

        self.manager._port_owner = owner
        with self.assertRaisesRegex(RuntimeError, "claimed"):
            self.manager.ensure_running()
        self.assertEqual(self.jobs[0].close_count, 1)
        self.assertFalse(self.jobs[0].worker_alive)

    def test_wrong_runtime_version_is_rejected_and_owned_workers_stopped(self):
        self.manager._version_probe = lambda: "0.1.0"
        with self.assertRaisesRegex(RuntimeError, "unexpected version"):
            self.manager.ensure_running()
        self.assertFalse(self.jobs[0].worker_alive)
        self.assertFalse(self.manager.status()["running"])

    def test_missing_bundle_never_searches_global_path(self):
        (self.runtime / "ollama.exe").unlink()
        with self.assertRaisesRegex(RuntimeError, "missing"):
            self.manager.ensure_running()
        self.assertEqual(self.spawn_calls, [])

    def test_concurrent_start_requests_spawn_exactly_one_owned_process(self):
        barrier = threading.Barrier(5)
        outcomes = []

        def start():
            barrier.wait()
            outcomes.append(self.manager.ensure_running())

        threads = [threading.Thread(target=start) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
        self.assertEqual(len(outcomes), 5)
        self.assertEqual(len(self.spawn_calls), 1)
        self.assertTrue(all(item["ready"] for item in outcomes))

    def test_shutdown_interrupts_startup_and_stops_workers(self):
        entered = threading.Event()
        failures = []

        def unready():
            entered.set()
            return None

        def start():
            try:
                self.manager.ensure_running()
            except RuntimeError as error:
                failures.append(str(error))

        self.manager._version_probe = unready
        thread = threading.Thread(target=start)
        thread.start()
        self.assertTrue(entered.wait(2))
        self.manager.shutdown()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(failures), 1)
        self.assertFalse(self.jobs[0].worker_alive)
        self.assertEqual(self.manager.status()["state"], "stopped")

    def test_job_assignment_failure_stops_only_owned_server(self):
        failure = Job()
        failure.assign = Mock(side_effect=RuntimeError("Job assignment rejected"))
        self.manager._job_factory = lambda: failure
        with self.assertRaisesRegex(RuntimeError, "assignment"):
            self.manager.ensure_running()
        self.assertEqual(failure.close_count, 1)
        # Assignment failed before inheritance; retained root handle is stopped.
        self.assertTrue(self.processes[0].killed)

    def test_inherited_cloud_or_global_ollama_configuration_is_removed(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"OLLAMA_HOST": "0.0.0.0:11434", "OLLAMA_API_KEY": "DO_NOT_COPY",
                                     "OLLAMA_REMOTES": "remote", "OLLAMA_MODELS": "global-models"}):
            self.manager.ensure_running()
        environment = self.spawn_calls[0][1]["env"]
        self.assertNotIn("OLLAMA_API_KEY", environment)
        self.assertNotIn("OLLAMA_REMOTES", environment)
        self.assertEqual(environment["OLLAMA_HOST"], "127.0.0.1:11435")


class ValidationTests(unittest.TestCase):
    def test_job_assignment_requires_retained_handle_instead_of_reopening_pid(self):
        from types import SimpleNamespace
        job = _WindowsJob.__new__(_WindowsJob)
        job.handle = 123
        job.api = SimpleNamespace(OpenProcess=Mock(), AssignProcessToJobObject=Mock())
        with self.assertRaisesRegex(RuntimeError, "retained"):
            job.assign(SimpleNamespace(pid=987))
        job.api.OpenProcess.assert_not_called()
        job.api.AssignProcessToJobObject.assert_not_called()

    def test_local_requests_bypass_inherited_http_and_all_proxies(self):
        import requests
        from unittest.mock import patch
        from buddy.models import OllamaClient
        observed = []

        def send(session, prepared, **kwargs):
            observed.append((prepared.url, kwargs.get("proxies", {})))
            response = requests.Response()
            response.status_code = 200
            response.url = prepared.url
            if prepared.url.endswith("/api/show"):
                payload = {"capabilities": ["completion"]}
            elif prepared.url.endswith("/api/chat"):
                payload = {"message": {"content": '{"action":"done"}'}}
            elif prepared.url.endswith("/api/tags"):
                payload = {"models": []}
            else:
                payload = {"status": "success"}
            response._content = (json.dumps(payload) + "\n").encode()
            response._content_consumed = True
            return response

        proxy_environment = {"HTTP_PROXY": "http://proxy.invalid:8080", "HTTPS_PROXY": "http://proxy.invalid:8080",
                             "ALL_PROXY": "http://all-proxy.invalid:8080", "NO_PROXY": "",
                             "http_proxy": "http://proxy.invalid:8080", "all_proxy": "http://all-proxy.invalid:8080", "no_proxy": ""}
        with patch.dict(os.environ, proxy_environment), patch.object(OllamaClient, "ensure_running"), \
             patch.object(requests.Session, "send", new=send):
            client = OllamaClient(DEFAULT_URL)
            client.list_models()
            client.chat("test-local", [{"role": "user", "content": "Private context"}])
            client.pull_model("test-local", lambda progress: None)
        self.assertEqual(len(observed), 5)
        self.assertTrue(all(url.startswith(DEFAULT_URL) and not proxies for url, proxies in observed))

    def test_shutdown_before_lazy_initialization_prevents_late_engine_start(self):
        from unittest.mock import patch
        from buddy import runtime
        with patch.object(runtime, "_manager", None), patch.object(runtime, "_module_closed", threading.Event()), \
             patch.object(runtime, "RuntimeManager") as factory:
            runtime.shutdown()
            with self.assertRaisesRegex(RuntimeError, "shut down"):
                runtime.ensure_running()
            self.assertEqual(runtime.get_runtime_status()["state"], "stopped")
            factory.assert_not_called()

    def test_only_private_loopback_url_is_accepted(self):
        self.assertEqual(validate_url("http://localhost:11435"), DEFAULT_URL)
        for url in ("http://127.0.0.1:11434", "http://remote.example:11435", "http://0.0.0.0:11435",
                    "https://localhost:11435", "http://user:key@localhost:11435", "http://localhost:11435/path",
                    "http://localhost:11435?query=1", "http://localhost:11435#fragment", "http://localhost:bad"):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                validate_url(url)

    def test_archive_paths_cannot_escape_workspace_destination(self):
        for name in ("../outside.exe", "..\\outside.exe", "/outside.exe", "C:\\outside.exe", "a/../../x"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                safe_member(name)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as package:
                package.writestr("../outside.exe", "never extract")
            with self.assertRaises(ValueError):
                extract_checked(archive, root / "target")
            self.assertFalse((root / "outside.exe").exists())

    @unittest.skipUnless(os.name == "nt", "Native Windows ownership check")
    def test_native_listener_pid_identifies_only_our_temporary_socket(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            self.assertEqual(listener_pid(listener.getsockname()[1]), os.getpid())

    @unittest.skipUnless(os.name == "nt", "Native Windows process-tree ownership")
    def test_native_job_shutdown_kills_its_controlled_worker_child(self):
        import sys
        from ctypes import wintypes
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gate, ready = root / "start", root / "ready.json"
            # The child is launched only after its parent is assigned to our
            # job, exactly as Ollama's later model workers are launched.
            code = ("import pathlib,subprocess,sys,time,json,os\n"
                    "gate=pathlib.Path(sys.argv[1]); ready=pathlib.Path(sys.argv[2])\n"
                    "while not gate.exists(): time.sleep(.01)\n"
                    "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\n"
                    "ready.write_text(json.dumps({'parent':os.getpid(),'child':child.pid}))\n"
                    "time.sleep(60)\n")
            executable = str(Path(sys.base_prefix) / "python.exe")
            process = subprocess.Popen([executable, "-c", code, str(gate), str(ready)],
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            job = _WindowsJob()
            handle = None
            try:
                job.assign(process)
                gate.write_text("start")
                deadline = time.monotonic() + 5
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertTrue(ready.exists())
                identifiers = json.loads(ready.read_text())
                self.assertEqual(identifiers["parent"], process.pid)
                api = job.api
                api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                api.OpenProcess.restype = wintypes.HANDLE
                api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                handle = api.OpenProcess(0x100000, False, identifiers["child"])
                self.assertTrue(handle)
                job.close()
                self.assertEqual(api.WaitForSingleObject(handle, 5000), 0)
                process.wait(timeout=5)
            finally:
                job.close()
                if handle:
                    job.api.CloseHandle(handle)
                if process.poll() is None:
                    process.kill()  # Retained handle of this fixture only.
                    process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
