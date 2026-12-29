import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp import ledger_context_v1 as core
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.cli import _config_snippet
from test_light_mcp import call


class AutoSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.x = Exchange(tmp.name)
        self.s = self.new()
        self.file = self.root / "example.py"
        self.file.write_text("before")

    def new(self):
        return build_server(self.x, profile="auto", client="codex", home=self.root)

    def add(self, topic="one"):
        return call(self.s, "task_handoff", task_id=topic, revision=0,
                    summary="Keep the public API", files=["example.py"])

    def test_auto_selection(self):
        self.assertEqual(call(self.s, "task_resume")["selection"], "empty")
        self.add()
        self.assertEqual(call(self.s, "task_resume")["task_id"], "one")
        self.add("two")
        choose = call(self.s, "task_resume")
        self.assertEqual(choose["selection"], "choose")
        self.assertNotIn("summary", choose)
        self.assertEqual(call(self.s, "task_resume", task_id="two")["task_id"], "two")

    def test_connection_and_live_evidence(self):
        self.add()
        first = call(self.s, "task_resume")
        self.assertTrue(first["receipt"]["verified"])
        repeat = call(self.s, "task_resume")
        self.assertEqual(repeat["sync"], "unchanged")
        self.assertNotIn("sync_receipt", repeat)
        self.assertIn("summary", call(self.s, "task_resume", fresh=True))
        self.assertIn("summary", call(self.new(), "task_resume"))
        self.file.write_text("after")
        for _ in range(2):
            warning = call(self.s, "task_resume")
            self.assertIn("handoff_files_changed", warning["warnings"])
            self.assertIn("summary", warning)

    def test_brief(self):
        self.assertIn("available", call(self.s, "project_brief"))
        self.assertEqual(call(self.s, "project_brief")["sync"], "unchanged")
        self.assertIn("available", call(self.s, "project_brief", question="other"))
        (self.root / "PROJECT_CONTEXT.md").write_text("updated", encoding="utf8")
        self.assertIn("updated", call(self.s, "project_brief", question="other")["summary"])

    def test_write_guards(self):
        self.add()
        for kwargs in ({}, {"revision":0}, {"revision":1,"expected_fingerprint":"bad"}):
            with self.assertRaises(Exception):
                call(self.s,"task_handoff",task_id="one",summary="stale",**kwargs)
        self.assertEqual(self.x.task_handoff("one")["revision"],1)
        with self.assertRaises(Exception):
            call(self.s,"task_claim",task_id="one")

    def test_catalog(self):
        def catalog(profile):
            tools = asyncio.run(build_server(self.x,profile=profile,client="codex").list_tools())
            data = [t.model_dump(mode="json",exclude_none=True,by_alias=True) for t in tools]
            self.assertTrue(all(t["outputSchema"]["type"] == "object" for t in data))
            return {t["name"]:t["annotations"] for t in data},len(json.dumps(data))
        auto,size = catalog("auto")
        original,base = catalog("handoff")
        self.assertEqual(auto,original)
        self.assertLess(size,base//2)
        for fmt in ("generic","codex","opencode"):
            self.assertIn("--profile",str(_config_snippet(None,"codex",fmt,profile="auto")))

    def test_core_contract(self):
        self.assertEqual(core.VERSION,"1.0.0")
        self.assertEqual(core.memory_budget({}, "a"*650, {"used":None,"size":100}),1200)
        self.assertEqual(core.memory_budget({}, "a"*650, {"used":80,"size":100}),240)
        self.assertEqual(core.selection([1,2]),"choose")
