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

    def test_no_idle_while_busy(self):
        self.start()
        self.link.inflight.add(77)
        self.assertFalse(self.link.idle(0))
        self.assertIsNotNone(self.link.process)
