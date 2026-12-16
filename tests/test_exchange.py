import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp.exchange import ConnectorError, Exchange


class TestExchange(unittest.TestCase):
    def test_full_handoff_and_sha256_review_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "service.py"
            target.write_text("VALUE = 1\n", encoding="utf-8")

            ex = Exchange(root)
            task = ex.enqueue(
                title="Update service value",
                goal="Set VALUE to 2",
                files=["service.py"],
                acceptance=["VALUE == 2"],
                request_id="req-001",
            )
            tid = task["id"]
            self.assertEqual(task["state"], "queued")

            # Idempotent enqueue with same request_id returns same task
            same = ex.enqueue(
                title="Update service value",
                goal="Set VALUE to 2",
                files=["service.py"],
                acceptance=["VALUE == 2"],
                request_id="req-001",
            )
            self.assertEqual(same["id"], tid)

            # Agent 1 claims and writes handoff revision 1
            claimed = ex.claim(tid, "claude-code")
            self.assertEqual(claimed["state"], "running")
            h1 = ex.task_handoff(tid, "Analyzed service.py; ready to edit.", revision=0, author="claude-code")
            self.assertEqual(h1["revision"], 1)

            # Stale revision update must fail (optimistic lock)
            with self.assertRaises(ConnectorError):
                ex.task_handoff(tid, "Stale write", revision=0, author="codex")

            # Agent 2 reads latest handoff and updates to revision 2
            latest = ex.task_handoff(tid)
            self.assertEqual(latest["revision"], 1)
            h2 = ex.task_handoff(tid, "Updated VALUE to 2 and verified.", revision=1, author="codex")
            self.assertEqual(h2["revision"], 2)

            # Edit file and submit
            target.write_text("VALUE = 2\n", encoding="utf-8")
            submitted = ex.submit(tid, claimed["claim"], "Updated VALUE to 2.")
            self.assertEqual(submitted["state"], "review")

            # Tampering after submission must block acceptance
            target.write_text("VALUE = 999\n", encoding="utf-8")
            with self.assertRaises(ConnectorError):
                ex.review(tid, "accepted", "Should fail because file changed")

            # Restore submitted content and accept
            target.write_text("VALUE = 2\n", encoding="utf-8")
            accepted = ex.review(tid, "accepted", "Verified VALUE == 2")
            self.assertEqual(accepted["state"], "accepted")

            snap = ex.handoff_snapshot()
            self.assertEqual(snap["counts"]["accepted"], 1)
            self.assertEqual(len(snap["sha256"]), 64)

    def test_recover_requeues_running_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("hello\n", encoding="utf-8")
            ex = Exchange(root)
            t = ex.enqueue("Task", "Goal", ["a.txt"], ["Done"])
            c = ex.claim(t["id"], "codex")
            rec = ex.recover(t["id"], "worker disconnected", action="requeue", expected_claim=c["claim"])
            self.assertEqual(rec["state"], "queued")
            self.assertEqual(len(rec["body"]["recovery_history"]), 1)

    def test_zero_friction_ad_hoc_handoff_with_receipt_and_secret_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tracked = root / "auth.py"
            tracked.write_text("TOKEN_TTL = 60\n", encoding="utf-8")
            (root / ".env").write_text("SECRET_KEY=supersecret\n", encoding="utf-8")
            ex = Exchange(root)

            # Reading default handoff before any task exists returns revision 0 in ad-hoc mode
            empty = ex.task_handoff()
            self.assertEqual(empty["task_id"], "default")
            self.assertEqual(empty["mode"], "ad-hoc")
            self.assertEqual(empty["revision"], 0)
            self.assertTrue(empty["receipt"]["ok"])

            # Secret inside handoff summary must be rejected
            with self.assertRaises(ConnectorError):
                ex.task_handoff(
                    "auth-fix",
                    "Use api_key = sk-1234567890abcdef to test",
                    revision=0,
                    author="claude-code",
                )

            # Agent 1 writes an ad-hoc handoff; .env is silently skipped into skipped_sensitive
            h1 = ex.task_handoff(
                "auth-fix",
                "Investigated PKCE flow.",
                revision=0,
                author="claude-code",
                files=["auth.py", ".env"],
            )
            self.assertEqual(h1["revision"], 1)
            self.assertEqual(h1["mode"], "ad-hoc")
            self.assertEqual(h1["receipt"]["unchanged"], ["auth.py"])
            self.assertEqual(h1["receipt"]["skipped_sensitive"], [".env"])

            # Reading before drift shows unchanged
            r1 = ex.task_handoff("auth-fix")
            self.assertTrue(r1["receipt"]["ok"])
            self.assertEqual(r1["receipt"]["unchanged"], ["auth.py"])

            # Someone modifies auth.py externally -> next agent immediately sees drift!
            tracked.write_text("TOKEN_TTL = 999\n", encoding="utf-8")
            r2 = ex.task_handoff("auth-fix")
            self.assertFalse(r2["receipt"]["ok"])
            self.assertEqual(r2["receipt"]["changed"], ["auth.py"])

            # Optimistic locking still prevents stale writes in ad-hoc mode
            with self.assertRaises(ConnectorError) as ctx:
                ex.task_handoff("auth-fix", "Overwrite attempt", revision=0, author="codex")
            self.assertIn("expected revision 1, got 0", str(ctx.exception))

            # Agent 2 updates revision 1 -> 2 and list_handoffs reports it
            h2 = ex.task_handoff("auth-fix", "Implemented fix and tests.", revision=1, author="codex")
            self.assertEqual(h2["revision"], 2)
            listed = ex.list_handoffs()
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["task_id"], "auth-fix")
            self.assertEqual(listed[0]["mode"], "ad-hoc")

    def test_strict_task_propose_and_controller_approve_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "core.py"
            target.write_text("v = 1\n", encoding="utf-8")
            ex = Exchange(root)

            draft = ex.propose_task(
                title="Refactor core",
                goal="Clean up v",
                files=["core.py"],
                acceptance=["Tests pass"],
                author="claude-code",
            )
            self.assertEqual(draft["state"], "draft")

            # Workers cannot claim an unapproved draft
            with self.assertRaises(ConnectorError):
                ex.claim(draft["id"], "claude-code")

            # Controller approves -> locks fresh baseline -> now claimable
            approved = ex.approve_task(draft["id"], actor="maintainer")
            self.assertEqual(approved["state"], "queued")
            claimed = ex.claim(draft["id"], "codex")
            self.assertEqual(claimed["state"], "running")

    def test_auto_git_root_and_git_status_handoff_receipt(self):
        import os
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
            sub = root / "pkg" / "sub"
            sub.mkdir(parents=True)
            (sub / "mod.py").write_text("a = 1\n", encoding="utf-8")
            (root / ".env").write_text("TOKEN=secret\n", encoding="utf-8")

            prev_cwd = os.getcwd()
            try:
                os.chdir(str(sub))
                ex = Exchange()  # No project arg -> auto-detects Git root
                self.assertEqual(ex.project, root)
                h = ex.task_handoff("auto-test", "Auto-detected files", revision=0, author="claude-code")
                self.assertIn("pkg/sub/mod.py", h["receipt"]["unchanged"])
                self.assertIn(".env", h["receipt"]["skipped_sensitive"])
            finally:
                os.chdir(prev_cwd)

    def test_custom_exchange_dir_interop_and_escape_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("hello\n", encoding="utf-8")
            ex = Exchange(root, exchange_dir=".workbench-connector")
            ex.enqueue("Task", "Goal", ["a.txt"], ["Done"])
            self.assertTrue((root / ".workbench-connector" / "exchange.sqlite3").is_file())

            # Reject Windows root-relative, drive-relative, absolute, and traversal storage paths
            for bad in ("/escape_root", "\\escape_root", "D:escape_drive", "../escape_up", "."):
                with self.assertRaises(ValueError):
                    Exchange(root, exchange_dir=bad)


if __name__ == "__main__":
    unittest.main()
