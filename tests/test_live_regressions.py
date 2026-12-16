"""Cases observed with two independent command-line clients on Windows."""
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

from handoff_ledger_mcp.cli import main
from handoff_ledger_mcp.exchange import ConnectorError, Exchange


class LiveRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        self.ex = Exchange(self.root)
        self.file = self.root / "ttl.py"
        self.write(30)
        self.git("add", "ttl.py")
        self.git("commit", "-qm", "base")

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
             "-c", "commit.gpgSign=false", *args], cwd=self.root, capture_output=True,
            stdin=subprocess.DEVNULL, check=True,
        ).stdout

    def write(self, value, newline="\n"):
        self.file.write_text(f"TTL = {value}\n", encoding="utf-8", newline=newline)

    def cli(self, *args, answer=""):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(answer)), redirect_stdout(out), redirect_stderr(err):
            code = main(["--project", str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def submit(self, *, stage_wrong=False):
        tid = self.ex.enqueue("TTL", "Update", ["ttl.py"], ["Check TTL"])["id"]
        claim = self.ex.claim(tid, "worker")["claim"]
        if stage_wrong:
            self.write(121)
            self.git("add", "ttl.py")
        self.write(120)
        self.ex.submit(tid, claim, "Updated")
        return tid

    def test_inconsistent_index_blocks_every_path_until_fixed(self):
        tid = self.submit(stage_wrong=True)
        with self.assertRaisesRegex(ConnectorError, "staged content differs"):
            self.ex.review(tid, "accepted", "Manual")
        code, _, screen = self.cli("review", answer="y\n")
        self.assertIn("staged content differs", screen)
        self.assertNotIn("[y] accept", screen)
        code, output, _ = self.cli("review", "--yes")
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(output)["skipped"], [tid])
        code, _, err = self.cli("review", "--task", tid, "--verdict", "accepted", "--evidence", "Test")
        self.assertEqual(code, 1)
        self.assertIn("ttl.py", err)
        self.assertEqual(self.ex.get(tid)["state"], "review")
        self.assertEqual(self.git("show", ":ttl.py"), b"TTL = 121\n")
        self.git("add", "ttl.py")
        code, output, _ = self.cli("review", "--yes")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["accepted"], [tid])

    def test_staged_deletion_recreated_in_worktree(self):
        tid = self.submit()
        self.git("rm", "--cached", "-q", "--", "ttl.py")
        scope = self.ex.review_checks(self.ex.get(tid))["scope"]
        self.assertIn("ttl.py", scope["staged"])
        self.assertIn("ttl.py", scope["untracked"])
        self.assertIn("ttl.py", scope["index_mismatches"])
        self.assertEqual(self.cli("review", "-y")[0], 3)

    def test_normalized_eol_and_multiple_paths(self):
        self.git("config", "core.autocrlf", "true")
        second = self.root / "two words.py"
        second.write_bytes(b"a=1\r\n")
        tid = self.ex.enqueue("Update", "Edit", ["ttl.py", second.name], ["Check"])["id"]
        claim = self.ex.claim(tid, "agent")["claim"]
        self.write(120, "\r\n")
        self.git("add", "--", "ttl.py", second.name)
        self.assertNotEqual(self.git("show", ":ttl.py"), self.file.read_bytes())
        self.ex.submit(tid, claim, "Ready")
        self.assertEqual(self.ex.review(tid, "accepted", "Checked")["state"], "accepted")

    def test_partial_batch_and_no_pending_tasks(self):
        self.assertEqual(self.cli("review", "--yes")[0], 0)
        tid = self.submit()
        self.write(122)
        other = self.submit()
        # Both now match 120. Make one submission differ without staging.
        self.write(123)
        third = self.ex.enqueue("Third", "Check", ["ttl.py"], ["Check"])["id"]
        claim = self.ex.claim(third, "agent")["claim"]
        self.ex.submit(third, claim, "Ready")
        code, out, _ = self.cli("review", "--yes")
        result = json.loads(out)
        self.assertEqual(code, 3)
        self.assertEqual(set(result["skipped"]), {tid, other})
        self.assertEqual(result["accepted"], [third])
        self.assertEqual(self.ex.get(tid)["state"], "review")

    def test_diagnostics_survive_read_and_never_copy_git_stderr(self):
        for reason, error in (
            ("git_missing", FileNotFoundError()),
            ("permission", PermissionError()),
            ("timeout", subprocess.TimeoutExpired("git", 5)),
            ("ownership", subprocess.CalledProcessError(
                128, ["git"], stderr=b"fatal: detected dubious ownership in repository at TEST_PATH")),
            ("non_git", subprocess.CalledProcessError(128, ["git"], stderr=b"not a git repository")),
            ("unavailable", subprocess.CalledProcessError(2, ["git"], stderr=b"TEST_PATH")),
        ):
            with self.subTest(reason=reason):
                with patch("handoff_ledger_mcp.git_state.subprocess.run", side_effect=error):
                    receipt = self.ex.task_handoff(reason, "Test")["receipt"]
                self.assertEqual(receipt["source"], "git_unavailable")
                self.assertEqual(receipt["git_error"], reason)
                self.assertTrue(receipt["git_hint"])
                self.assertFalse(receipt["verified"])
                self.assertNotIn("TEST_PATH", json.dumps(receipt))
                self.assertEqual(self.ex.task_handoff(reason)["receipt"], receipt)

    def test_preapproval_scope_warning_appears_before_decision(self):
        (self.root / ".env").write_text("# fixture only", encoding="utf-8")
        tid = self.ex.propose_task("TTL", "Adjust", ["ttl.py"], ["Check"])["id"]
        _, _, screen = self.cli("approve", answer="s\n")
        self.assertIn("outside allowlist", screen)
        self.assertIn(".env", screen)
        self.assertNotIn("fixture only", screen)
        self.assertEqual(self.ex.get(tid)["state"], "draft")
        code, _, screen = self.cli("approve", "--task", tid)
        self.assertEqual(code, 0)
        self.assertIn("outside allowlist", screen)
        self.assertEqual(self.ex.get(tid)["state"], "queued")

    def test_codex_batch_explicit_opt_in_only(self):
        code, normal, _ = self.cli("config", "--format", "codex")
        self.assertEqual(code, 0)
        self.assertNotIn("approval_mode", normal)
        code, snippet, _ = self.cli("config", "--installed", "--format", "codex", "--codex-batch")
        self.assertEqual(code, 0)
        self.assertIn('"--agent", "codex"', snippet)
        self.assertEqual(snippet.count("approval_mode"), 3)
        for tool in ("handoff_status", "task_handoff", "task_propose"):
            self.assertIn(f'tools.{tool}.approval_mode = "approve"', snippet)
        self.assertNotIn("task_claim", snippet)
        self.assertNotIn("task_submit", snippet)
        self.assertEqual(self.cli("config", "--format", "cursor", "--codex-batch")[0], 1)
