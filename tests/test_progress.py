"""Regression tests for cross-agent handoff, bounded context and evidence."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from handoff_ledger_mcp.context_budget import memory_budget
from handoff_ledger_mcp.context_routes import ContextRouteError
from handoff_ledger_mcp.doctor import diagnose
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.memory_import import pinned_context
from handoff_ledger_mcp.resume import resume
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.task_evidence import window


class ProgressTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.brief = self.root / "PROJECT_CONTEXT.md"
        self.brief.write_text("### match: login\n- policy.md\n", encoding="utf-8")
        self.doc = self.root / "policy.md"
        self.doc.write_bytes("intro\r\nLOGIN 😃 ttl 60\r\nlogin again\r\n".encode())
        self.work = self.root / "demo.py"
        self.work.write_text("ttl = 60\n", encoding="utf-8")
        self.ex = Exchange(self.root)
        self.tid = self.ex.enqueue("login", "verify ttl", ["demo.py"], ["unit tests"])["id"]
        plan = self.ex.context_plan(self.tid)
        self.args = dict(
            task_id=self.tid,
            source="policy.md",
            source_sha256=plan["sources"][0]["sha256"],
            brief_sha256=plan["brief_sha256"],
        )

    def read(self, **options):
        return self.ex.context_read(**self.args, window_options=options, reader="writer")

    def share(self, read, finding="Check ttl", client="writer"):
        return self.ex.context_share(self.tid, read["read_id"], finding, reader=client)

    def notes(self):
        return Exchange(self.root).context_plan(self.tid)["evidence"]

    def test_windows_unicode_lines_and_cursor(self):
        first = self.read(query="login", size=7)
        self.assertEqual((first["text"], first["line"], first["last_line"]), ("\nLOGIN ", 1, 2))
        nxt = self.read(query="login", size=5, cursor=first["next_match"])
        self.assertEqual((nxt["text"], nxt["line"]), ("login", 3))
        self.assertEqual(self.read(cursor=first["next"], size=1)["bytes"], 4)
        self.assertEqual(first["source_bytes"], len(self.doc.read_bytes()))
        self.assertIn("\r\n", self.ex.context_read(**self.args)["text"])
        self.assertNotIn("text", self.ex.context_history(self.tid)["loaded"][0])
        self.assertFalse(self.read(query="absent")["found"])

    def test_bad_window_and_unplanned_inputs(self):
        for kw in (
            dict(size=0),
            dict(size=1201),
            dict(cursor=-1),
            dict(cursor=500),
            dict(query="x" * 161),
            dict(size=2, query="abc"),
        ):
            with self.assertRaises(ValueError):
                window("hello", **kw)
        with self.assertRaises(ContextRouteError):
            self.ex.context_read(**(self.args | {"source": "demo.py"}), window_options={})
        self.doc.write_text("updated", encoding="utf-8")
        with self.assertRaises(ContextRouteError):
            self.read()
        self.assertEqual(self.ex.context_history(self.tid)["loaded_total"], 0)

    def test_finding_read_ownership_and_retraction(self):
        for invalid in (
            self.read(query="absent"),
            self.ex.context_read(**self.args),
            self.ex.context_read(**self.args, window_options={}),
        ):
            with self.assertRaises(ValueError):
                self.share(invalid)
        read = self.read(query="ttl")
        with self.assertRaises(ValueError):
            self.share(read, client="another")
        self.share(read)
        self.assertEqual(self.notes()[0]["author"], "writer")
        self.assertNotIn("text", self.notes()[0])
        self.assertEqual(self.notes(), resume(self.ex, self.tid)["evidence"])
        with self.assertRaises(ValueError):
            self.share(read, "", "another")
        self.assertFalse(self.share(read, "")["shared"])
        self.assertEqual(self.notes(), [])

    def test_finding_freshness(self):
        read = self.read()
        self.share(read)
        old = self.doc.read_bytes()
        self.doc.write_text("changed", encoding="utf-8")
        self.assertEqual(self.notes(), [])
        with self.assertRaises(ValueError):
            self.share(read)
        self.doc.write_bytes(old)
        self.brief.write_text("### match: somethingelse\n- policy.md\n", encoding="utf-8")
        self.assertEqual(self.notes(), [])

    def test_findings_expire_on_requeue_and_refuse_credentials(self):
        receipt = self.read()
        claim = self.ex.claim(self.tid, "writer")["claim"]
        for value in [claim, "x" * 241, "password=" + "fictional"]:
            with self.assertRaises(ValueError):
                self.share(receipt, value)
        self.share(receipt)
        self.ex.recover(self.tid, "interrupted")
        self.assertEqual(self.notes(), [])
        with self.assertRaises(ValueError):
            self.share(receipt)
        self.assertEqual(resume(self.ex, self.tid)["recoveries"], 1)

    def test_latest_three_and_bounded_window_storage(self):
        old = self.read()
        for i in range(33):
            self.share(self.read(), str(i))
        self.assertEqual([x["finding"] for x in self.notes()], ["32", "31", "30"])
        with self.assertRaises(ValueError):
            self.share(old)

    def test_resume_quick_topic(self):
        with self.assertRaises(ValueError):
            resume(self.ex, "missing")
        self.ex.task_handoff("quick", "check ttl", files=["demo.py"])
        first = resume(self.ex, "quick")
        self.assertEqual(first["mode"], "ad-hoc")
        self.assertEqual(first["warnings"], [])
        self.work.write_text("changed", encoding="utf-8")
        self.assertIn("handoff_files_changed", resume(self.ex, "quick")["warnings"])
        self.work.unlink()
        self.assertEqual(resume(self.ex, "quick")["receipt"]["missing"], ["demo.py"])

    def test_resume_review_is_distinct_from_approval(self):
        claim = self.ex.claim(self.tid, "writer")["claim"]
        progress = resume(self.ex, self.tid)
        self.assertNotIn(claim, json.dumps(progress))
        self.assertIn("before retrying", progress["next_action"])
        self.ex.submit(self.tid, claim, "x" * 700)
        progress = resume(self.ex, self.tid)
        self.assertEqual(progress["state"], "review")
        self.assertTrue(progress["submission_truncated"])
        self.assertNotIn("independent_evidence", progress)
        self.ex.review(self.tid, "accepted", "verified")
        self.work.write_text("updated", encoding="utf-8")
        progress = resume(self.ex, self.tid)
        self.assertEqual(progress["state"], "accepted")
        self.assertEqual(progress["independent_evidence"], "verified")
        self.assertIn("submission_changed", progress["warnings"])
        self.assertNotIn("evidence", progress)
        with self.assertRaises(ValueError):
            self.read()

    def test_tools_bound_and_unbound(self):
        def names(client):
            server = build_server(self.ex, client=client, home=self.home / "home")
            return {t.name for t in asyncio.run(server.list_tools())}

        self.assertNotIn("context_share", names(None))
        self.assertTrue({"context_window", "context_share", "task_resume"} <= names("writer"))

    def test_memory_dedup_before_clip(self):
        memory = Mock()
        memory.events_dir.glob.return_value = [True]
        rows = [dict(id=str(i), title="same", body="x" * 500 + str(i)) for i in range(4)]
        memory.indexed_entries.return_value = ({}, rows + [dict(rows[1], id="dup")])
        result = pinned_context(memory)
        self.assertEqual(len(result), 4)
        self.assertEqual(result[1]["also_ids"], ["dup"])
        self.assertTrue(all(item["truncated"] for item in result))
        self.assertEqual(sum(len(item["body"]) for item in result), 1200)
        self.assertEqual(pinned_context(memory, 0), [])
        self.assertEqual(memory_budget({}), 240)
        self.assertEqual(memory_budget({"goal": "x" * 150}), 600)
        self.assertEqual(memory_budget({"files": ["x"] * 6}), 1200)
        self.assertEqual(memory_budget({}, remaining_chars=120), 30)
        with self.assertRaises(ValueError):
            pinned_context(memory, 1201)

    def test_real_pinned_entries_and_budget(self):
        from handoff_ledger_mcp.memory_flow import MemoryFlow

        memory = MemoryFlow(self.root)
        for n in [0, 1, 1, 2]:
            memory.append_event(
                "writer", "propose", "fact", {"title": "ttl", "body": "x" * 450 + str(n)}
            )
            entry = memory.query(stage="candidate")["entries"][0]
            for op in ("confirm", "pin"):
                memory.append_event("maintainer", op, "fact", {}, entry_id=entry["id"])
        values = pinned_context(memory, 240)
        self.assertEqual(len(values), 3)
        self.assertEqual(sum(len(e["body"]) for e in values), 240)
        self.assertEqual(sum(len(e.get("also_ids", [])) for e in values), 1)

    def test_resume_draft_blocked_cancelled_and_partial(self):
        draft = self.ex.propose_task("draft", "login", ["demo.py"], ["Check"])
        self.assertEqual(resume(self.ex, draft["id"])["state"], "draft")
        self.ex.reject_draft(draft["id"], "out of scope")
        self.assertEqual(resume(self.ex, draft["id"])["state"], "cancelled")
        claim = self.ex.claim(self.tid, "writer")["claim"]
        self.ex.submit(self.tid, claim, "done")
        self.ex.review(self.tid, "blocked", "test failed")
        result = resume(self.ex, self.tid)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["independent_evidence"], "test failed")
        self.ex.task_handoff("topic", "x" * 700, files=["demo.py", "absent.py"])
        partial = resume(self.ex, "topic")
        self.assertEqual(partial["summary_tool"], "task_handoff")
        self.assertIn("handoff_coverage_unverified", partial["warnings"])

    def test_doctor_failure_does_not_create_project_storage(self):
        target = self.home / "clean"
        target.mkdir()
        with patch("handoff_ledger_mcp.doctor.subprocess.run", side_effect=FileNotFoundError):
            self.assertFalse(diagnose(target)["ok"])
        self.assertEqual(list(target.iterdir()), [])
