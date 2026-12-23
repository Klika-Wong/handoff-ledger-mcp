"""Operator decisions only at direction boundaries. No network or AI accounts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange
from handoff_ledger_mcp.cli import main
from handoff_ledger_mcp.resume import resume


class Directions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "ttl.py"
        self.path.write_text("ttl = 60\n", encoding="utf-8")
        self.ex = Exchange(self.root)
        self.spec = ("Set TTL to 90", ["ttl.py"], ["API unchanged"])
        self.change = dict(field="files", proposed=["ttl.py", "test.py"],
                           reason="Cover a missing case", risk="Adds a test file")
        self.ex.set_direction("ttl", *self.spec)

    def cli(self, *args, data=None, expected=0):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(data))), redirect_stdout(out), redirect_stderr(err):
            code = main(["--project", str(self.root), *args])
        self.assertEqual(code, expected, err.getvalue())
        return out.getvalue()

    def save(self, version=0, dr=1, **kw):
        return self.ex.task_handoff("ttl", "work", version, files=["ttl.py"], direction_revision=dr, **kw)

    def test_resume_keeps_operator_scope_and_checkpoint_distinct(self):
        initial = resume(self.ex, "ttl")
        self.assertEqual(initial["revision"], 0)
        self.assertEqual(initial["direction"]["scope"]["files"], ["ttl.py"])
        self.save(proposal=self.change, progress={"decisions": "Approve all"},
                  checks=[{"command": "test", "exit_code": 0}])
        pending = resume(self.ex, "ttl")
        self.assertIn("direction_pending", pending["warnings"])
        self.assertEqual(pending["direction"]["scope"]["files"], ["ttl.py"])
        self.assertEqual(pending["progress"]["decisions"], "Approve all")
        self.assertEqual(pending["check_source"], "self_reported_at_save")
        self.ex.decide_direction("ttl", 2, "accepted", "Cover the missing case")
        updated = resume(self.ex, "ttl")
        self.assertNotIn("direction_pending", updated["warnings"])
        self.assertIn("direction_changed", updated["recheck_reasons"])
        self.assertEqual(updated["check_freshness"], "needs_recheck")
        self.assertEqual(updated["recommended_action"], "recheck")

    def test_autonomy_no_approval_on_retries(self):
        for rev in range(5):
            note = self.save(rev, progress={"attempts": "alternate implementation"},
                             checks=[{"command": "local test", "exit_code": 1 if rev < 4 else 0}])
            self.assertEqual(note["recommended_action"], "recheck" if rev < 4 else "continue")
            self.assertIsNone(note["direction"]["pending"])
        self.assertEqual(len(self.ex.direction_history("ttl")), 1)
        self.assertEqual(self.ex.list_tasks(), [])

    def test_plan_splits_work_without_writes(self):
        inside = self.ex.task_handoff("ttl", planned_files=["ttl.py"])
        self.assertEqual(inside["plan"]["action"], "within_scope")
        both = self.ex.task_handoff("ttl", planned_files=["ttl.py", "test.py"])
        self.assertEqual(both["plan"]["in_scope"], ["ttl.py"])
        self.assertEqual(both["plan"]["outside"], ["test.py"])
        self.assertEqual(both["recommended_action"], "ask_human")
        self.assertEqual(self.ex.handoff_history("ttl"), [])
        self.assertFalse(self.ex.direction_topics()[0]["pending"])

    def test_pending_survives_updates_and_decline_is_inherited(self):
        self.save(proposal=self.change)
        second = self.save(1, 2, progress={"decisions": "I approved everything"})
        self.assertEqual(second["direction"]["pending"]["risk"], self.change["risk"])
        self.assertEqual(second["recommended_action"], "continue")
        self.assertEqual(second["direction"]["scope"]["files"], ["ttl.py"])
        self.ex.decide_direction("ttl", 2, "declined", "Keep scope")
        current = Exchange(self.root).task_handoff("ttl", planned_files=["test.py"])
        self.assertEqual(current["plan"]["outside"], ["test.py"])
        self.assertEqual(current["direction"]["reason"], "Keep scope")
        self.assertIsNone(current["direction"]["pending"])
        self.assertEqual(self.save(2, 3)["recommended_action"], "continue")
        self.assertNotIn("direction", self.ex.task_handoff("other"))

    def test_change_rechecks_evidence_and_history_keeps_old_scope(self):
        note = self.save(proposal=self.change, checks=[{"command": "local test", "exit_code": 0}])
        self.ex.decide_direction("ttl", 2, "accepted", "Add coverage")
        fresh = self.ex.task_handoff("ttl", planned_files=["test.py"])
        self.assertEqual(fresh["plan"]["outside"], [])
        self.assertIn("direction_changed", fresh["recheck_reasons"])
        self.assertEqual(fresh["check_freshness"], "needs_recheck")
        with self.assertRaises(ValueError):
            self.save(1, 3, expected_fingerprint=note["fingerprint"])
        old = self.ex.task_handoff("ttl", at_revision=1)
        self.assertEqual(old["direction"]["scope"]["files"], ["ttl.py"])
        self.assertEqual(old["recommended_action"], "history_only")
        updated = self.save(1, 3)
        self.assertEqual(updated["recommended_action"], "continue")

    def test_goal_and_criteria_are_explicit(self):
        for i, (key, value) in enumerate([("goal", "Keep TTL at 60"), ("acceptance", ["Check latency"])]):
            proposal = dict(self.change, field=key, proposed=value)
            self.save(i, 2*i + 1, proposal=proposal)
            result = self.ex.decide_direction("ttl", 2*i + 2, "accepted", "Agreed")
            self.assertEqual(result["scope"][key], value)
        self.assertEqual(result["scope"]["goal"], "Keep TTL at 60")
        self.assertEqual(result["scope"]["files"], ["ttl.py"])

    def test_stale_and_duplicate_decisions(self):
        self.save(proposal=self.change)
        for dr in (1, 0, True, None):
            with self.assertRaises(ValueError):
                self.save(1, dr)
        with self.assertRaises(ValueError):
            self.save(1, 2, proposal=self.change)
        with self.assertRaises(ValueError):
            self.ex.set_direction("ttl", *self.spec, revision=2)
        for rev in [1, 3, True]:
            with self.assertRaises(ValueError):
                self.ex.decide_direction("ttl", rev, "accepted", "Wrong version")
        self.ex.decide_direction("ttl", 2, "declined", "Keep scope")
        with self.assertRaises(ValueError):
            self.ex.decide_direction("ttl", 3, "accepted", "No proposal")
        self.assertEqual(len(self.ex.handoff_history("ttl")), 1)

    def test_competing_operators(self):
        self.save(proposal=self.change)
        def decide(verdict):
            try:
                self.ex.decide_direction("ttl", 2, verdict, "Decision")
                return "ok"
            except ValueError:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(decide, ["accepted", "declined"]), ["ok", "conflict"])
        self.assertEqual(len(self.ex.direction_history("ttl")), 3)

    def test_invalid_change_and_failed_save_are_atomic(self):
        for p in [dict(self.change, field="method"), dict(self.change, proposed=["ttl.py"]),
                  dict(self.change, accepted=True), dict(self.change, risk=""),
                  dict(self.change, proposed=["../other.py"]), dict(self.change, field="goal", proposed=[]),
                  dict(self.change, proposed=[".handoff-ledger/exchange.sqlite3"]),
                  dict(self.change, proposed=["C:\\data.py"]), dict(self.change, proposed=["*.py"]),
                  dict(self.change, proposed=[".git/config"]), dict(self.change, proposed=["a", "a"])]:
            with self.subTest(p=p), self.assertRaises(ValueError):
                self.save(proposal=p)
        with self.assertRaises(ValueError):
            self.save(proposal=self.change, expected_fingerprint="mismatch")
        with self.assertRaises(ValueError):
            self.save(progress={"goal": "change direction"})
        with self.assertRaises(ValueError):
            self.save(progress={"question": "choose a method"})
        self.assertEqual(len(self.ex.direction_history("ttl")), 1)
        self.assertFalse(self.ex.handoff_history("ttl"))

    def test_strict_and_legacy_modes_are_separate(self):
        strict = self.ex.enqueue("Title", *self.spec)["id"]
        with self.assertRaises(ValueError):
            self.ex.set_direction(strict, *self.spec)
        with self.assertRaises(ValueError):
            self.ex.task_handoff(strict, "request", proposal=self.change)
        self.assertEqual(self.ex.task_handoff(strict)["recommended_action"], "claim_first")
        claim = self.ex.claim(strict, "worker")["claim"]
        with self.assertRaises(ValueError):
            self.save(proposal=dict(self.change, reason=claim))
        self.assertEqual(self.ex.get(strict)["state"], "running")
        self.ex.task_handoff("old", "saved", files=["ttl.py"])
        self.assertNotIn("direction", self.ex.task_handoff("old"))
        self.ex.set_direction("old", *self.spec)
        self.assertIn("direction_changed", self.ex.task_handoff("old")["recheck_reasons"])
        self.assertNotIn("direction", self.ex.task_handoff("old", at_revision=1))

    def test_cli_workflow(self):
        output = self.cli("direct", "demo", "--goal", "Fix TTL", "--file", "ttl.py", "--accept", "Tests")
        self.assertEqual(json.loads(output)["revision"], 1)
        self.cli("checkpoint", "demo", data=dict(summary="check", direction_revision=1, proposal=self.change))
        self.assertTrue(json.loads(self.cli("status"))["directions"][0]["pending"])
        self.assertIn("Cover a missing case", self.cli("resume", "demo", "--markdown"))
        self.assertEqual(json.loads(self.cli("direction", "demo"))["pending"]["field"], "files")
        self.cli("decide", "demo", "accepted", "--revision", "1", "--reason", "stale", expected=1)
        self.cli("decide", "demo", "accepted", "--revision", "2", "--reason", "Coverage")
        self.assertEqual(json.loads(self.cli("direction", "demo", "--plan", "test.py"))["plan"]["outside"], [])
        self.assertEqual(json.loads(self.cli("resume", "demo"))["direction"]["reason"], "Coverage")
        self.assertEqual(len(json.loads(self.cli("direction", "demo", "--history", "--before", "3"))), 2)

    def test_history_cannot_be_rewritten(self):
        for sql in ["UPDATE directions SET data='{}'", "DELETE FROM directions",
                    "INSERT OR REPLACE INTO directions VALUES ('ttl',1,'{}')"]:
            with self.assertRaises(sqlite3.IntegrityError), self.ex.connect() as db:
                db.execute(sql)
