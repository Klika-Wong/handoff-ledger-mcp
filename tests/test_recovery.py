"""Unattended recovery with real files, checkpoints and local unittest runs."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, balance, hosts, quota, recovery, service
from handoff_ledger_mcp.cli import main


class ReadOnlyBalance(unittest.TestCase):
    def test_all_active_windows_must_be_open(self):
        groups = [dict(name="Gemini Models", buckets=[
            dict(remaining_fraction=.1), dict(remaining_fraction=0, disabled=True)]),
            dict(name="Claude and GPT models", buckets=[dict(remaining_fraction=0)])]
        self.assertTrue(balance._agy_available(groups, "gemini-4-neon-low"))
        self.assertFalse(balance._agy_available(groups, "claude-sonnet"))
        groups[0]["buckets"][1]["disabled"] = False
        self.assertFalse(balance._agy_available(groups, "gemini-4-neon-low"))
        for bad in (False, "1", None, 5):
            groups[0]["buckets"][1]["remaining_fraction"] = bad
            self.assertIsNone(balance._agy_available(groups, "gemini-4-neon-low"))
        self.assertIsNone(balance._agy_available(groups, "other"))

    def test_missing_quota_is_not_positive(self):
        self.assertTrue(balance._codex_available({"primary": {"usedPercent": 99}}))
        self.assertFalse(balance._codex_available({"primary": {"usedPercent": 1},
                                                  "secondary": {"usedPercent": 100}}))
        for value in (None, {}, {"primary": {"usedPercent": False}}, {"primary": "unknown"}):
            self.assertIsNone(balance._codex_available(value))

    def test_one_read_per_client_and_opt_in_slow_retry(self):
        specs = ["codex:a", "antigravity:gemini-b", "codex:b", "opencode:default"]
        with patch.object(balance, "_read", side_effect=[OSError(), [
                dict(name="Gemini Models", buckets=[dict(remaining_fraction=.2)])]]) as read:
            self.assertEqual(list(balance.ready(Path.cwd(), specs, False)), [specs[1]])
            self.assertEqual(read.call_count, 2)
        with patch.object(hosts, "executable", return_value="installed"):
            self.assertEqual(list(balance.ready(Path.cwd(), specs[-1:], True)), specs[-1:])


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        self.path = self.project / "feature.py"
        self.path.write_text("def answer(): return 0\n", encoding="utf8")
        test = self.project / "test_feature.py"
        test.write_text("import unittest\nfrom feature import answer\nclass Test(unittest.TestCase):\n"
                        "    def test_answer(self): self.assertEqual(answer(), 42)\n", encoding="utf8")
        for args in (["init", "-q"], ["add", "--", "."]):
            subprocess.run(["git", *args], cwd=self.project, capture_output=True, check=True)
        self.ex = Exchange(self.project)
        self.calls = []
        self.responses = [quota.Exhausted(), quota.Exhausted(partial=True)]
        self.args = ["code", "fix feature", "--file", "feature.py", "--test", "test_feature.py",
                     "--from", "claude", "--fallback", "gemini", "--no-memory", "--auto-resume"]
        for ctx in (patch.dict(os.environ, HANDOFF_LEDGER_HOME=str(root / "private")),
                    patch.object(hosts, "executable", return_value="client"),
                    patch.object(hosts, "_invoke", side_effect=self.invoke)):
            ctx.start()
            self.addCleanup(ctx.stop)
        no_child = patch.object(recovery, "_spawn")
        self.spawn = no_child.start()
        self.addCleanup(no_child.stop)

    def invoke(self, path, host, model, prompt, **kwargs):
        self.calls.append((host, json.loads(prompt.split("\nData:\n", 1)[1])))
        if self.responses:
            result = self.responses.pop(0)
            if isinstance(result, Exception):
                raise result
            return result()
        return self.edit()

    @staticmethod
    def edit():
        return json.dumps(dict(summary="finished", edits=[
            dict(file="feature.py", old="return 0", new="return 42")])), None

    def cli(self, *args):
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            code = main(["--project", str(self.project), *args])
        return code, log.getvalue()

    def queue(self):
        rc, output = self.cli(*self.args, "--yes")
        self.assertEqual(rc, 2, output)
        self.spawn.assert_called_once()
        self.topic = self.ex.list_handoffs()[0]["task_id"]
        self.folder = recovery._folder(self.topic)
        self.assertNotIn(self.project, self.folder.parents)
        self.assertEqual(self.load()["candidates"], ["claude:default", "gemini:default"])

    def load(self):
        return recovery._load(self.folder)

    def tick(self, choices):
        with redirect_stdout(io.StringIO()), patch.object(balance, "ready", return_value=choices):
            recovery._tick(self.folder, self.load())
        return self.load()

    def test_no_implicit_background_permission(self):
        self.assertEqual(self.cli(*self.args)[0], 1)
        self.assertEqual(self.cli(*self.args, "--dry-run")[0], 0)
        self.assertEqual(len(self.calls), 0)
        self.spawn.assert_not_called()

    def test_reconnect_armed_only_and_no_inflight_replay(self):
        self.queue()
        recovery.reconnect(self.ex)
        self.assertEqual(self.spawn.call_count, 2)
        recovery._store(self.folder, self.load(), "running")
        recovery.reconnect(self.ex)
        self.assertEqual(self.load()["reason"], "interrupted_in_flight")
        self.assertEqual(self.load()["state"], "needs-review")
        self.assertEqual(self.spawn.call_count, 2)

    def test_depleted_then_second_recovers(self):
        self.queue()
        waiting = self.tick([])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(waiting["state"], "waiting")
        self.assertGreater(waiting["next_check"], waiting["updated"])
        result = self.tick(["gemini:default"])
        self.assertEqual(result["state"], "passed")
        self.assertEqual([host for host, _ in self.calls], ["claude", "gemini", "gemini"])
        packet = self.calls[-1][1]
        self.assertEqual(packet["memory"], [])
        self.assertIn("test_answer", str(packet["results"]))
        self.assertIn("partial response discarded", packet["previous"]["progress"]["attempts"])
        self.assertEqual(result["passed_by"], "gemini:default")
        self.assertTrue(self.ex.task_handoff(self.topic)["receipt"]["verified"])
        recovery.worker(self.topic)
        self.assertEqual(len(self.calls), 3)

    def test_second_depletion_and_single_winner(self):
        self.queue()
        self.responses.append(quota.Exhausted())
        job = self.tick(["claude:default"])
        self.assertEqual(job["state"], "waiting")
        self.assertEqual(len(job["candidates"]), 2)
        result = self.tick(job["candidates"])
        self.assertEqual(result["state"], "passed")
        self.assertEqual(len(self.calls), 4)

    def test_no_new_charge_after_external_edit(self):
        self.queue()
        self.path.write_text("different work", encoding="utf8")
        job = self.load()
        job["next_check"] = 0
        recovery._store(self.folder, job, "waiting")
        with patch.object(balance, "ready", return_value=["gemini:default"]):
            recovery.worker(self.topic)
        self.assertEqual(self.load()["state"], "needs-review")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.path.read_text(), "different work")

    def test_restart_lease_exclusion_and_cancel(self):
        self.queue()
        with service._exclusive_runner_lock(self.folder / "runner.lock"):
            self.assertEqual(self.cli("recovery", "restart", self.topic)[0], 0)
            self.spawn.assert_called_once()
            with self.assertRaises(ValueError):
                recovery.worker(self.topic)
        self.assertEqual(self.cli("recovery", "revive")[0], 0)
        self.assertEqual(self.spawn.call_count, 2)
        self.assertEqual(self.cli("recovery", "cancel", self.topic)[0], 0)
        self.assertEqual(self.load()["state"], "cancelled")
        recovery.worker(self.topic)
        self.assertEqual(len(self.calls), 2)

    def test_cancel_while_model_is_replying(self):
        self.queue()

        def cancel():
            self.cli("recovery", "cancel", self.topic)
            return self.edit()

        self.responses.append(cancel)
        job = self.load()
        job["next_check"] = 0
        recovery._store(self.folder, job, "waiting")
        with patch.object(balance, "ready", return_value=["gemini:default"]), redirect_stdout(io.StringIO()):
            recovery.worker(self.topic)
        self.assertEqual(self.load()["state"], "cancelled")
        self.assertIn("return 0", self.path.read_text())

    def test_tests_still_red_do_not_trigger_infinite_resends(self):
        self.queue()
        self.responses.extend([lambda: (json.dumps(dict(summary="no change", edits=[])), None)] * 2)
        state = self.tick(self.load()["candidates"])
        self.assertEqual(state["state"], "needs-review")
        self.assertEqual(len(self.calls), 4)

    def test_never_retry_uncertain_in_flight(self):
        self.queue()
        recovery._store(self.folder, self.load(), "running")
        self.assertEqual(self.cli("recovery", "revive")[0], 0)
        self.spawn.assert_called_once()
        recovery.worker(self.topic)
        self.assertEqual(len(self.calls), 2)

    def test_unknown_failure_does_not_start_worker(self):
        self.responses = [ValueError("timeout")]
        self.assertEqual(self.cli(*self.args, "--yes")[0], 1)
        self.spawn.assert_not_called()

