"""Exercise real worker teardown without sleeping for the production grace period."""
import json
from pathlib import Path
from queue import Queue
import tempfile
import unittest

from handoff_ledger_mcp import Exchange
from handoff_ledger_mcp.idle import Link


class Sink:
    def __init__(self):
        self.frames = Queue()

    def write(self, frame):
        self.frames.put(json.loads(frame))

    def flush(self):
        pass


class Dormant(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "hello.py").write_text("a")
        self.ex = Exchange(self.root)
        self.sink = Sink()
        self.link = Link(self.ex, dict(client="codex", instance="active", private_home=str(self.root / "scratch")), self.sink)
        self.addCleanup(self.link.close)
        self.seq = 0

    def send(self, method, params, notify=False):
        obj = dict(jsonrpc="2.0", method=method, params=params)
        if not notify:
            self.seq += 1
            obj["id"] = self.seq
        self.link.forward(json.dumps(obj).encode()+b"\n")
        if not notify:
            while True:
                r = self.sink.frames.get(timeout=45)
                if "method" not in r:
                    self.assertEqual(r["id"], self.seq)
                    self.assertNotIn("error", r)
                    return r["result"]

    def call(self, name, **arguments):
        r = self.send("tools/call", dict(name=name, arguments=arguments))
        self.assertFalse(r.get("isError"))
        return r["structuredContent"]

    def start(self):
        self.send("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                                     clientInfo=dict(name="fixture", version="1")))
        self.send("notifications/initialized", {}, True)
        self.assertEqual(len(self.send("tools/list", {})["tools"]), 4)

    def test_idle_preserves_identity_and_does_not_replay(self):
        self.start()
        self.call("task_handoff", task_id="one", summary="fixture text", files=["hello.py"], revision=0)
        self.call("task_resume", intent="private notes")
        names = [t["name"] for t in self.send("tools/list", {})["tools"]]
        self.assertIn("private_recall", names)
        self.assertTrue(self.link.idle(0))
        self.link.snapshot.pop("anchor")  # older state lacks the optional anchor
        self.assertIsNone(self.link.process)
        self.assertNotIn("fixture text", json.dumps(self.link.snapshot))
        self.assertEqual({t["name"] for t in self.send("tools/list", {})["tools"]}, set(names))
        self.assertEqual(self.send("ping", {}), {})
        self.assertIsNone(self.link.process)
        self.assertEqual(self.call("task_resume")["sync"], "unchanged")
        self.assertEqual(self.ex.task_handoff("one")["revision"], 1)
        self.assertTrue(self.link.idle(0))
        (self.root / "hello.py").write_text("b")
        self.link.observe()
        self.assertIn("handoff_files_changed", self.call("task_resume")["warnings"])

    def test_shared_process_independent_connections(self):
        from concurrent.futures import ThreadPoolExecutor
        from handoff_ledger_mcp.runtime import Channel

        other = Dormant()
        other.setUp()
        self.addCleanup(other.doCleanups)
        other.link.exchange = self.ex
        other.link.options.update(instance="second", private_home=str(self.root / "scratch"))
        # Equal JSON-RPC ids on concurrent connections must not cross streams.
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda session: session.start(), [self, other]))
            for link in self.link, other.link:
                self.assertIsInstance(link.process, Channel)
            pid = self.link.process.pid
            self.assertEqual(pid, other.link.process.pid)
            self.call("task_resume", intent="private notes")
            self.assertIn("private_note", {t["name"] for t in self.send("tools/list", {})["tools"]})
            self.assertEqual(len(other.send("tools/list", {})["tools"]), 4)
            other.call("task_resume", intent="private notes")
            other.send("tools/list", {})
            self.call("private_note", title="alpha", body="only-in-first")
            other.call("private_note", title="beta", body="only-in-second")
            left, right = list(pool.map(lambda s: str(s.call("private_recall")), [self, other]))
            self.assertIn("only-in-first", left)
            self.assertNotIn("only-in-first", right)
            self.assertNotIn("only-in-second", left)
            self.assertIn("only-in-second", right)
            self.assertTrue(self.link.idle(0))
            self.assertIn("only-in-first", str(self.call("private_recall")))
            self.assertEqual(self.link.process.pid, pid)
            self.link.close()
            self.assertIn("only-in-second", str(other.call("private_recall")))
            self.assertEqual(other.link.process.pid, pid)

    def test_fallback_if_no_private_runtime(self):
        from unittest.mock import patch
        from handoff_ledger_mcp.runtime import Channel
        with patch("handoff_ledger_mcp.runtime._directory", side_effect=PermissionError):
            self.start()
            self.assertNotIsInstance(self.link.process, Channel)
            self.call("task_resume")

    def test_scope_separates_projects_and_settings(self):
        import os
        from unittest.mock import patch
        from handoff_ledger_mcp.runtime import _scope, _environment
        first = _scope({"project": "a"})
        self.assertNotEqual(first, _scope({"project": "b"}))
        with patch.dict(os.environ, CODEX_THREAD_ID="other", CODEX_SESSION_ID="chat"):
            self.assertEqual(first, _scope({"project": "a"}))
            self.assertNotIn("CODEX_THREAD_ID", _environment())
        with patch.dict(os.environ, HANDOFF_LEDGER_HOME=str(self.root)):
            self.assertNotEqual(first, _scope({"project": "a"}))

    def test_no_idle_while_busy(self):
        self.start()
        self.link.inflight.add(77)
        self.assertFalse(self.link.idle(0))
        self.assertIsNotNone(self.link.process)

    def test_cancelled_call_only_settles_on_its_own_connection(self):
        import time
        from mcp.shared.message import ServerMessageMetadata
        from handoff_ledger_mcp.idle import _encode

        if not hasattr(ServerMessageMetadata, "on_request_unanswered"):
            self.skipTest("SDK does not support silent settlement")
        other = Dormant()
        other.setUp()
        self.addCleanup(other.doCleanups)
        other.link.exchange = self.ex
        other.link.options.update(instance="second")
        self.start()
        other.start()
        self.assertEqual(self.link.process.pid, other.link.process.pid)
        with self.ex.connect() as db:
            db.execute("BEGIN EXCLUSIVE")
            for session in (self, other):
                session.seq += 1
                session.link.forward(_encode(dict(jsonrpc="2.0", id=session.seq, method="tools/call",
                    params={"name": "handoff_status", "arguments": {}})))
            # A ping cannot use the controller cache while a call is in flight.
            # Wait for both SDK streams to consume the preceding request.
            key = self.seq
            self.assertEqual(key, other.seq)
            for session in (self, other):
                self.assertEqual(session.send("ping", {}), {})
                self.assertIn(key, session.link.inflight)
            self.send("notifications/cancelled", {"requestId": key}, notify=True)
            self.assertEqual(self.send("ping", {}), {})
            self.assertIn(key, other.link.inflight)
            self.assertFalse(other.link.idle(0))
        result = other.sink.frames.get(timeout=10)
        self.assertEqual(result["id"], key)
        self.assertEqual(result["result"]["structuredContent"]["identity"], "codex:second")
        deadline = time.monotonic() + 5
        while self.link.inflight and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertFalse(self.link.inflight)
        self.assertTrue(self.sink.frames.empty())
        self.assertTrue(self.link.idle(0))
        self.assertEqual(self.call("handoff_status")["identity"], "codex:active")

    def test_cancelled_dedicated_worker_can_sleep_and_wake(self):
        import time
        from unittest.mock import patch
        from mcp.shared.message import ServerMessageMetadata
        from handoff_ledger_mcp.idle import _encode

        if not hasattr(ServerMessageMetadata, "on_request_unanswered"):
            self.skipTest("SDK does not support silent settlement")
        with patch("handoff_ledger_mcp.runtime.connect", return_value=None):
            self.start()
            with self.ex.connect() as db:
                db.execute("BEGIN EXCLUSIVE")
                self.seq += 1
                key = self.seq
                self.link.forward(_encode(dict(jsonrpc="2.0", id=key, method="tools/call",
                    params={"name": "handoff_status", "arguments": {}})))
                self.assertEqual(self.send("ping", {}), {})
                self.assertIn(key, self.link.inflight)
                self.assertFalse(self.link.idle(0))
                self.send("notifications/cancelled", {"requestId": key}, notify=True)
                self.assertEqual(self.send("ping", {}), {})
            deadline = time.monotonic() + 8
            while self.link.inflight and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertFalse(self.link.inflight)
            self.assertTrue(self.sink.frames.empty())
            self.assertTrue(self.link.idle(0))
            self.assertEqual(self.call("handoff_status")["identity"], "codex:active")
