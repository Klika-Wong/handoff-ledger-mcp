"""Independent connections, upgrade rollback and local activity receipts."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from handoff_ledger_mcp import activity
from handoff_ledger_mcp.auto_session import AutoSession
from handoff_ledger_mcp.doctor import upgrade_probe
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.server import build_server
from test_light_mcp import call


class Conversations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.x = Exchange(self.root)
        self.file = self.root / "sample.py"
        self.file.write_text("old")

    def server(self):
        return build_server(self.x, client="codex", profile="standard", home=self.root)

    def test_multiple(self):
        session = AutoSession(self.x)
        def read(i, summary="original", fresh=False):
            return session.compare(dict(task_id=str(i), revision=1, summary=summary),
                                   fresh, ["p", "m", "c", "standard", "task_resume", str(i)])
        for i in range(1000):
            self.assertIn("summary", read(i))
        self.assertEqual(len(session.last), 8)
        self.assertNotIn("original", repr(session.last))
        self.assertEqual(read(992)["sync"], "unchanged")
        self.assertEqual(read(993, "updated")["sync"], "delta")
        self.assertIn("summary", read(0))
        self.assertIn("summary", read(992, fresh=True))

    def test_resume_fresh_in_new_conversation(self):
        for topic in ("a", "b"):
            self.x.task_handoff(topic, topic, files=["sample.py"])
        first, second = self.server(), self.server()
        for topic in ("a", "b"):
            self.assertIn("summary", call(first, "task_resume", task_id=topic))
        self.assertEqual(call(first, "task_resume", task_id="a")["sync"], "unchanged")
        self.assertEqual(call(second, "task_resume", task_id="a")["summary"], "a")
        self.file.write_text("new")
        first.checkpoint()
        result = call(second, "task_resume", task_id="a")
        self.assertEqual(result["prior_observation"]["changed"], 1)
        self.assertIn("handoff_files_changed", result["warnings"])
        self.assertEqual(result["revision"], 1)
        self.assertEqual(call(first, "task_resume")["selection"], "choose")
        self.assertIsNone(first.watching)

    def test_concurrent_observations(self):
        self.x.task_handoff("a", "manual checkpoint", files=["sample.py"])
        self.file.write_text("new")
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: activity.observe(self.x, "a", 1), range(24)))
        with self.x.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM activity_drafts").fetchone()[0], 1)
        self.x.task_handoff("a", "next", revision=1, files=["sample.py"])
        activity.observe(self.x, "a", 1)
        self.assertIsNone(activity.previous_change(self.x, "a", 2))
        activity.observe(self.x, "a", 2)
        self.assertIsNone(activity.previous_change(self.x, "a", 1))

    def test_git_selection_and_check_coverage(self):
        other = self.root / "second.py"
        other.write_text("original")
        for args in (["init", "-q"], ["add", "sample.py", "second.py"],
                     ["-c", "user.name=Test", "-c", "user.email=test@example.org",
                      "-c", "commit.gpgsign=false", "commit", "-qm", "fixture"]):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)
        self.x.task_handoff("a", "first", files=["sample.py"])
        self.x.task_handoff("b", "second", files=["second.py"], checks=[dict(command="tests", exit_code=0)])
        s = self.server()
        self.assertEqual(call(s, "task_resume")["selection"], "choose")
        self.file.write_text("change")
        self.assertEqual(call(s, "task_resume")["task_id"], "a")
        self.assertIn("check_git_coverage", call(s, "task_resume", task_id="b")["warnings"])
        other.write_text("change")
        self.assertEqual(call(s, "task_resume")["selection"], "choose")
        self.assertEqual(call(s, "task_resume", intent="continue task:b")["task_id"], "b")

    def test_crash_pointer_is_scoped_and_ambiguous_sessions_do_not_guess(self):
        for topic in ("a", "b"):
            self.x.task_handoff(topic, topic, files=["sample.py"])
        first = self.server()
        call(first, "task_resume", task_id="a")
        other = build_server(self.x, client="other", profile="standard", home=self.root)
        self.assertEqual(call(other, "task_resume", intent="继续")["selection"], "choose")
        self.assertEqual(call(self.server(), "task_resume", intent="继续")["task_id"], "a")
        call(first, "task_resume", task_id="b")
        self.assertEqual(call(self.server(), "task_resume", intent="resume")["selection"], "choose")

    def test_changed_revision_invalidates_anchor(self):
        for topic in ("a", "b"):
            self.x.task_handoff(topic, topic, files=["sample.py"])
        call(self.server(), "task_resume", task_id="a")
        self.x.task_handoff("b", "updated", revision=1, files=["sample.py"])
        self.assertEqual(call(self.server(), "task_resume", intent="continue")["selection"], "choose")

    def test_migration_atomic(self):
        with self.x.connect() as db:
            db.execute("CREATE TABLE marker(value)")
            db.execute("INSERT INTO marker VALUES(1)")
        def fail(db):
            db.execute("ALTER TABLE marker ADD COLUMN partial")
            raise ValueError("stop")
        with patch("handoff_ledger_mcp.checkpoints.initialize", side_effect=fail):
            with self.assertRaises(ValueError):
                Exchange(self.root)
        with self.x.connect() as db:
            self.assertEqual(tuple(db.execute("SELECT * FROM marker").fetchone()), (1,))
        before = self.x.database.read_bytes()
        self.assertEqual(upgrade_probe(self.root, self.x.directory), "verified_copy")
        self.assertEqual(before, self.x.database.read_bytes())
