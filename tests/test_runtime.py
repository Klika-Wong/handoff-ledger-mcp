"""Local IPC regressions using disposable state and the actual platform aliases."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import runtime


class StdioBootstrap(unittest.TestCase):
    def test_skip_broker_only_for_single_launchers_in_a_job(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from handoff_ledger_mcp.idle import Link, _READY

        project = SimpleNamespace(project="fixture", exchange_dir_name="db", memory_dir_name="notes")
        for single, owner, direct in [(True, 42, True), (True, None, False), (False, 42, False)]:
            with self.subTest(single=single, owner=owner):
                link = Link(project, {}, None, single_stdio=single)
                worker = MagicMock()
                worker.stdout.readline.return_value = _READY
                with patch.object(runtime, "_job_owner", return_value=owner), \
                        patch.object(runtime, "connect") as broker, \
                        patch.object(link, "_dedicated", return_value=worker) as dedicated, \
                        patch.object(link, "_attach") as attach:
                    link.start()
                self.assertEqual(broker.call_count, int(not direct))
                self.assertEqual(dedicated.call_count, int(direct))
                attach.assert_called_once_with(worker if direct else broker.return_value)


class StartupGate(unittest.TestCase):
    def test_stale_absence_cannot_truncate_another_starters_gate(self):
        from handoff_ledger_mcp.runner_lock import _exclusive_runner_lock, _is_locked

        with tempfile.TemporaryDirectory() as tmp:
            gate = Path(tmp).resolve() / "startup.lock"
            exists = Path.exists
            with _exclusive_runner_lock(gate):
                # The contender checked for the file before the owner created it.
                with patch.object(Path, "exists", lambda p: False if p == gate else exists(p)):
                    with self.assertRaisesRegex(ValueError, "already running"):
                        with _exclusive_runner_lock(gate):
                            self.fail("second owner")
                self.assertTrue(_is_locked(gate))
            self.assertFalse(_is_locked(gate))
            self.assertEqual(gate.read_bytes(), b"0")


@unittest.skipUnless(os.name == "nt", "Windows Job Object lifetime")
class ControllerLifetime(unittest.TestCase):
    def test_closing_first_client_job_keeps_second_client_alive(self):
        import subprocess
        import threading
        import win32api
        import win32job

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()

        def start(role):
            proc = subprocess.Popen(
                [sys.executable, "-m", "handoff_ledger_mcp", "--project", str(root),
                 "--home", str(root / "notes"), "serve", "--agent", "host", "--instance", role],
                cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
                env=dict(os.environ, PYTHONUTF8="1"))
            timer = threading.Timer(45, proc.kill)
            timer.start()

            def cleanup():
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
                proc.stdin.close()
            self.addCleanup(cleanup)
            return proc

        def request(proc, key, method, **params):
            frame = dict(jsonrpc="2.0", method=method, params=params)
            if key is not None:
                frame["id"] = key
            proc.stdin.write(json.dumps(frame) + "\n")
            proc.stdin.flush()
            while key is not None:
                line = proc.stdout.readline()
                self.assertTrue(line, "Client lost its worker")
                response = json.loads(line)
                if response.get("id") == key:
                    self.assertNotIn("error", response)
                    return response["result"]

        def initialize(proc):
            request(proc, 1, "initialize", protocolVersion="2025-06-18",
                    capabilities={}, clientInfo=dict(name="job-test", version="1"))
            request(proc, None, "notifications/initialized")
            self.assertTrue(request(proc, 2, "tools/list")["tools"])

        job = win32job.CreateJobObject(None, "")
        try:
            kind = win32job.JobObjectExtendedLimitInformation
            info = win32job.QueryInformationJobObject(job, kind)
            info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, kind, info)
            first = start("first")
            win32job.AssignProcessToJobObject(job, int(first._handle))
            initialize(first)
            second = start("second")
            initialize(second)
            first.stdin.close()
            self.assertEqual(first.wait(timeout=15), 0)
        finally:
            win32api.CloseHandle(job)
        result = request(second, 3, "tools/call", name="handoff_status", arguments={})
        self.assertEqual(result["structuredContent"]["identity"], "host:second")
        second.stdin.close()
        self.assertEqual(second.wait(timeout=15), 0)


@unittest.skipIf(os.name == "nt", "Unix socket permissions")
class Endpoint(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS system aliases")
    def test_startup_gate_accepts_system_tmp(self):
        from handoff_ledger_mcp.service import _exclusive_runner_lock

        folder = runtime._directory()
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            with _exclusive_runner_lock(Path(tmp) / "startup.lock"):
                self.assertEqual(folder, folder.resolve())
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_private_socket_and_last_close(self):
        with tempfile.TemporaryDirectory(dir=runtime._directory()) as tmp:
            folder = Path(tmp)
            slot = folder / ("a" * 32)
            sockets = []

            def inspect(listener):
                name, _, pid = json.loads(slot.read_bytes())
                self.assertEqual(pid, os.getpid())
                socket = folder / name
                self.assertTrue(stat.S_ISSOCK(socket.stat().st_mode))
                sockets.append(socket)
                for path in (slot, socket):
                    self.assertEqual(path.stat().st_uid, os.geteuid())
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            with patch.object(runtime, "_directory", return_value=folder), \
                    patch.object(runtime, "_run", side_effect=inspect):
                runtime._host(slot.name)
            self.assertFalse(slot.exists())
            self.assertFalse(sockets[0].exists())

    def test_failed_chmod_does_not_publish(self):
        with tempfile.TemporaryDirectory(dir=runtime._directory()) as tmp:
            folder = Path(tmp)
            with patch.object(runtime, "_directory", return_value=folder), \
                    patch.object(runtime, "_run") as run, \
                    patch("os.chmod", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    runtime._host("a" * 32)
                run.assert_not_called()
            self.assertEqual(list(folder.iterdir()), [])

    def test_cleanup_requires_dead_owner_and_refused_socket(self):
        import socket

        with tempfile.TemporaryDirectory(dir=runtime._directory()) as tmp:
            folder = Path(tmp)
            slot = folder / ("c" * 32)
            endpoint = folder / ("d" * 32)
            slot.write_text(json.dumps([endpoint.name, None, os.getpid()]))
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(endpoint))
                listener.listen()
                with patch("os.kill", side_effect=ProcessLookupError):
                    runtime._remove_stale_socket(slot)
                self.assertTrue(endpoint.exists())
            runtime._remove_stale_socket(slot)
            self.assertTrue(endpoint.exists())
            with patch("os.kill", side_effect=ProcessLookupError):
                runtime._remove_stale_socket(slot)
                self.assertFalse(endpoint.exists())
                endpoint.write_bytes(b"keep")
                runtime._remove_stale_socket(slot)
                self.assertEqual(endpoint.read_bytes(), b"keep")


class Bootstrap(unittest.TestCase):
    def test_bad_ready_closes_pipe_before_dedicated_fallback(self):
        from unittest.mock import Mock
        from handoff_ledger_mcp.idle import Link, _READY

        for response in (None, b"bad", EOFError(), OSError()):
            with self.subTest(response=response):
                pipe = Mock()
                pipe.poll.return_value = response is not None
                if isinstance(response, Exception):
                    pipe.recv_bytes.side_effect = response
                else:
                    pipe.recv_bytes.return_value = response
                link = Link(Mock(), {}, Mock())
                proc = Mock()
                proc.stdout.readline.return_value = _READY
                with patch.object(runtime, "connect", return_value=runtime.Channel(pipe, 1)), \
                        patch.object(link, "_dedicated", return_value=proc) as fallback, \
                        patch.object(link, "_attach") as attach:
                    link.start()
                    pipe.poll.assert_called_once_with(5)
                    pipe.close.assert_called_once()
                    pipe.send_bytes.assert_not_called()
                    fallback.assert_called_once()
                    attach.assert_called_once_with(proc)

    def test_uncertain_write_never_falls_back(self):
        from unittest.mock import Mock
        from handoff_ledger_mcp.idle import Link, _READY, _encode

        pipe = Mock()
        pipe.recv_bytes.return_value = _READY
        pipe.send_bytes.side_effect = BrokenPipeError()
        link = Link(Mock(), {}, Mock())
        request = _encode(dict(jsonrpc="2.0", id=1, method="tools/call",
                               params={"name": "task_handoff", "arguments": {}}))
        with patch.object(runtime, "connect", return_value=runtime.Channel(pipe, 1)) as connect, \
                patch.object(link, "_dedicated") as fallback, patch.object(link, "_attach"):
            with self.assertRaises(BrokenPipeError):
                link.forward(request)
            pipe.send_bytes.assert_called_once_with(request)
            connect.assert_called_once()
            fallback.assert_not_called()
