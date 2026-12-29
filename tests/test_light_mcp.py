import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp.cli import _config_snippet
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.memory_flow import MemoryFlow
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.sync import conditional


def call(server, name, **kwargs):
    result = asyncio.run(server.call_tool(name, kwargs))
    if isinstance(result, tuple):
        return result[1]
    if hasattr(result, "structured_content"):
        return result.structured_content
    return json.loads(result[0].text)


class TestLightMCP(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.x = Exchange(self.path)
        self.file = self.path / "check.py"
        self.file.write_text("initial", encoding="utf-8")
        self.x.task_handoff("topic", "summary " * 200, 0, "writer", ["check.py"])
        self.server = build_server(self.x, client="codex", home=self.path, profile="observe")

    def test_tool_surface_and_direct_calls(self):
        names = {t.name for t in asyncio.run(self.server.list_tools())}
        self.assertEqual(names, {"handoff_status", "task_resume", "project_brief", "task_get", "memory_search"})
        status = call(self.server, "handoff_status")
        self.assertEqual(status["modes"]["profile"], "observe")
        self.assertEqual(status["private_scope"], "disabled")
        with self.assertRaisesRegex(Exception, "task_handoff"):
            call(self.server, "task_handoff", task_id="topic", summary="denied", revision=1)
        self.assertEqual(self.x.task_handoff("topic")["revision"], 1)
        writer = build_server(self.x, client="codex", profile="handoff")
        self.assertEqual({t.name for t in asyncio.run(writer.list_tools())}, names | {"task_handoff"})
        self.assertEqual(call(writer, "task_handoff", task_id="topic", summary="next", revision=1)["revision"], 2)
        with self.assertRaises(ValueError):
            build_server(self.x, profile="bad")
        with self.assertRaises(ValueError):
            build_server(self.x, client="codex", profile="observe", team_peer="worker")

    def test_config(self):
        for fmt in ("generic", "codex", "opencode"):
            self.assertIn("--profile", str(_config_snippet(None, "codex", fmt, profile="observe")))
            self.assertNotIn("--profile", str(_config_snippet(None, "codex", fmt)))
        with self.assertRaisesRegex(Exception, "codex-batch"):
            _config_snippet(None, "codex", "codex", codex_batch=True, profile="observe")

    def test_live_files_even_with_same_revision(self):
        def read(**kw):
            return call(self.server, "task_resume", task_id="topic", **kw)
        self.assertNotIn("sync", read())
        first = read(previous={})
        self.assertEqual(first["sync"], "full")
        stamp = first["sync_receipt"]
        self.assertEqual(read(previous=stamp), {"sync": "unchanged"})
        self.assertEqual(read(previous=stamp, remaining_chars=800)["sync"], "full")
        self.file.write_text("edited", encoding="utf-8")
        fresh = read(previous=stamp)
        self.assertEqual(fresh["revision"], 1)
        self.assertIn("handoff_files_changed", fresh["warnings"])
        self.assertFalse(fresh["receipt"]["verified"])

    def test_brief_delta_and_scope(self):
        initial = call(self.server, "project_brief", previous={})
        stamp = initial["sync_receipt"]
        self.assertEqual(call(self.server, "project_brief", previous=stamp), {"sync":"unchanged"})
        self.x.task_handoff("later", "new", 0, "writer")
        delta = call(self.server, "project_brief", previous=stamp)
        self.assertEqual(delta["sync"], "delta")
        self.assertEqual(delta["active_handoffs"], call(self.server, "project_brief")["active_handoffs"])
        self.assertEqual(call(self.server, "project_brief", previous=stamp, question="other")["sync"], "full")
        other = build_server(self.x, client="other", profile="observe")
        self.assertEqual(call(other, "project_brief", previous=stamp)["sync"], "full")

    def test_snapshot_and_cursors(self):
        memory = MemoryFlow(self.path)
        memory.append_event("writer", "propose", "lesson", {"body":"sample"})
        with patch.object(MemoryFlow, "indexed_entries", autospec=True,
                          side_effect=MemoryFlow.indexed_entries) as indexed:
            first = call(self.server, "task_resume", task_id="topic", after_seq=0, since_revision=0, previous={})
            self.assertEqual(indexed.call_count, 1)
        self.assertEqual(first["changes"]["next_revision"], 1)
        self.assertEqual(first["task_memory"]["items"], [])
        self.x.task_handoff("other", "summary", 0, "writer")
        second = call(self.server, "task_resume", task_id="other", after_seq=0, since_revision=0,
                      previous=first["sync_receipt"])
        self.assertEqual(second["sync"], "full")

    def test_delta_removals(self):
        first = conditional({"summary":"old","progress":{}}, {}, ["scope"])
        delta = conditional({"progress":{}}, first["sync_receipt"], ["scope"])
        self.assertIn("summary", delta["removed"])
        self.assertEqual(delta["sync"], "delta")
        self.assertEqual(conditional({}, {"scope":"bad"}, ["scope"])["sync"], "full")
