import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from handoff_ledger_mcp.cli import main
from handoff_ledger_mcp.exchange import ConnectorError, Exchange


class TestReceiptsAndReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git("init", "-q")
        self.ex = Exchange(self.root)

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", *args],
            cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, check=True,
        ).stdout

    def write(self, name, content="value = 1\n"):
        (self.root / name).write_text(content, encoding="utf-8", newline="\n")

    def cli(self, *args, answer=""):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(answer)), redirect_stdout(out), redirect_stderr(err):
            code = main(["--project", str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def start_task(self):
        self.write("a.py")
        self.write("b.py")
        self.git("add", "a.py", "b.py")
        self.git("commit", "-qm", "base")
        task = self.ex.propose_task("Update A", "Change a", ["a.py"], ["Check value"])
        tid = task["id"]
        self.ex.approve_task(tid)
        return tid, self.ex.claim(tid, "writer")["claim"]

    def test_automatic_limit_and_explicit_overflow(self):
        paths = [f"{i:02}.py" for i in range(31)]
        for path in paths:
            self.write(path)
        first = self.ex.task_handoff("auto", "Many paths")["receipt"]
        self.assertEqual(first["detected_files"], 31)
        self.assertEqual(first["recorded_files"], 30)
        self.assertTrue(first["truncated"])
        self.assertEqual(first["skipped_reasons"], {"limit": 1})
        self.write(paths[-1], "v = 2\n")
        read = self.ex.task_handoff("auto")["receipt"]
        self.assertEqual(read, first)
        self.assertEqual(read["coverage"], "partial")
        self.assertFalse(read["verified"])
        self.assertFalse(read["ok"])
        with self.assertRaisesRegex(ValueError, "at most 30"):
            self.ex.task_handoff("auto", "Too many", 1, files=paths)
        self.assertEqual(self.ex.task_handoff("auto")["revision"], 1)

    def test_root_ignore_receipt_is_hash_only(self):
        from handoff_ledger_mcp.evidence import build_manifest, EvidenceError

        self.write(".gitignore", "example-output/\n")
        saved = self.ex.task_handoff("rules", "check ignore rules", files=[".gitignore"])
        self.assertTrue(saved["receipt"]["verified"])
        self.assertNotIn("example-output", str(saved))
        with self.assertRaises(EvidenceError):
            build_manifest(self.root, [".gitignore"])
        self.write(".gitignore", "changed/\n")
        self.assertEqual(self.ex.task_handoff("rules")["receipt"]["changed"], [".gitignore"])
        self.write(".gitignore", "\0")
        self.write(".env")
        self.write(".other")
        partial = self.ex.task_handoff("skip", "skip", files=[".gitignore", ".env", ".other"])
        self.assertEqual(partial["receipt"]["skipped_reasons"],
                         {"binary": 1, "sensitive": 1, "unsupported_type": 1})

    def test_skips_do_not_consume_slots_and_are_classified(self):
        for name in [".env", "session.py", "bad.xyz", "large.py", "binary.py", "app.vue"]:
            self.write(name)
        self.write("binary.py", "\0")
        self.write("large.py", "a" * (1048576 + 1))
        for i in range(29):
            self.write(f"z {i}.py")
        r = self.ex.task_handoff("mixed", "Changes")["receipt"]
        self.assertEqual(r["skipped_reasons"], {
            "sensitive": 2, "binary": 1, "too_large": 1, "unsupported_type": 1,
        })
        self.assertIn("app.vue", r["unchanged"])
        self.assertEqual(r["recorded_files"], 30)
        self.assertFalse(r["truncated"])
        self.assertFalse(r["verified"])
        self.assertEqual(set(r["skipped_sensitive"]), {".env", "session.py"})

    def test_empty_git_missing_and_legacy_receipts(self):
        self.assertFalse(self.ex.task_handoff()["receipt"]["verified"])
        self.assertEqual(self.git("status", "--porcelain"), b"")
        empty = self.ex.task_handoff("empty", "Nothing changed")["receipt"]
        self.assertFalse(empty["ok"])
        self.assertEqual(empty["coverage"], "empty")
        with patch("handoff_ledger_mcp.git_state.subprocess.run", side_effect=OSError):
            failed = self.ex.task_handoff("failed", "Git unavailable")["receipt"]
        self.assertEqual(failed["source"], "git_unavailable")
        self.assertFalse(failed["verified"])
        self.write("文件 name.py")
        sent = self.ex.task_handoff("topic", "File ready")["receipt"]
        self.assertTrue(sent["verified"])
        with self.ex.connect() as db:
            raw = db.execute("SELECT receipt FROM task_handoffs WHERE task_id='topic'").fetchone()[0]
            old = {"manifest": json.loads(raw)["manifest"], "skipped_sensitive": []}
            db.execute("UPDATE task_handoffs SET receipt=? WHERE task_id='topic'", (json.dumps(old),))
        legacy = self.ex.task_handoff("topic")["receipt"]
        self.assertEqual(legacy["coverage"], "unknown")
        self.assertFalse(legacy["verified"])
        (self.root / "文件 name.py").rename(self.root / "renamed.py")
        self.assertEqual(self.ex.task_handoff("topic")["receipt"]["missing"], ["文件 name.py"])

    def test_explicit_selection_non_git_and_existing_ignore(self):
        nested = self.root / "plain"
        ledger = nested / ".handoff-ledger"
        ledger.mkdir(parents=True)
        ignore = ledger / ".gitignore"
        ignore.write_text("custom", encoding="utf-8")
        ex = Exchange(nested)
        self.assertEqual(ignore.read_text(encoding="utf-8"), "custom")
        empty = ex.task_handoff("auto", "A note")["receipt"]
        self.assertEqual(empty["source"], "non_git")
        self.assertFalse(empty["ok"])
        (nested / "x.py").write_text("pass", encoding="utf-8")
        receipt = ex.task_handoff("note", "Explicit", files=["x.py"])["receipt"]
        self.assertTrue(receipt["verified"])
        self.assertEqual(receipt["source"], "explicit")
        partial = ex.task_handoff("some", "Missing", files=["x.py", "y.py"])["receipt"]
        self.assertFalse(partial["ok"])
        self.assertEqual(partial["skipped_reasons"], {"missing": 1})

    def test_git_stdin_is_detached(self):
        with patch("handoff_ledger_mcp.git_state.subprocess.run", wraps=subprocess.run) as run:
            self.ex.task_handoff("topic", "Check transport")
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_outside_change_blocks_all_review_entry_points(self):
        tid, claim = self.start_task()
        self.write("a.py", "value = 2\n")
        self.git("add", "a.py")
        self.write("b.py", "value = 3\n")
        self.ex.submit(tid, claim, "Implemented")
        code, _, screen = self.cli("review", answer="y\n\n")
        self.assertEqual(code, 0)
        for text in ("ACCEPTANCE BLOCKED", "outside allowlist", "b.py", "Git diff --stat (staged",
                     "Check value", "Changed since approval (1): a.py", "Unstaged (1)"):
            self.assertIn(text, screen)
        self.assertNotIn("[y] accept", screen)
        self.assertEqual(self.ex.get(tid)["state"], "review")
        code, out, _ = self.cli("review", "--yes")
        self.assertEqual(json.loads(out)["skipped"], [tid])
        code, _, error = self.cli("review", "--task", tid, "--verdict", "accepted", "--evidence", "Checked")
        self.assertEqual(code, 1)
        self.assertIn("outside allowlist", error)
        self.write("b.py")
        self.cli("review", answer="Y\nChecked A\n")
        accepted = self.ex.get(tid)
        self.assertEqual(accepted["state"], "accepted")
        self.assertEqual(accepted["review"]["independent_evidence"], "Checked A")

    def test_untracked_staged_and_committed_changes(self):
        tid, claim = self.start_task()
        self.ex.submit(tid, claim, "Finished")
        self.write("new file.py")
        for state in ("untracked", "staged", "committed"):
            if state == "staged":
                self.git("add", "new file.py")
            if state == "committed":
                self.git("commit", "-qm", "other work")
            checks = self.ex.review_checks(self.ex.get(tid))
            self.assertIn("new file.py", checks["scope"][state])
            with self.assertRaisesRegex(ConnectorError, "outside allowlist"):
                self.ex.review(tid, "accepted", "attempt")
        self.ex.review(tid, "blocked", "Investigate unrelated changes")

    def test_unborn_branch_and_git_failure(self):
        self.write("a.py")
        tid = self.ex.enqueue("Title", "Goal", ["a.py"], ["Verify"])["id"]
        claim = self.ex.claim(tid, "writer")["claim"]
        self.git("add", "a.py")
        self.git("commit", "-qm", "first")
        self.ex.submit(tid, claim, "First commit")
        with patch("handoff_ledger_mcp.git_state.subprocess.run", side_effect=OSError):
            with self.assertRaisesRegex(ConnectorError, "scope check unavailable"):
                self.ex.review(tid, "accepted", "Attempt")
        self.assertEqual(self.ex.review(tid, "accepted", "Checked")["state"], "accepted")

    def test_claim_only_returned_by_claim_operation(self):
        tid, claim = self.start_task()

        def check_public(*results):
            for result in results:
                payload = json.dumps(result)
                self.assertFalse(claim in payload or '"claim":' in payload, "private field exposed")

        check_public(self.ex.get(tid), self.ex.handoff_snapshot(), self.ex.list_tasks())
        check_public(json.loads(self.cli("handoff")[1]))
        with self.assertRaises(ConnectorError):
            self.ex.submit(tid, claim, "Accidental paste " + claim)
        with self.assertRaises(ConnectorError):
            self.ex.task_handoff(tid, "Accidental paste " + claim)
        with self.assertRaises(ConnectorError):
            self.ex.submit(tid, "invalid", "Wrong worker")
        check_public(self.ex.submit(tid, claim, "Done"), self.ex.handoff_snapshot())
        check_public(self.ex.review(tid, "blocked", "Needs another look"))
        check_public(self.ex.recover(tid, "retry"), self.ex.handoff_snapshot())
        new_claim = self.ex.claim(tid, "new-writer")["claim"]
        self.assertTrue(new_claim != claim)
        with self.assertRaises(ConnectorError):
            self.ex.submit(tid, claim, "Stale")
        self.ex.submit(tid, new_claim, "Checked")
        self.ex.review(tid, "accepted", "All done")
        self.assertFalse(new_claim in json.dumps(self.ex.handoff_snapshot()))
