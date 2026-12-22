"""Check the public CLI, SQLite upgrade, decision boundaries and evidence lifecycle."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange
from handoff_ledger_mcp.cli import main


class Checkpoints(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "example.py"
        self.path.write_text("value = 1\n", encoding="utf-8")
        self.ex = Exchange(self.root)
        self.report = [{"command": "python -m unittest", "exit_code": 0, "result": "one test"}]

    def save(self, topic="edit", version=0, **kw):
        kw.setdefault("files", ["example.py"])
        return self.ex.task_handoff(topic, "review the change", version, **kw)

    def cli(self, *args, data=None, expected=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(data))), redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["--project", str(self.root), *args])
        self.assertEqual(code, expected, stderr.getvalue())
        return stdout.getvalue()

    def test_capture_bind_and_invalidate(self):
        snap = self.save()
        saved = self.save(version=1, expected_fingerprint=snap["fingerprint"], checks=self.report)
        self.assertEqual(saved["check_freshness"], "snapshot_matches")
        self.assertEqual(saved["checks"][0]["status"], "passed")
        self.assertEqual(saved["recommended_action"], "continue")
        self.path.write_text("value = 2\n", encoding="utf-8")
        got = Exchange(self.root).task_handoff("edit")
        self.assertEqual(got["checks"][0]["status"], "passed")  # original observation
        self.assertEqual(got["check_freshness"], "needs_recheck")
        self.assertEqual(got["recommended_action"], "recheck")
        self.assertEqual(got["git_at_save"]["state"], "non_git")
        with self.assertRaisesRegex(ValueError, "snapshot changed"):
            self.save(version=2, expected_fingerprint=saved["fingerprint"], checks=self.report)
        self.assertEqual(len(self.ex.handoff_history("edit")), 2)
        self.path.unlink()
        self.assertIn("files_missing", self.ex.task_handoff("edit")["recheck_reasons"])

    def test_git_head_drift_with_identical_content(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Local Test", "-c", "user.email=test@example.invalid",
                            "-c", "commit.gpgsign=false", *args], cwd=self.root, check=True, capture_output=True)
        git("init", "-q")
        git("add", "example.py")
        git("commit", "-qm", "initial")
        sent = self.save(checks=self.report)
        self.assertEqual(sent["git_at_save"]["state"], "commit")
        git("commit", "-qm", "head only", "--allow-empty")
        got = self.ex.task_handoff("edit")
        self.assertTrue(got["receipt"]["verified"])
        self.assertIn("head_changed", got["recheck_reasons"])
        self.assertEqual(got["check_freshness"], "needs_recheck")

    def test_incomplete_coverage_is_never_current(self):
        for files in ([], ["missing.py"], ["example.py", "missing.py"]):
            with self.subTest(files=files):
                note = self.save(str(len(files)), files=files, checks=self.report)
                self.assertFalse(note["receipt"]["verified"])
                self.assertEqual(note["check_freshness"], "needs_recheck")

    def test_no_execution_and_structured_resume(self):
        target = self.root / "unexpected"
        progress = dict(goal="小改动", done="复现", attempts="first test failed", next="retry",
                        pending="check import", decisions="keep API")
        checks = [{"command": "echo fail > unexpected", "exit_code": 1},
                  {"command": "another check", "exit_code": None}]
        payload = dict(summary="progress", files=["example.py"], progress=progress, checks=checks)
        self.cli("checkpoint", "topic", data=payload)
        report = json.loads(self.cli("resume"))
        self.assertEqual(report["progress"], progress)
        self.assertEqual([c["status"] for c in report["checks"]], ["failed", "not_run"])
        self.assertEqual(report["recommended_action"], "recheck")
        out = self.cli("resume", "topic", "--at", "1", "--markdown")
        self.assertIn("first test failed", out)
        self.assertIn("echo fail > unexpected", out)
        self.assertFalse(target.exists())
        self.cli("checkpoint", "topic", data=payload, expected=1)
        self.cli("checkpoint", "topic", "--revision", "1", data=dict(summary="updated"))
        self.assertEqual(len(json.loads(self.cli("resume", "topic", "--history"))), 2)
        self.assertEqual(json.loads(self.cli("resume", "topic", "--at", "1"))["recommended_action"],
                         "history_only")
        self.cli("resume", "topic", "--at", "5", expected=1)

    def test_operator_question_does_not_approve_or_claim(self):
        tid = self.ex.propose_task("Update", "Keep API", ["example.py"], ["Tests"])["id"]
        self.assertEqual(self.save(tid)["recommended_action"], "ask_human")
        self.assertEqual(self.ex.get(tid)["state"], "draft")
        self.ex.approve_task(tid)
        self.assertEqual(self.ex.task_handoff(tid)["recommended_action"], "claim_first")
        work = self.ex.claim(tid, "writer")
        self.assertEqual(self.ex.task_handoff(tid)["recommended_action"], "check_owner")
        with self.assertRaises(ValueError):
            self.save(tid, 1, progress={"attempts": work["claim"]})
        note = self.save(tid, 1, progress={"question": "May we change the API?"})
        self.assertEqual(note["recommended_action"], "ask_human")
        self.assertEqual(self.ex.get(tid)["state"], "running")
        self.ex.submit(tid, work["claim"], "ready")
        self.assertEqual(self.ex.task_handoff(tid)["recommended_action"], "ask_human")
        self.assertEqual(self.ex.get(tid)["state"], "review")

    def test_invalid_inputs_leave_no_history(self):
        for data in [dict(checks=[{"command": "x", "exit_code": True}]), dict(files="abc"),
                     dict(progress={"bad_field": "x"}), dict(checks=[{"command": "x"}]),
                     dict(progress={"done": "password = <REDACTED>"}),
                     dict(checks=[{"command": "x", "exit_code": 0, "result": "api_key = <REDACTED>"}]),
                     dict(at_revision=1)]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.save(**data)
        self.assertEqual(self.ex.handoff_history("edit"), [])

    def test_two_writers_one_revision(self):
        def write(_):
            try:
                self.save()
                return "saved"
            except ValueError as error:
                self.assertIn("conflict", str(error))
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(write, range(2))), ["saved", "conflict"])
        self.assertEqual(len(self.ex.handoff_history("edit")), 1)

    def test_upgrade_from_latest_only_and_append_only(self):
        legacy = self.root / "legacy"
        legacy.mkdir()
        directory = legacy / ".handoff-ledger"
        directory.mkdir()
        db = sqlite3.connect(directory / "exchange.sqlite3")
        with db:
            db.execute("CREATE TABLE task_handoffs(task_id TEXT PRIMARY KEY, revision INTEGER, "
                       "author TEXT, summary TEXT, receipt TEXT)")
            db.execute("INSERT INTO task_handoffs VALUES ('work', 7, 'old', 'saved', NULL)")
        db.close()
        ex = Exchange(legacy)
        original = ex.task_handoff("work")
        self.assertIn("legacy_snapshot", original["recheck_reasons"])
        ex.task_handoff("work", "next", 7)
        self.assertEqual([r["revision"] for r in Exchange(legacy).handoff_history("work")], [8, 7])
        self.assertEqual(ex.task_handoff("work", at_revision=7)["summary"], "saved")
        self.assertEqual(len(ex.handoff_history("work", before=8)), 1)
        for sql in ("DELETE FROM handoff_history", "UPDATE handoff_history SET summary='different'"):
            with self.assertRaises(sqlite3.IntegrityError), ex.connect() as db:
                db.execute(sql)
