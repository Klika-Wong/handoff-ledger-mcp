"""Offline tests for per-task token accounting and shared token budgets (#15)."""
from __future__ import annotations

import asyncio
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, cli, schedules, token_budget
from handoff_ledger_mcp.peers import Listener, presence
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.token_budget import ReplyWithUsage


def _route(topic="north", host="codex", limit=3):
    return dict(
        topic=topic,
        host=host,
        model="local-sim",
        brief="review update",
        limit=limit,
        follow_up=False,
        context="head",
    )


def _plan(*routes, calls=6, chars=200000, parallel=2, tokens=None, token_output_reserve=None):
    spec = dict(calls=calls, chars=chars, parallel=parallel, ttl=120, routes=list(routes))
    if tokens is not None:
        spec["tokens"] = tokens
    if token_output_reserve is not None:
        spec["token_output_reserve"] = token_output_reserve
    return spec


def _crash_after_stage(ex, spec, ident, idle):
    with ex.connect() as db:
        staged = db.execute("SELECT 1 FROM peer_deliveries WHERE status='staged'").fetchone()
    if not staged:
        original = Listener._stage

        def interrupt(worker, revision, reply, *, usage=None):
            original(worker, revision, reply, usage=usage)
            os._exit(73)

        with patch.object(Listener, "_stage", interrupt):
            schedules.supervise(
                ex,
                spec,
                ident,
                factory=lambda *_: lambda _: ReplyWithUsage(
                    summary="saved once",
                    usage={"input_tokens": 110, "output_tokens": 40},
                ),
                idle=idle,
                lease=5,
            )
    else:
        def forbidden(*_):
            raise AssertionError("repeated provider call after restart")

        schedules.supervise(ex, spec, ident, factory=forbidden, idle=idle, lease=5)


