"""Offline regression tests for read-only handoff stall detection (#31)."""
import asyncio
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp import checkpoints
from handoff_ledger_mcp.cli import main
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.resume import resume
from handoff_ledger_mcp.server import build_server


class TestStallDetector(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        self.target = self.root / "app.py"
        self.target.write_text("x = 1\n", encoding="utf-8")
        self.ex = Exchange(self.root)

    def _cli(self, *args: str) -> str:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["--project", str(self.root), *args])
        self.assertEqual(code, 0)
        return buf.getvalue()

    def test_pure_stall_count_helper_edge_cases(self):
        fail_a = {"fingerprint": "fp-a", "checks": [{"command": "pytest", "exit_code": 1, "status": "failed"}]}
        not_run_a = {"fingerprint": "fp-a", "checks": [{"command": "pytest", "exit_code": None, "status": "not_run"}]}
        pass_a = {"fingerprint": "fp-a", "checks": [{"command": "pytest", "exit_code": 0, "status": "passed"}]}
        fail_b = {"fingerprint": "fp-b", "checks": [{"command": "pytest", "exit_code": 1, "status": "failed"}]}
        no_checks = {"fingerprint": "fp-a", "checks": []}
        legacy = {"checks": [{"command": "pytest", "exit_code": 1, "status": "failed"}]}

        self.assertEqual(checkpoints.stall_count([]), 0)
        self.assertEqual(checkpoints.stall_count([fail_a]), 0)
        self.assertEqual(checkpoints.stall_count([fail_a, fail_a]), 2)
        self.assertEqual(checkpoints.stall_count([fail_a, not_run_a, fail_a]), 3)
        self.assertEqual(checkpoints.stall_count([fail_b, fail_a, fail_a, fail_a]), 0)
        self.assertEqual(checkpoints.stall_count([pass_a, fail_a, fail_a, fail_a]), 0)
        self.assertEqual(checkpoints.stall_count([no_checks, fail_a, fail_a]), 0)
        self.assertEqual(checkpoints.stall_count([legacy, legacy, legacy]), 0)
        self.assertEqual(checkpoints.stall_count(["not-json", None]), 0)

    def test_three_unchanged_failing_checkpoints_trigger_stall_warning(self):
        failing = [{"command": "pytest", "exit_code": 1, "result": "AssertionError"}]
        for rev in range(3):
            self.ex.task_handoff(
                "bugfix",
                f"attempt {rev + 1}",
                revision=rev,
                author="worker",
                files=["app.py"],
                checks=failing,
            )
            state = resume(self.ex, "bugfix")
            if rev == 0:
                self.assertEqual(state["stall_count"], 0)
                self.assertNotIn("stalled_handoff_loop", state["warnings"])
            elif rev == 1:
                self.assertEqual(state["stall_count"], 2)
                self.assertNotIn("stalled_handoff_loop", state["warnings"])
            else:
                self.assertEqual(state["stall_count"], 3)
                self.assertIn("stalled_handoff_loop", state["warnings"])
                self.assertIn("Pause and ask the operator to re-scope", state["next_action"])

        # CLI `hl resume` (JSON and Markdown) surfaces the same read-only warning.
        cli_json = json.loads(self._cli("resume", "bugfix"))
        self.assertEqual(cli_json["stall_count"], 3)
        self.assertIn("stalled_handoff_loop", cli_json["warnings"])
        cli_md = self._cli("resume", "bugfix", "--markdown")
        self.assertIn("stalled_handoff_loop", cli_md)

        # Read-only guarantee: history length and revision never mutate on resume.
        self.assertEqual(len(self.ex.handoff_history("bugfix")), 3)
        self.assertEqual(self.ex.task_handoff("bugfix")["revision"], 3)

    def test_file_progress_and_passing_checks_reset_stall_count_to_zero(self):
        failing = [{"command": "pytest", "exit_code": 1, "result": "still failing"}]
        for rev in range(3):
            self.ex.task_handoff(
                "progress",
                f"retry {rev + 1}",
                revision=rev,
                author="worker",
                files=["app.py"],
                checks=failing,
            )
        self.assertEqual(resume(self.ex, "progress")["stall_count"], 3)

        # Editing the tracked file changes the fingerprint and resets stall_count to 0,
        # even if the test suite is still failing on the new edit.
        self.target.write_text("x = 2\n", encoding="utf-8")
        self.ex.task_handoff(
            "progress",
            "edited app.py",
            revision=3,
            author="worker",
            files=["app.py"],
            checks=failing,
        )
        after_edit = resume(self.ex, "progress")
        self.assertEqual(after_edit["stall_count"], 0)
        self.assertNotIn("stalled_handoff_loop", after_edit["warnings"])

        # Build up another 3-revision stall, then resolve via passing checks.
        for rev in (4, 5):
            self.ex.task_handoff(
                "progress",
                f"retry again {rev}",
                revision=rev,
                author="worker",
                files=["app.py"],
                checks=failing,
            )
        self.assertEqual(resume(self.ex, "progress")["stall_count"], 3)

        self.ex.task_handoff(
            "progress",
            "tests green",
            revision=6,
            author="worker",
            files=["app.py"],
            checks=[{"command": "pytest", "exit_code": 0, "result": "ok"}],
        )
        after_pass = resume(self.ex, "progress")
        self.assertEqual(after_pass["stall_count"], 0)
        self.assertNotIn("stalled_handoff_loop", after_pass["warnings"])

    def test_legacy_and_no_check_handoffs_stay_clean(self):
        for rev in range(4):
            self.ex.task_handoff(
                "no-checks",
                f"note {rev + 1}",
                revision=rev,
                author="worker",
                files=["app.py"],
            )
        state = resume(self.ex, "no-checks")
        self.assertEqual(state["stall_count"], 0)
        self.assertNotIn("stalled_handoff_loop", state["warnings"])

        # Legacy receipt rows without checkpoint metadata stay 0.
        with self.ex.connect() as db:
            db.execute(
                "INSERT INTO task_handoffs(task_id, revision, author, summary, receipt) VALUES(?,?,?,?,?)",
                ("legacy-topic", 1, "old", "old note", json.dumps({"version": 1})),
            )
        legacy_state = resume(self.ex, "legacy-topic")
        self.assertEqual(legacy_state["stall_count"], 0)
        self.assertNotIn("stalled_handoff_loop", legacy_state["warnings"])

    def test_strict_task_stall_does_not_mutate_task_state_and_validates_mcp_schema(self):
        task = self.ex.enqueue("Fix app", "Make tests pass", ["app.py"], ["pytest passes"])
        tid = task["id"]
        failing = [{"command": "pytest", "exit_code": 1, "result": "fail"}]
        for rev in range(3):
            self.ex.task_handoff(
                tid,
                f"strict attempt {rev + 1}",
                revision=rev,
                author="worker",
                files=["app.py"],
                checks=failing,
            )

        resumed = resume(self.ex, tid)
        self.assertEqual(resumed["state"], "queued")
        self.assertEqual(resumed["stall_count"], 3)
        self.assertIn("stalled_handoff_loop", resumed["warnings"])
        self.assertEqual(self.ex.get(tid)["state"], "queued")

        # Validate MCP task_resume output schema and runtime payload.
        home = Path(self.tmp.name) / "home"
        server = build_server(self.ex, client="codex", home=home)
        result = asyncio.run(server.call_tool("task_resume", {"task_id": tid}))
        self.assertTrue(result)


if __name__ == "__main__":
    unittest.main()
