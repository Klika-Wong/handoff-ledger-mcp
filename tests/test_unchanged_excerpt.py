"""Offline tests for opt-in unchanged source excerpt omission (#13)."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp.context_routes import ContextRouteError
from handoff_ledger_mcp.exchange import ConnectorError, Exchange
from handoff_ledger_mcp.server import build_server


class TestUnchangedExcerpt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "src").mkdir()
        self.line_v1 = "RATE = 0.05  # baseline\n"
        self.line_v2 = "RATE = 0.08  # baseline\n"
        self.assertEqual(len(self.line_v1), len(self.line_v2))
        self.body_tail = "\n".join(f"# line {i:03d}: synthetic body text for measurement" for i in range(1, 30))
        self.source = self.root / "src" / "calc.py"
        self.source.write_text(f"def calc():\n    {self.line_v1}\n{self.body_tail}\n", encoding="utf-8")
        self.brief = self.root / "PROJECT_CONTEXT.md"
        self.brief.write_text(
            "# Calc Project\n\nSummary.\n\n### match: calc rate\n- src/calc.py\n",
            encoding="utf-8",
        )
        self.ex = Exchange(self.root)
        self.task_id = self.ex.enqueue(
            title="Inspect calc rate",
            goal="Verify calc rate logic in src/calc.py",
            files=["src/calc.py"],
            acceptance=["Rate is checked"],
        )["id"]

    def _plan(self, task_id=None):
        tid = task_id or self.task_id
        plan = self.ex.context_plan(tid)
        return tid, plan["sources"][0], plan["brief_sha256"]

    def test_repeat_window_omits_body_then_same_length_edit_surfaces_change(self):
        tid, src, brief_sha = self._plan()
        first = self.ex.context_read(
            tid,
            src["path"],
            src["sha256"],
            brief_sha,
            window_options=dict(cursor=0, size=900),
            reader="codex",
        )
        self.assertFalse(first["unchanged"])
        self.assertTrue(first["full_excerpt_delivered"])
        self.assertIn("RATE = 0.05", first["text"])
        self.assertGreater(first["bytes"], 500)
        self.assertEqual(
            first["returned_bytes"],
            len(json.dumps(first, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")),
        )

        # Second identical request with held digest skips body and slashes returned bytes.
        second = self.ex.context_read(
            tid,
            src["path"],
            src["sha256"],
            brief_sha,
            window_options=dict(cursor=0, size=900),
            reader="codex",
            held_excerpt_sha256=first["excerpt_sha256"],
        )
        self.assertTrue(second["unchanged"])
        self.assertFalse(second["full_excerpt_delivered"])
        self.assertNotIn("text", second)
        self.assertEqual(second["bytes"], 0)
        self.assertEqual(second["excerpt_bytes"], first["excerpt_bytes"])
        self.assertEqual(second["excerpt_sha256"], first["excerpt_sha256"])
        self.assertLess(second["returned_bytes"], first["returned_bytes"])
        self.assertEqual(
            second["returned_bytes"],
            len(json.dumps(second, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")),
        )

        # Edit one line without changing file length.
        self.source.write_text(f"def calc():\n    {self.line_v2}\n{self.body_tail}\n", encoding="utf-8")

        # Stale source_sha256 must fail closed even when held_excerpt_sha256 is supplied.
        with self.assertRaises(ContextRouteError):
            self.ex.context_read(
                tid,
                src["path"],
                src["sha256"],
                brief_sha,
                window_options=dict(cursor=0, size=900),
                reader="codex",
                held_excerpt_sha256=first["excerpt_sha256"],
            )

        # After refreshing the plan, supplying the old held digest surfaces the new body.
        _, src2, brief_sha2 = self._plan()
        self.assertEqual(src2["bytes"], src["bytes"])
        self.assertNotEqual(src2["sha256"], src["sha256"])
        third = self.ex.context_read(
            tid,
            src2["path"],
            src2["sha256"],
            brief_sha2,
            window_options=dict(cursor=0, size=900),
            reader="codex",
            held_excerpt_sha256=first["excerpt_sha256"],
        )
        self.assertFalse(third["unchanged"])
        self.assertTrue(third["full_excerpt_delivered"])
        self.assertIn("RATE = 0.08", third["text"])
        self.assertNotEqual(third["excerpt_sha256"], first["excerpt_sha256"])

    def test_different_range_and_no_retained_text_and_mode_separation(self):
        tid, src, brief_sha = self._plan()
        win = self.ex.context_read(
            tid,
            src["path"],
            src["sha256"],
            brief_sha,
            window_options=dict(cursor=0, size=400),
            reader="codex",
        )

        # Different range with prior digest returns full excerpt for the new range.
        shifted = self.ex.context_read(
            tid,
            src["path"],
            src["sha256"],
            brief_sha,
            window_options=dict(cursor=100, size=400),
            reader="codex",
            held_excerpt_sha256=win["excerpt_sha256"],
        )
        self.assertFalse(shifted["unchanged"])
        self.assertTrue(shifted["full_excerpt_delivered"])
        self.assertEqual(shifted["start"], 100)
        self.assertIn("text", shifted)

        # Client with no retained text omits held_excerpt_sha256 and always gets full body.
        fresh = self.ex.context_read(
            tid,
            src["path"],
            src["sha256"],
            brief_sha,
            window_options=dict(cursor=0, size=400),
            reader="codex",
        )
        self.assertFalse(fresh["unchanged"])
        self.assertTrue(fresh["full_excerpt_delivered"])
        self.assertEqual(fresh["text"], win["text"])

        # Window digest cannot suppress a full context_read, and full digest works for full context_read.
        full_mismatch = self.ex.context_read(
            tid,
            src["path"],
            src["sha256"],
            brief_sha,
            held_excerpt_sha256=win["excerpt_sha256"],
        )
        self.assertFalse(full_mismatch["unchanged"])
        self.assertTrue(full_mismatch["full_excerpt_delivered"])
        self.assertIn("text", full_mismatch)

        full_hit = self.ex.context_read(
            tid,
            src["path"],
            src["sha256"],
            brief_sha,
            held_excerpt_sha256=full_mismatch["excerpt_sha256"],
        )
        self.assertTrue(full_hit["unchanged"])
        self.assertFalse(full_hit["full_excerpt_delivered"])
        self.assertNotIn("text", full_hit)
        self.assertEqual(full_hit["bytes"], 0)

    def test_second_task_cannot_reuse_first_tasks_excerpt_digest(self):
        tid1, src1, brief1 = self._plan()
        read1 = self.ex.context_read(
            tid1,
            src1["path"],
            src1["sha256"],
            brief1,
            window_options=dict(cursor=0, size=500),
            reader="codex",
        )
        task2_id = self.ex.enqueue(
            title="Second task calc rate",
            goal="Independently inspect calc rate in src/calc.py",
            files=["src/calc.py"],
            acceptance=["Independent check"],
        )["id"]
        tid2, src2, brief2 = self._plan(task2_id)
        read2 = self.ex.context_read(
            tid2,
            src2["path"],
            src2["sha256"],
            brief2,
            window_options=dict(cursor=0, size=500),
            reader="codex",
            held_excerpt_sha256=read1["excerpt_sha256"],
        )
        self.assertFalse(read2["unchanged"])
        self.assertTrue(read2["full_excerpt_delivered"])
        self.assertIn("RATE = 0.05", read2["text"])
        self.assertNotEqual(read2["excerpt_sha256"], read1["excerpt_sha256"])

    def test_unchanged_window_receipt_supports_findings_with_ownership_and_freshness(self):
        tid, src, brief_sha = self._plan()
        args = dict(
            task_id=tid,
            source=src["path"],
            source_sha256=src["sha256"],
            brief_sha256=brief_sha,
            window_options=dict(cursor=0, size=500),
            reader="codex",
        )
        first = self.ex.context_read(**args)
        # A fresh connection can validate held text without resending it.
        reopened = Exchange(self.root)
        repeat = reopened.context_read(**args, held_excerpt_sha256=first["excerpt_sha256"])
        self.assertTrue(repeat["unchanged"])
        self.assertNotIn("text", repeat)
        self.assertNotEqual(repeat["read_id"], first["read_id"])
        self.assertEqual(reopened.context_history(tid)["loaded"][0]["bytes"], 0)

        with self.assertRaises(ValueError):
            reopened.context_share(tid, repeat["read_id"], "Rate checked", reader="other")
        shared = reopened.context_share(tid, repeat["read_id"], "Rate checked", reader="codex")
        self.assertTrue(shared["shared"])
        finding = reopened.context_plan(tid)["evidence"][0]
        self.assertEqual(finding["read_id"], repeat["read_id"])
        self.assertEqual((finding["start"], finding["end"]), (first["start"], first["end"]))
        self.assertEqual(finding["author"], "codex")
        self.assertNotIn("text", finding)

        self.source.write_text(f"def calc():\n    {self.line_v2}\n{self.body_tail}\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            reopened.context_share(tid, repeat["read_id"], "Still checked", reader="codex")
        self.assertEqual(reopened.context_plan(tid)["evidence"], [])

    def test_revoked_access_and_ended_task_fail_closed_with_held_digest(self):
        tid, src, brief_sha = self._plan()
        read1 = self.ex.context_read(
            tid,
            src["path"],
            src["sha256"],
            brief_sha,
            window_options=dict(cursor=0, size=500),
            reader="codex",
        )
        held = read1["excerpt_sha256"]

        # Revoke route from PROJECT_CONTEXT.md.
        self.brief.write_text("# Calc Project\n\n### match: other\n- README.md\n", encoding="utf-8")
        with self.assertRaises(ContextRouteError):
            self.ex.context_read(
                tid,
                src["path"],
                src["sha256"],
                brief_sha,
                window_options=dict(cursor=0, size=500),
                reader="codex",
                held_excerpt_sha256=held,
            )

        # Restore brief, then cancel/accept task so task is no longer active.
        self.brief.write_text(
            "# Calc Project\n\nSummary.\n\n### match: calc rate\n- src/calc.py\n",
            encoding="utf-8",
        )
        claimed = self.ex.claim(tid, "codex")
        self.ex.recover(tid, "cancel task", action="cancel", expected_claim=claimed["claim"])
        with self.assertRaises(ConnectorError):
            self.ex.context_read(
                tid,
                src["path"],
                src["sha256"],
                brief_sha,
                window_options=dict(cursor=0, size=500),
                reader="codex",
                held_excerpt_sha256=held,
            )

    def test_malformed_held_digest_rejected_without_echoing_input(self):
        tid, src, brief_sha = self._plan()
        secret_like = "NOT-A-VALID-DIGEST-SECRET-VALUE"
        with self.assertRaises(ContextRouteError) as ctx:
            self.ex.context_read(
                tid,
                src["path"],
                src["sha256"],
                brief_sha,
                window_options=dict(cursor=0, size=200),
                held_excerpt_sha256=secret_like,
            )
        self.assertNotIn(secret_like, str(ctx.exception))

    def test_mcp_server_context_window_and_context_read_support_held_excerpt(self):
        tid, src, brief_sha = self._plan()
        server = build_server(self.ex, client="codex", home=self.root / "home")

        def call(tool_name, args):
            raw = asyncio.run(server.call_tool(tool_name, args))
            # Support both mcp 1.x (list of TextContent or tuple) and 2.x return shapes.
            if isinstance(raw, tuple):
                _, payload = raw
                if isinstance(payload, dict) and "result" in payload:
                    return payload["result"]
                return payload
            if hasattr(raw, "structuredContent") and raw.structuredContent is not None:
                sc = raw.structuredContent
                return sc["result"] if isinstance(sc, dict) and "result" in sc else sc
            if isinstance(raw, list) and raw:
                return json.loads(raw[0].text)
            return json.loads(raw.content[0].text)

        first = call(
            "context_window",
            dict(
                task_id=tid,
                source=src["path"],
                source_sha256=src["sha256"],
                brief_sha256=brief_sha,
                cursor=0,
                size=500,
            ),
        )
        self.assertTrue(first["full_excerpt_delivered"])
        second = call(
            "context_window",
            dict(
                task_id=tid,
                source=src["path"],
                source_sha256=src["sha256"],
                brief_sha256=brief_sha,
                cursor=0,
                size=500,
                held_excerpt_sha256=first["excerpt_sha256"],
            ),
        )
        self.assertTrue(second["unchanged"])
        self.assertFalse(second["full_excerpt_delivered"])
        self.assertNotIn("text", second)

        shared = call(
            "context_share",
            dict(task_id=tid, read_id=second["read_id"], finding="Rate checked from held text"),
        )
        self.assertTrue(shared["shared"])
        self.assertEqual(self.ex.context_plan(tid)["evidence"][0]["read_id"], second["read_id"])

        full1 = call(
            "context_read",
            dict(
                task_id=tid,
                source=src["path"],
                source_sha256=src["sha256"],
                brief_sha256=brief_sha,
            ),
        )
        full2 = call(
            "context_read",
            dict(
                task_id=tid,
                source=src["path"],
                source_sha256=src["sha256"],
                brief_sha256=brief_sha,
                held_excerpt_sha256=full1["excerpt_sha256"],
            ),
        )
        self.assertTrue(full2["unchanged"])
        self.assertNotIn("text", full2)

    def test_unchanged_excerpt_demo_runs_offline(self):
        import importlib.util

        demo_path = Path(__file__).resolve().parents[1] / "examples" / "unchanged_excerpt_demo.py"
        spec = importlib.util.spec_from_file_location("unchanged_excerpt_demo", demo_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        report = mod.run_demo()
        self.assertTrue(report["stale_hash_rejected"])
        self.assertTrue(report["revoked_route_rejected"])
        by_step = {s["step"]: s for s in report["steps"]}
        self.assertTrue(by_step["1_initial_window_read"]["full_excerpt_delivered"])
        self.assertTrue(by_step["2_repeat_same_window_with_held_digest"]["unchanged"])
        self.assertFalse(by_step["2_repeat_same_window_with_held_digest"]["full_excerpt_delivered"])
        self.assertLess(
            by_step["2_repeat_same_window_with_held_digest"]["returned_bytes"],
            by_step["1_initial_window_read"]["returned_bytes"],
        )
        self.assertTrue(by_step["6_after_same_length_edit_refreshed_plan"]["full_excerpt_delivered"])
        self.assertEqual(len(by_step), 8)
        for name in ("6_stale_source_reference_rejected", "7_revoked_route_rejected"):
            self.assertTrue(by_step[name]["rejected"])
            self.assertEqual(by_step[name]["returned_bytes"], 0)
            self.assertFalse(by_step[name]["full_excerpt_delivered"])
        self.assertEqual(
            report["total_returned_bytes"], sum(s["returned_bytes"] for s in report["steps"])
        )
        self.assertEqual(report["total_full_excerpts_delivered"], 5)


if __name__ == "__main__":
    unittest.main()