class TestTokenBudget(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ex = Exchange(Path(tmp.name).resolve())

    def emit(self, topic="north", revision=0, body="ready"):
        return self.ex.task_handoff(topic, body, revision, "tester", [])

    def test_per_peer_and_task_totals_separate_provider_estimates_zero_and_unknown(self):
        spec = _plan(_route("north", "codex"), _route("south", "antigravity"), tokens=5000)
        approval = schedules.authorize(self.ex, spec)
        self.emit("north", 0, "first task item")
        self.emit("south", 0, "second task item")

        def respond(packet):
            if packet["agent"] == "codex":
                # Actual zero provider counters (must be reported as 0, never unknown/null).
                return ReplyWithUsage(
                    summary="zero-count response",
                    usage={"input_tokens": 0, "output_tokens": 0},
                )
            # Missing provider metrics (must remain null/unknown, distinct from 0).
            return ReplyWithUsage(summary="estimated-only response", usage=None)

        state = schedules.supervise(self.ex, spec, approval, idle=1, factory=lambda *_: respond)
        self.assertEqual(state["jobs"], {"done": 2})

        rep = token_budget.report(self.ex, approval=approval)
        self.assertEqual(rep["estimator"], token_budget.ESTIMATOR)
        self.assertIn("not exact provider billing", rep["billing_disclaimer"])
        self.assertTrue(any("Independent host calls" in line for line in rep["observability_limits"]))

        codex = rep["peers"]["codex"]
        self.assertEqual(codex["provider_reported"]["input_tokens"], 0)
        self.assertEqual(codex["provider_reported"]["output_tokens"], 0)
        self.assertEqual(codex["provider_reported"]["total_tokens"], 0)
        self.assertEqual(codex["provider_reported"]["unknown_input_dispatches"], 0)
        self.assertFalse(codex["provider_reported"]["partial"])
        self.assertGreater(codex["local_estimates"]["input_tokens"], 0)

        agy = rep["peers"]["antigravity"]
        self.assertIsNone(agy["provider_reported"]["input_tokens"])
        self.assertIsNone(agy["provider_reported"]["output_tokens"])
        self.assertIsNone(agy["provider_reported"]["total_tokens"])
        self.assertEqual(agy["provider_reported"]["unknown_input_dispatches"], 1)
        self.assertEqual(agy["provider_reported"]["unknown_output_dispatches"], 1)
        self.assertTrue(agy["provider_reported"]["partial"])
        self.assertEqual(agy["local_estimates"]["estimator"], token_budget.ESTIMATOR)
        self.assertEqual(agy["local_estimates"]["estimated_only_dispatches"], 1)
        self.assertGreater(agy["local_estimates"]["total_tokens"], 0)

        totals = rep["task_totals"]
        self.assertEqual(totals["dispatches"], 2)
        self.assertEqual(totals["provider_reported"]["input_tokens"], 0)
        self.assertEqual(totals["provider_reported"]["output_tokens"], 0)
        self.assertEqual(totals["provider_reported"]["unknown_input_dispatches"], 1)
        self.assertTrue(totals["provider_reported"]["partial"])
        self.assertEqual(
            totals["local_estimates"]["total_tokens"],
            codex["local_estimates"]["total_tokens"] + agy["local_estimates"]["total_tokens"],
        )

    def test_cached_tokens_never_double_counted_and_invalid_usage_rejected(self):
        spec = _plan(_route("north", "codex"), _route("south", "antigravity"), tokens=10000)
        approval = schedules.authorize(self.ex, spec)
        self.emit("north", 0, "openai style cache")
        self.emit("south", 0, "anthropic style cache")

        def respond(packet):
            if packet["agent"] == "codex":
                # OpenAI/Codex style: cached_input_tokens is already part of input_tokens.
                return ReplyWithUsage(
                    summary="codex reply",
                    usage={"input_tokens": 1000, "cached_input_tokens": 600, "output_tokens": 200},
                )
            # Anthropic style: cache_read_tokens and cache_write_tokens are disjoint from input_tokens.
            return ReplyWithUsage(
                summary="antigravity reply",
                usage={
                    "input_tokens": 400,
                    "cache_read_tokens": 600,
                    "cache_write_tokens": 100,
                    "output_tokens": 200,
                    "cached_included_in_input": False,
                },
            )

        state = schedules.supervise(self.ex, spec, approval, idle=1, factory=lambda *_: respond)
        self.assertEqual(state["jobs"], {"done": 2})
        # 1200 (NOT 1800!) + 1300 = 2500
        self.assertEqual(state["token_spent"], 2500)
        self.assertEqual(state["token_reserved"], 0)
        self.assertEqual(state["token_remaining"], 7500)

        rep = token_budget.report(self.ex, approval=approval)
        codex_p = rep["peers"]["codex"]["provider_reported"]
        self.assertEqual(codex_p["input_tokens"], 1000)
        self.assertEqual(codex_p["non_cached_input_tokens"], 400)
        self.assertEqual(codex_p["cache_read_tokens"], 600)
        self.assertEqual(codex_p["total_tokens"], 1200)

        agy_p = rep["peers"]["antigravity"]["provider_reported"]
        self.assertEqual(agy_p["input_tokens"], 400)
        self.assertEqual(agy_p["non_cached_input_tokens"], 400)
        self.assertEqual(agy_p["cache_read_tokens"], 600)
        self.assertEqual(agy_p["cache_write_tokens"], 100)
        self.assertEqual(agy_p["total_tokens"], 1300)

        self.assertEqual(rep["task_totals"]["provider_reported"]["total_tokens"], 2500)

        for bad in (
            {"input_tokens": 500, "cached_input_tokens": 600, "output_tokens": 10},
            {"input_tokens": -1},
            {"input_tokens": True},
            {"unknown_field": 1},
            {"cache_read_tokens": 10, "cached_input_tokens": 20},
        ):
            with self.assertRaises(ValueError):
                token_budget.normalize_usage(bad)

    def test_concurrent_dispatches_shared_limit_pauses_and_operator_increases(self):
        # Each dispatch reserves ~40 input + 250 output_reserve = ~290 tokens.
        # A 450-token limit allows exactly ONE concurrent dispatch and must pause the second.
        spec = _plan(
            _route("north", "codex"),
            _route("south", "antigravity"),
            parallel=2,
            tokens=450,
            token_output_reserve=250,
        )
        approval = schedules.authorize(self.ex, spec)
        self.emit("north", 0, "concurrent check north")
        self.emit("south", 0, "concurrent check south")

        called = []
        lock = threading.Lock()
        events = []

        def slow_peer(packet):
            with lock:
                called.append((packet["task_id"], packet["agent"]))
            time.sleep(0.15)
            return ReplyWithUsage(
                summary=f"ack {packet['task_id']}",
                usage={"input_tokens": 120, "output_tokens": 80},
            )

        paused = schedules.supervise(
            self.ex, spec, approval, idle=1, factory=lambda *_: slow_peer, emit=events.append
        )
        self.assertEqual(len(called), 1)
        self.assertEqual(paused["state"], "paused")
        self.assertIn("token allowance exceeded before dispatch", paused["pause_reason"])
        self.assertEqual(paused["token_spent"], 200)
        self.assertEqual(paused["token_reserved"], 0)
        self.assertEqual(paused["token_remaining"], 250)
        self.assertEqual(paused["jobs"].get("queued"), 1)
        self.assertTrue(any(e.get("event") == "paused" for e in events))

        # Operator increases allowance and resumes; staged work commits without re-calling,
        # and the queued peer runs cleanly.
        topped = schedules.increase_tokens(self.ex, approval, 600)
        self.assertEqual(topped["token_limit"], 1050)
        self.assertEqual(topped["state"], "paused")

        resumed_meta = schedules.control(self.ex, approval, "resume")
        self.assertEqual(resumed_meta["state"], "active")
        self.assertIsNone(resumed_meta["pause_reason"])

        finished = schedules.supervise(self.ex, spec, approval, idle=1, factory=lambda *_: slow_peer)
        self.assertEqual(len(called), 2)
        self.assertEqual(finished["jobs"], {"done": 2})
        self.assertEqual(finished["token_spent"], 400)
        self.assertEqual(finished["token_remaining"], 650)

    def test_equal_cache_aliases_do_not_change_included_input_accounting(self):
        spec = _plan(_route(), tokens=5000)
        approval = schedules.authorize(self.ex, spec)
        with Listener(self.ex, "north", "codex", "local-sim", plan=approval) as worker:
            self.emit()
            worker.step(lambda _: ReplyWithUsage("cached answer", {
                "input_tokens": 1000, "output_tokens": 200,
                "cached_input_tokens": 600, "cache_read_tokens": 600,
            }))
        report = token_budget.report(self.ex, approval=approval)
        provider = report["task_totals"]["provider_reported"]
        self.assertEqual(provider["total_tokens"], 1200)
        self.assertEqual(provider["non_cached_input_tokens"], 400)
        self.assertEqual(report["budget"]["token_spent"], 1200)

    def test_partial_cache_counters_are_not_discarded_or_undercounted(self):
        cases = (
            # Disjoint cache counters are still measured usage without input/output.
            ({"cache_read_tokens": 600, "cache_write_tokens": 100}, 700),
            # Included cache usage is a lower bound for an unreported input total.
            ({"cached_input_tokens": 600, "output_tokens": 20}, 620),
        )
        for index, (usage, minimum) in enumerate(cases):
            with self.subTest(usage=usage):
                topic = f"cache-{index}"
                spec = _plan(_route(topic), tokens=5000)
                approval = schedules.authorize(self.ex, spec)
                with Listener(self.ex, topic, "codex", "local-sim", plan=approval) as worker:
                    self.emit(topic)
                    worker.step(lambda _: ReplyWithUsage("ok", usage))
                report = token_budget.report(self.ex, approval=approval)
                self.assertGreaterEqual(report["budget"]["token_spent"], minimum)
                self.assertIsNone(report["task_totals"]["provider_reported"]["total_tokens"])
                with self.ex.connect() as db:
                    source = db.execute(
                        "SELECT reconciliation_source FROM token_usage WHERE plan=?", (approval,)
                    ).fetchone()[0]
                self.assertEqual(source, "partial_estimate")

    def test_expired_listener_exit_does_not_settle_successor_reservation(self):
        spec = _plan(_route(), tokens=5000)
        approval = schedules.authorize(self.ex, spec)
        with Listener(self.ex, "north", "codex", "local-sim", plan=approval) as old:
            self.emit()
            with self.ex.connect() as db:
                db.execute("UPDATE peer_listeners SET expires=0 WHERE owner=?", (old.owner,))
            with Listener(self.ex, "north", "codex", "local-sim", plan=approval) as successor:
                def respond(_):
                    before = schedules.control(self.ex, approval)
                    self.assertGreater(before["token_reserved"], 0)
                    # The expired process finally unwinds after its replacement dispatched.
                    old.__exit__(None, None, None)
                    after = schedules.control(self.ex, approval)
                    self.assertEqual(after["token_reserved"], before["token_reserved"])
                    self.assertEqual(after["token_spent"], 0)
                    return ReplyWithUsage("successor answer", {
                        "input_tokens": 10, "output_tokens": 20,
                    })

                successor.step(respond)
        report = token_budget.report(self.ex, approval=approval)
        self.assertEqual(report["budget"]["token_spent"], 30)
        self.assertEqual(report["budget"]["token_reserved"], 0)
        self.assertEqual(report["task_totals"]["uncertain"], 0)
        self.assertEqual(report["task_totals"]["reconciled"], 1)

    def test_in_flight_accounting_is_consistent_without_a_token_limit(self):
        spec = _plan(_route())
        approval = schedules.authorize(self.ex, spec)
        with Listener(self.ex, "north", "codex", "local-sim", plan=approval) as worker:
            self.emit()

            def respond(_):
                report = token_budget.report(self.ex, approval=approval)
                reserved = report["task_totals"]["budget_reserved_tokens"]
                self.assertGreater(reserved, 0)
                self.assertEqual(report["budget"]["token_reserved"], reserved)
                self.assertIsNone(report["budget"]["token_remaining"])
                return ReplyWithUsage("done", {"input_tokens": 10, "output_tokens": 5})

            worker.step(respond)
        report = token_budget.report(self.ex, approval=approval)
        self.assertEqual(report["budget"]["token_spent"], 15)
        self.assertEqual(report["budget"]["token_reserved"], 0)

    def test_unknown_output_does_not_become_zero_in_local_estimated_total(self):
        spec = _plan(_route(), tokens=5000)
        approval = schedules.authorize(self.ex, spec)
        with Listener(self.ex, "north", "codex", "local-sim", plan=approval) as worker:
            self.emit()

            def respond(_):
                estimates = token_budget.report(self.ex, approval=approval)["task_totals"]["local_estimates"]
                self.assertIsNone(estimates["output_tokens"])
                self.assertIsNone(estimates["total_tokens"])
                self.assertTrue(estimates["partial"])
                self.assertEqual(estimates["unknown_output_dispatches"], 1)
                raise TimeoutError("synthetic unknown outcome")

            with self.assertRaises(TimeoutError):
                worker.step(respond)
        estimates = token_budget.report(self.ex, approval=approval)["task_totals"]["local_estimates"]
        self.assertIsNone(estimates["total_tokens"])
        self.assertTrue(estimates["partial"])
        self.assertEqual(estimates["unknown_output_dispatches"], 1)

    def test_report_reads_usage_and_budget_from_one_snapshot(self):
        # WAL permits a completion between the report's two SELECTs.
        with self.ex.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
        spec = _plan(_route(), tokens=5000)
        approval = schedules.authorize(self.ex, spec)
        with Listener(self.ex, "north", "codex", "local-sim", plan=approval) as worker:
            self.emit()

            def respond(_):
                original = schedules.details

                def complete_between_reads(db, ident):
                    self.assertTrue(token_budget.reconcile_dispatch(
                        self.ex, approval, "north", "codex", 1,
                        reply_text="done", raw_usage={"input_tokens": 10, "output_tokens": 5},
                    ))
                    return original(db, ident)

                with patch.object(schedules, "details", side_effect=complete_between_reads):
                    report = token_budget.report(self.ex, approval=approval)
                self.assertEqual(report["task_totals"]["in_flight"], 1)
                self.assertEqual(
                    report["budget"]["token_reserved"],
                    report["task_totals"]["budget_reserved_tokens"],
                )
                self.assertEqual(
                    report["budget"]["token_spent"],
                    report["task_totals"]["budget_charged_tokens"],
                )
                return ReplyWithUsage("done", {"input_tokens": 10, "output_tokens": 5})

            worker.step(respond)
        report = token_budget.report(self.ex, approval=approval)
        self.assertEqual(report["budget"]["token_spent"], 15)
        self.assertEqual(report["task_totals"]["budget_charged_tokens"], 15)
        self.assertEqual(report["budget"]["token_reserved"], 0)

    def test_duplicate_replies_and_crash_restart_reconcile_once(self):
        spec = _plan(_route("north", "codex", limit=1), calls=1, tokens=1000, token_output_reserve=200)
        approval = schedules.authorize(self.ex, spec)
        self.emit("north", 0, "crash recovery test")

        result = schedules.guard(
            self.ex, spec, approval, idle=2, child=_crash_after_stage, restarts=1
        )
        self.assertEqual((result["restarts"], result["used"], result["jobs"]), (1, 1, {"done": 1}))
        self.assertEqual(result["token_spent"], 150)
        self.assertEqual(result["token_reserved"], 0)
        self.assertEqual(result["token_remaining"], 850)

        # Duplicate reply reconciliation for the same dispatch must be ignored.
        reapplied = token_budget.reconcile_dispatch(
            self.ex,
            approval,
            "north",
            "codex",
            1,
            reply_text="saved once",
            raw_usage={"input_tokens": 999, "output_tokens": 999},
        )
        self.assertFalse(reapplied)
        after_dup = schedules.control(self.ex, approval)
        self.assertEqual(after_dup["token_spent"], 150)
        self.assertEqual(after_dup["token_remaining"], 850)

    def test_unknown_outcome_timeout_and_revoke_never_restore_budget(self):
        spec = _plan(_route("north", "codex", limit=2), calls=2, tokens=1000, token_output_reserve=300)
        approval = schedules.authorize(self.ex, spec)
        self.emit("north", 0, "will timeout")

        def fail_timeout(_packet):
            raise TimeoutError("simulated timeout")

        after_timeout = schedules.supervise(
            self.ex, spec, approval, idle=1, factory=lambda *_: fail_timeout
        )
        self.assertEqual(after_timeout["jobs"], {"uncertain": 1})
        self.assertGreater(after_timeout["token_spent"], 300)
        self.assertEqual(after_timeout["token_reserved"], 0)
        self.assertEqual(
            after_timeout["token_remaining"],
            1000 - after_timeout["token_spent"],
        )

        # Duplicate reconcile after uncertain must NOT restore or alter the charged reservation.
        self.assertFalse(
            token_budget.reconcile_dispatch(
                self.ex,
                approval,
                "north",
                "codex",
                1,
                reply_text="late",
                raw_usage={"input_tokens": 1, "output_tokens": 1},
            )
        )
        rep = token_budget.report(self.ex, approval=approval)
        self.assertEqual(rep["task_totals"]["uncertain"], 1)
        self.assertEqual(rep["task_totals"]["uncertain_reserved_tokens"], after_timeout["token_spent"])
        self.assertIsNone(rep["task_totals"]["provider_reported"]["total_tokens"])

        # Mid-flight revoke also locks reserved tokens and blocks future top-ups.
        spec2 = _plan(_route("south", "antigravity", limit=2), calls=2, tokens=1000, token_output_reserve=300)
        approval2 = schedules.authorize(self.ex, spec2)
        self.emit("south", 0, "will revoke")

        def revoke_in_flight(_packet):
            schedules.control(self.ex, approval2, "revoke")
            return ReplyWithUsage(summary="late", usage={"input_tokens": 5, "output_tokens": 5})

        after_revoke = schedules.supervise(
            self.ex, spec2, approval2, idle=1, factory=lambda *_: revoke_in_flight
        )
        self.assertEqual(after_revoke["state"], "revoked")
        self.assertGreater(after_revoke["token_spent"], 300)
        self.assertEqual(after_revoke["token_reserved"], 0)
        with self.assertRaises(ValueError):
            schedules.increase_tokens(self.ex, approval2, 500)

    def test_existing_call_char_and_revocation_controls_remain_effective(self):
        # Call cap fires even when token budget is huge.
        spec_calls = _plan(_route("north", "codex"), _route("south", "antigravity"), calls=1, tokens=500000)
        app_calls = schedules.authorize(self.ex, spec_calls)
        self.emit("north", 0, "a")
        self.emit("south", 0, "b")
        res_calls = schedules.supervise(
            self.ex, spec_calls, app_calls, idle=1, factory=lambda *_: lambda _: "ok"
        )
        self.assertEqual((res_calls["used"], res_calls["jobs"]), (1, {"done": 1, "budget": 1}))

        # Char cap fires before model invocation even when token budget is huge.
        spec_chars = _plan(_route("east", "codex"), chars=10, tokens=500000)
        app_chars = schedules.authorize(self.ex, spec_chars)
        self.emit("east", 0, "longer than ten chars")
        res_chars = schedules.supervise(
            self.ex, spec_chars, app_chars, idle=1, factory=lambda *_: self.fail
        )
        self.assertEqual((res_chars["used"], res_chars["jobs"]), (0, {"budget": 1}))

    def test_only_operator_can_increase_allowance_and_cli_works(self):
        spec = _plan(_route("north", "codex"), tokens=500, token_output_reserve=200)
        approval = schedules.authorize(self.ex, spec)
        self.emit("north", 0, "check mcp boundary")

        # MCP server must not expose any tool that alters approvals or token limits.
        server = build_server(self.ex, client="codex", home=self.ex.project / "local")
        tool_names = {t.name for t in asyncio.run(server.list_tools())}
        for forbidden in ("control", "authorize", "increase_tokens", "add_tokens", "token_budget"):
            self.assertNotIn(forbidden, tool_names)

        # Presence exposes safe read-only token headroom without approval ID or operator brief.
        pres = presence(self.ex)
        self.assertEqual(pres["subscriptions"][0]["token_limit"], 500)
        self.assertEqual(pres["subscriptions"][0]["remaining_tokens"], 500)
        self.assertNotIn(approval, str(pres))
        self.assertNotIn("review update", str(pres))

        # Operator CLI can add tokens and print usage report.
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(
                ["--project", str(self.ex.project), "control", "--approval", approval,
                 "--action", "add-tokens", "--tokens", "250"]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["token_limit"], 750)
        self.assertEqual(schedules.control(self.ex, approval)["token_limit"], 750)

        usage_out = io.StringIO()
        with redirect_stdout(usage_out):
            rc_usage = cli.main(
                ["--project", str(self.ex.project), "usage", "--approval", approval]
            )
        self.assertEqual(rc_usage, 0)
        usage_json = json.loads(usage_out.getvalue())
        self.assertEqual(usage_json["budget"]["token_limit"], 750)
        self.assertEqual(usage_json["estimator"], token_budget.ESTIMATOR)

    def test_token_budget_demo_runs_offline(self):
        repo = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=str(repo / "src"))
        proc = subprocess.run(
            [sys.executable, str(repo / "examples" / "token_budget_demo.py")],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["round_one_remaining_tokens"], 280)
        self.assertFalse(data["duplicate_reply_applied"])
        self.assertEqual(len(data["concurrent_step"]["invoked_hosts"]), 1)
        self.assertEqual(data["concurrent_step"]["state"], "paused")
        self.assertIn("token allowance exceeded", data["concurrent_step"]["pause_reason"])
        self.assertTrue(data["uncertain_outcome"]["budget_not_restored"])
        self.assertEqual(data["usage_report"]["estimator"], token_budget.ESTIMATOR)


if __name__ == "__main__":
    unittest.main()
