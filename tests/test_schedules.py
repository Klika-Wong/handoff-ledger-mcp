"""Offline approval, isolation, parallelism and process-crash recovery."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, MemoryFlow, schedules
from handoff_ledger_mcp.peers import Listener, presence


def route(topic="north", agent="codex"):
    return dict(topic=topic, host=agent, model="local", brief="review", limit=1,
                follow_up=False, context="shared")


def plan(*routes):
    return dict(calls=len(routes), chars=200000, parallel=2, ttl=120, routes=list(routes))


def crash_once(ex, spec, ident, idle):
    with ex.connect() as db:
        staged = db.execute("SELECT 1 FROM peer_deliveries WHERE status='staged'").fetchone()
    if not staged:
        original = Listener._stage

        def interrupt(worker, revision, reply):
            original(worker, revision, reply)
            os._exit(73)

        with patch.object(Listener, "_stage", interrupt):
            schedules.supervise(ex, spec, ident, factory=lambda *_: lambda _: "saved",
                                idle=idle, lease=5)
    else:
        def forbidden(*_):
            raise AssertionError("repeated provider call")
        schedules.supervise(ex, spec, ident, factory=forbidden, idle=idle, lease=5)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ex = Exchange(Path(tmp.name).resolve())
        self.spec = plan(route())

    def grant(self):
        self.ident = schedules.authorize(self.ex, self.spec)
        return self.ident

    def emit(self, topic="north", revision=0, body="ready"):
        return self.ex.task_handoff(topic, body, revision, "tester", [])

    def run_plan(self, respond):
        return schedules.supervise(self.ex, self.spec, self.ident, idle=2,
                                   factory=lambda *_: respond)

    def test_real_process_exit_after_stage_no_second_call(self):
        self.grant()
        self.emit()
        result = schedules.guard(self.ex, self.spec, self.ident, idle=3,
                                 child=crash_once, restarts=1)
        self.assertEqual((result["restarts"], result["used"], result["jobs"]), (1, 1, {"done": 1}))
        self.assertEqual(self.ex.task_handoff("north")["summary"], "ready\nsaved")
        self.assertFalse(presence(self.ex)["online"])

    def test_approval_bound_to_exact_plan_and_unique_routes(self):
        self.grant()
        with self.assertRaises(ValueError):
            self.grant()
        for field, value in [("brief", "changed"), ("context", "task"), ("model", "expensive")]:
            self.spec["routes"] = [dict(route(), **{field: value})]
            with self.assertRaises(ValueError):
                self.run_plan(self.fail)

    def test_pause_revoke_and_expiration(self):
        self.grant()
        schedules.control(self.ex, self.ident, "pause")
        self.emit()
        self.assertEqual(self.run_plan(self.fail)["jobs"], {"queued": 1})
        schedules.control(self.ex, self.ident, "resume")
        def revoke(_):
            schedules.control(self.ex, self.ident, "revoke")
            return "late"
        self.assertEqual(self.run_plan(revoke)["state"], "revoked")
        self.assertEqual(self.ex.task_handoff("north")["revision"], 1)
        with self.assertRaises(ValueError):
            schedules.control(self.ex, self.ident, "resume")
        self.grant()
        with patch("time.time", return_value=time.time() + 150):
            with self.assertRaises(ValueError):
                self.run_plan(self.fail)

    def test_offline_scope_and_old_history(self):
        self.emit(body="early constraints")
        self.grant()
        store = MemoryFlow(self.ex.project)
        for scope, body, event in [("task:north", "accepted", "import"),
                                   ("task:north", "pending-review", "propose"),
                                   ("task:north-2", "another", "import"),
                                   ("project", "unpinned", "import")]:
            store.append_event("tester", event, "fact", dict(scope=scope, body=body))
        pin = store.append_event("tester", "import", "fact", dict(body="shared requirement"))
        store.append_event("tester", "pin", "fact", {}, entry_id=pin["entry_id"])
        self.emit(revision=1)
        seen = []
        result = self.run_plan(lambda data: seen.append(json.dumps(data)) or "ok")
        self.assertEqual(result["jobs"], {"done": 1})
        for key in ("accepted", "early constraints", "shared requirement"):
            self.assertIn(key, seen[0])
        for key in ("another", "pending-review", "unpinned"):
            self.assertNotIn(key, seen[0])

    def test_concurrent_routes_do_not_cross(self):
        self.spec = plan(route(), route("south", "antigravity"))
        self.grant()
        gate = threading.Barrier(2, timeout=5)
        def run(packet):
            gate.wait()
            return "ack " + packet["task_id"]
        self.emit()
        self.emit("south")
        self.assertEqual(self.run_plan(run)["jobs"], {"done": 2})
        for key in ["north", "south"]:
            self.assertEqual(self.ex.task_handoff(key)["summary"], "ready\nack " + key)

    def test_two_consumers_one_remaining_call(self):
        self.spec = dict(plan(route(), route("south")), calls=1)
        self.grant()
        self.emit()
        self.emit("south")
        calls = []
        result = self.run_plan(lambda p: calls.append(p) or "hello")
        self.assertEqual((len(calls), result["used"], result["jobs"]), (1, 1, {"done": 1, "budget": 1}))

    def test_character_cap_blocks_before_call(self):
        self.spec["chars"] = 10
        self.grant()
        self.emit()
        result = self.run_plan(self.fail)
        self.assertEqual((result["used"], result["jobs"]), (0, {"budget": 1}))

    def test_memory_changed_while_running_fences_response(self):
        self.grant()
        self.emit()
        def edit(_):
            MemoryFlow(self.ex.project).append_event("a", "import", "fact",
                                                     dict(scope="task:north", body="new fact"))
            return "obsolete"
        self.assertEqual(self.run_plan(edit)["jobs"], {"conflict": 1})
        self.assertEqual(self.ex.task_handoff("north")["revision"], 1)

    def test_unknown_result_never_retried(self):
        self.grant()
        self.emit()
        def timeout(_):
            raise TimeoutError
        self.assertEqual(self.run_plan(timeout)["jobs"], {"uncertain": 1})
        self.assertEqual(self.ex.task_handoff("north")["revision"], 1)
        with self.assertRaises(ValueError):
            self.run_plan(self.fail)

    def test_preflight_change_blocks_before_quota(self):
        self.grant()
        self.emit()
        def prepare(*_):
            MemoryFlow(self.ex.project).append_event("a", "import", "fact",
                                                     dict(scope="task:north", body="new rule"))
            return self.fail
        state = schedules.supervise(self.ex, self.spec, self.ident, idle=2, factory=prepare)
        self.assertEqual((state["used"], state["jobs"]), (0, {"blocked": 1}))

    def test_offline_budget_metadata_no_approval_or_brief(self):
        self.grant()
        self.emit()
        state = presence(self.ex)
        self.assertEqual(state["recent"][0]["status"], "queued")
        self.assertEqual(state["subscriptions"][0]["remaining_calls"], 1)
        self.assertNotIn(self.ident, str(state))
        self.assertNotIn("brief", str(state))

    def test_transient_listener_crash_expires_without_offline_replay(self):
        ident = schedules.authorize(self.ex, self.spec, transient=True)
        self.emit()
        self.assertFalse(schedules.control(self.ex, ident)["jobs"])
        with patch("time.time", return_value=time.time() + 20):
            self.assertEqual(schedules.control(self.ex, ident)["state"], "expired")
            self.grant()

    def test_parallel_same_revision_one_winner(self):
        self.spec = plan(route(), route("north", "antigravity"))
        self.grant()
        self.emit()
        gate = threading.Barrier(2, timeout=5)
        def race(p):
            gate.wait()
            return p["agent"] + " update"
        result = self.run_plan(race)
        self.assertEqual(result["jobs"], {"done": 1, "conflict": 1})
        self.assertEqual(self.ex.task_handoff("north")["revision"], 2)

    def test_late_response_pause_and_restart_uses_draft(self):
        self.grant()
        self.emit()
        def pause(_):
            schedules.control(self.ex, self.ident, "pause")
            return "valid response"
        self.assertEqual(self.run_plan(pause)["jobs"], {"staged": 1})
        schedules.control(self.ex, self.ident, "resume")
        result = self.run_plan(self.fail)
        self.assertEqual((result["used"], result["jobs"]), (1, {"done": 1}))

    def test_context_limits_and_no_cross_scope(self):
        from handoff_ledger_mcp.peer_context import context
        store = MemoryFlow(self.ex.project)
        store.append_event("a", "import", "fact", dict(scope="task:north", body="x" * 82000))
        store.append_event("a", "import", "risk", dict(scope="task:north", body="must keep"))
        self.assertEqual(context(self.ex, "north", 1, "head"), {})
        block = context(self.ex, "north", 1, "task")
        self.assertEqual(block["omitted_memory"], 1)
        self.assertEqual([r["body"] for r in block["memory"]], ["must keep"])
        self.assertEqual(context(self.ex, "south", 1, "shared")["memory"], [])

    def test_pause_during_preparation_rechecks_before_model_call(self):
        self.grant()
        self.emit()
        def prepare(*_):
            schedules.control(self.ex, self.ident, "pause")
            return self.fail
        state = schedules.supervise(self.ex, self.spec, self.ident, idle=1, factory=prepare)
        self.assertEqual((state["used"], state["jobs"]), (0, {"queued": 1}))
