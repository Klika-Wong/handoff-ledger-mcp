"""Offline tests for shared task token budgets and `hl usage --run` on team runs (#28)."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp import Exchange, cli, schedules, team, token_budget
from handoff_ledger_mcp.token_budget import TeamReplyWithUsage


class TestTeamTokenBudget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ex = Exchange(self.root)
        self.models = dict(codex="gpt-sim", antigravity="gemini-sim")
        self.plan = dict(
            contract="combine both",
            tasks=[dict(id=k, work="produce " + k, accept="has value") for k in "ab"],
            claim=["a"],
            request="please take b",
        )
        self.accept = dict(claim=["b"], request="please complete a", alternative="")

    def _answer(self, packet):
        phase = packet["phase"]
        if phase == "propose":
            return self.plan
        if phase == "negotiate":
            return self.accept
        if phase == "build":
            return dict(
                items=[
                    dict(id=k, artifact="result for " + k, evidence="expected one")
                    for k in packet["required"]
                ]
            )
        return dict(
            reviews=[
                dict(id=k, quote="result for " + k, decision="accept", reason="sample matches")
                for k in packet["required"]
            ]
        )

    def test_stage1_and_stage2_atomic_whole_round_pause_operator_topup_and_resume(self):
        # Round 1 (propose, 1 peer): ~100 est_in + 200 reserve = ~300.
        # Round 2 (negotiate, 1 peer): ~150 est_in + 200 reserve = ~350.
        # Round 3 (build, 2 peers): ~2 * (200 + 200) = ~800.
        # Give tokens=700, reserve=200 so rounds 1-2 succeed (actual provider spend=200 each -> 400 spent,
        # 300 remaining) and round 3 (2 peers) pauses ATOMICALLY before dispatching EITHER peer!
        goal = "Build two modules with token budget"
        run_id = team.create(
            self.ex, goal, 12, 100000, self.models,
            tokens=700, token_output_reserve=200,
        )
        dispatched = []
        events = []

        def make_responder(_proj, host, _model):
            def respond(packet, _schema):
                dispatched.append((packet["board"]["revision"], host, packet["phase"]))
                return TeamReplyWithUsage(
                    answer=self._answer(packet),
                    usage={"input_tokens": 150, "output_tokens": 50},
                )
            return respond

        paused = team.run(
            self.ex, run_id, goal, 12, 100000, self.models,
            tokens=700, token_output_reserve=200,
            factory=make_responder, emit=events.append,
        )
        # Round 3 must pause atomically without starting a half-round!
        self.assertEqual(paused["budget"]["state"], "paused")
        self.assertIn("token allowance exceeded before team round 3", paused["budget"]["pause_reason"])
        self.assertEqual(len(dispatched), 2)
        self.assertEqual(paused["board"]["phase"], "build")
        self.assertEqual(paused["budget"]["token_spent"], 400)
        self.assertEqual(paused["budget"]["token_reserved"], 0)
        self.assertEqual(paused["budget"]["token_remaining"], 300)
        self.assertTrue(any(e.get("event") == "paused" for e in events))

        # Resume with mismatched token config must be refused.
        with self.assertRaisesRegex(ValueError, "operator inputs differ"):
            team.run(
                self.ex, run_id, goal, 12, 100000, self.models,
                tokens=900, token_output_reserve=200,
                factory=make_responder,
            )

        # Operator adds tokens via `hl control --action add-tokens` and resumes.
        ctrl_out = io.StringIO()
        with redirect_stdout(ctrl_out):
            rc = cli.main([
                "--project", str(self.root), "control",
                "--approval", run_id, "--action", "add-tokens", "--tokens", "2000",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(ctrl_out.getvalue())["token_limit"], 2700)

        schedules.control(self.ex, run_id, "resume")
        finished = team.run(
            self.ex, run_id, goal, 12, 100000, self.models,
            tokens=700, token_output_reserve=200,
            factory=make_responder,
        )
        self.assertEqual(finished["board"]["phase"], "peer_reviewed")
        self.assertEqual(finished["budget"]["used"], 6)
        self.assertEqual(finished["budget"]["token_spent"], 1200)
        self.assertEqual(finished["budget"]["token_reserved"], 0)
        self.assertEqual(finished["budget"]["token_remaining"], 1500)

    def test_stage3_hl_usage_run_separates_provider_and_estimates_and_retains_uncertain(self):
        goal = "Compare provider and estimate accounting"
        run_id = team.create(
            self.ex, goal, 12, 100000, self.models,
            tokens=5000, token_output_reserve=200,
        )

        def make_mixed(_proj, host, _model):
            def mixed_respond(packet, _schema):
                if host == "codex":
                    return TeamReplyWithUsage(
                        answer=self._answer(packet),
                        usage={"input_tokens": 300, "cached_input_tokens": 100, "output_tokens": 80},
                    )
                # Antigravity returns plain dict (no provider usage -> local estimate, null provider counters).
                return self._answer(packet)
            return mixed_respond

        finished = team.run(
            self.ex, run_id, goal, 12, 100000, self.models,
            tokens=5000, token_output_reserve=200,
            factory=make_mixed,
        )
        self.assertEqual(finished["board"]["phase"], "peer_reviewed")

        usage_out = io.StringIO()
        with redirect_stdout(usage_out):
            rc = cli.main(["--project", str(self.root), "usage", "--run", run_id])
        self.assertEqual(rc, 0)
        rep = json.loads(usage_out.getvalue())
        self.assertEqual(rep["scope"]["run"], run_id)
        self.assertEqual(rep["team"]["phase"], "peer_reviewed")
        self.assertEqual(rep["task_totals"]["dispatches"], 6)

        codex_p = rep["peers"]["codex"]["provider_reported"]
        self.assertEqual(codex_p["input_tokens"], 900)
        self.assertEqual(codex_p["cache_read_tokens"], 300)
        self.assertEqual(codex_p["non_cached_input_tokens"], 600)
        self.assertEqual(codex_p["output_tokens"], 240)
        self.assertEqual(codex_p["total_tokens"], 1140)
        self.assertFalse(codex_p["partial"])

        agy_p = rep["peers"]["antigravity"]["provider_reported"]
        self.assertIsNone(agy_p["input_tokens"])
        self.assertIsNone(agy_p["output_tokens"])
        self.assertIsNone(agy_p["total_tokens"])
        self.assertTrue(agy_p["partial"])
        self.assertGreater(rep["peers"]["antigravity"]["local_estimates"]["total_tokens"], 0)

        # Uncertain/timed-out team turn must keep reserved tokens charged and never auto-retry.
        run2 = team.create(
            self.ex, "Timeout test", 12, 100000, self.models,
            tokens=3000, token_output_reserve=250,
        )
        with self.assertRaises(TimeoutError):
            team.run(
                self.ex, run2, "Timeout test", 12, 100000, self.models,
                tokens=3000, token_output_reserve=250,
                factory=lambda *_: lambda *_: (_ for _ in ()).throw(TimeoutError("timeout")),
            )
        rep2 = token_budget.report(self.ex, run=run2)
        self.assertEqual(rep2["task_totals"]["uncertain"], 1)
        self.assertGreater(rep2["task_totals"]["uncertain_reserved_tokens"], 250)
        self.assertEqual(rep2["budget"]["token_spent"], rep2["task_totals"]["uncertain_reserved_tokens"])
        self.assertEqual(rep2["budget"]["token_reserved"], 0)

    def test_manual_mode_rejects_tokens_and_launches_no_hosts(self):
        with self.assertRaisesRegex(ValueError, "automatic team runs"):
            team.create(self.ex, "Manual test", 6, 100000, self.models, manual=True, tokens=1000)

        manual_id = team.create(self.ex, "Manual test", 6, 100000, self.models, manual=True)
        rep = token_budget.report(self.ex, run=manual_id)
        self.assertTrue(rep["team"]["manual"])
        self.assertEqual(rep["task_totals"]["dispatches"], 0)


if __name__ == "__main__":
    unittest.main()
