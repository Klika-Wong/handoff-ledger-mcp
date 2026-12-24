"""Listener integration checks with local, non-billable callbacks."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange
from handoff_ledger_mcp.peers import Listener, presence
from handoff_ledger_mcp import hosts


class Peers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ex = Exchange(self.root)

    def emit(self, agent="a", topic="same", rev=0, summary="one", **kw):
        return self.ex.task_handoff(topic, summary, rev, agent, [], **kw)

    def listen(self, agent, **kwargs):
        return Listener(self.ex, "same", agent, "test", **kwargs)

    def test_reciprocal_exact_topic_no_echo(self):
        with self.listen("a", follow_up=True) as a, self.listen("b", follow_up=True) as b:
            self.assertEqual(len(presence(self.ex)["online"]), 2)
            self.emit(topic="same-extra")
            self.assertFalse(presence(self.ex)["recent"])
            for rev, sender, first, second in [(0, "a:writer", b, a), (3, "b", a, b)]:
                self.emit(sender, rev=rev, summary=f"seed {rev}")
                self.assertIsNone(second.step(self.fail))
                one = first.step(lambda data: "first reply")
                two = second.step(lambda data: "second reply")
                self.assertEqual([one["depth"], two["depth"]], [0, 1])
                self.assertEqual(two["reply"], rev + 3)
                self.assertIsNone(first.step(self.fail))
                self.assertIsNone(second.step(self.fail))
        self.assertEqual(presence(self.ex)["online"], [])
        self.assertEqual([r["status"] for r in presence(self.ex)["recent"]], ["done"] * 4)

    def test_replace_burst_and_no_default_followup(self):
        with self.listen("a") as a, self.listen("b") as b:
            self.emit()
            self.emit(rev=1, summary="two")
            reply = b.step(lambda packet: packet["summary"] + " reviewed")
            self.assertEqual(reply["received"], 2)
            self.assertIsNone(a.step(self.fail))
            self.assertEqual([r["status"] for r in presence(self.ex)["recent"]], ["done", "superseded"])

    def test_rejection_and_rollback_do_not_invoke_host(self):
        with self.listen("b") as b:
            self.emit(progress={"question": "operator?"})
            self.assertIsNone(b.step(self.fail))
            with self.assertRaises(ValueError):
                self.emit()
            self.emit(rev=1, summary="work")
            self.ex.task_handoff("same", revision=2, restore_revision=1)
            self.assertIsNone(b.step(self.fail))

    def test_timeout_is_never_retried(self):
        with self.listen("b") as b:
            self.emit()
            with self.assertRaises(TimeoutError):
                b.step(lambda _: (_ for _ in ()).throw(TimeoutError()))
            self.assertIsNone(b.step(self.fail))
        with self.listen("b") as again:
            self.assertIsNone(again.step(self.fail))
        self.assertEqual(presence(self.ex)["recent"][0]["status"], "uncertain")

    def test_result_cannot_overwrite_new_input(self):
        def race(_):
            self.emit(rev=1, summary="newer")
            return "stale response"
        with self.listen("b") as b:
            self.emit()
            with self.assertRaisesRegex(ValueError, "current"):
                b.step(race)
            self.assertEqual(self.ex.task_handoff("same")["summary"], "newer")

    def test_lease_replacement_fences_stale_worker(self):
        with self.listen("b") as b:
            with self.assertRaisesRegex(ValueError, "already active"):
                with self.listen("b"):
                    self.fail()
            self.emit()
            with patch("handoff_ledger_mcp.peers.time.time", return_value=10**10):
                self.assertFalse(presence(self.ex)["online"])
                with self.listen("b") as other:
                    self.assertIsNone(other.step(self.fail))
            with self.assertRaisesRegex(ValueError, "expired"):
                b.step(self.fail)

    def test_host_only_processes_explicit_bounded_work(self):
        with self.listen("b") as b:
            self.emit()
            self.assertEqual(len(b.run(lambda _: "one response", limit=1)), 1)
            with self.assertRaises(ValueError):
                b.run(self.fail, limit=0)
        self.emit(rev=2, summary="not subscribed")
        with self.listen("b") as b:
            self.assertIsNone(b.step(self.fail))

    def test_invalid_host_response_cannot_be_saved(self):
        with patch.object(hosts, "executable", return_value="test"), \
                patch.object(hosts, "catalog", return_value=dict(models=["one"])), \
                patch.object(hosts, "_codex", return_value='{"summary":"ok","command":"no"}'):
            with self.assertRaises(ValueError):
                hosts.responder(self.ex.project, "codex", "two", "brief")
            with self.assertRaises(ValueError):
                hosts.responder(self.ex.project, "codex", "one", "brief")({})

    def test_watch_only_metadata_keeps_independent_positions(self):
        from handoff_ledger_mcp.memory_flow import MemoryFlow
        from handoff_ledger_mcp.peers import watch
        memory = MemoryFlow(self.root)
        memory.append_event("writer", "propose", "fact", dict(scope="task:same-x", body="hidden"))
        self.emit()
        self.emit(rev=1, summary="second")
        before = watch(self.ex, "same")
        self.assertEqual(next(before)["revision"], 1)
        self.assertEqual(next(before)["revision"], 2)
        self.assertEqual(next(before)["event"], "listeners")
        event = memory.append_event("writer", "propose", "fact", dict(scope="task:same", body="hidden"))
        other = watch(self.ex, "same", revision=1)
        self.assertEqual(next(other)["revision"], 2)
        item = next(other)
        self.assertEqual(item["entry_id"], event["entry_id"])
        self.assertNotIn("hidden", str(item))
        self.assertEqual(next(watch(self.ex, "same", 2, item["seq"]))["event"], "listeners")

    def test_cannot_listen_on_a_formal_task(self):
        (self.root / "file.py").write_text("pass", encoding="utf8")
        task = self.ex.propose_task("draft", "check", ["file.py"], ["ok"])
        with self.assertRaisesRegex(ValueError, "undirected"):
            with Listener(self.ex, task["id"], "host", "example"):
                self.fail()

    def test_model_returned_but_write_rejected(self):
        with self.listen("b") as worker:
            self.emit(summary="x" * 3999)
            with self.assertRaises(ValueError):
                worker.step(lambda _: "addition")
        recent = presence(self.ex)["recent"]
        self.assertEqual((recent[0]["returned"], recent[0]["status"]), (1, "uncertain"))
        self.assertEqual(self.ex.task_handoff("same")["revision"], 1)
