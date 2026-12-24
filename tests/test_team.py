import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest

from handoff_ledger_mcp import Exchange, schedules, team
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.team_protocol import other


class Teams(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ex = Exchange(Path(tmp.name).resolve())
        self.models = dict(codex="one", antigravity="two")
        self.inputs = ("construct a result", 12, 100000, self.models)
        self.plan = dict(contract="combine both",
                         tasks=[dict(id=k, work="produce " + k, accept="has value") for k in "ab"],
                         claim=["a"], request="please take b")
        self.accept = dict(claim=["b"], request="please complete a", alternative="")

    def begin(self, **kw):
        self.ident = team.create(self.ex, *self.inputs, **kw)
        self.first = self.info()["board"]["proposer"]
        self.second = other(self.first)

    def info(self):
        return team.read(self.ex, self.ident)

    def submit(self, actor, answer):
        return team.submit(self.ex, self.ident, actor, self.info()["board"]["revision"], answer)

    def fake(self, packet, schema):
        phase = packet["phase"]
        if phase == "propose":
            return self.plan
        if phase == "negotiate":
            return self.accept
        if phase == "build":
            return dict(items=[dict(id=k, artifact="result for " + k, evidence="expected one")
                               for k in packet["required"]])
        return dict(reviews=[dict(id=k, quote="result for " + k, decision="accept", reason="sample matches")
                             for k in packet["required"]])

    def launch(self, fn):
        return team.run(self.ex, self.ident, *self.inputs, factory=lambda *_: fn)

    def test_parallel_claim_and_immutable_history(self):
        self.begin()
        barrier = threading.Barrier(2, timeout=4)
        def respond(p, schema):
            if p["phase"] == "build":
                barrier.wait()
            return self.fake(p, schema)
        result = self.launch(respond)
        self.assertEqual(result["board"]["phase"], "peer_reviewed")
        self.assertEqual(result["budget"]["used"], 6)
        self.assertEqual(result["board"]["ownership"], {"a": self.first, "b": self.second})
        self.assertEqual(len(team.read(self.ex, self.ident, revision=3)["past_answers"]), 2)
        self.assertEqual(self.launch(self.fail)["turns"], result["turns"])

    def test_dispute_repair_and_recheck_unchanged_component(self):
        self.begin()
        def respond(p, schema):
            answer = self.fake(p, schema)
            if p["phase"] == "review" and p["required"] == ["a"] and not p["board"]["reviews"]:
                answer["reviews"][0].update(decision="challenge", reason="case two fails")
            if p["phase"] == "build" and p["board"]["reviews"]:
                answer["items"][0]["artifact"] += " corrected"
            return answer
        state = self.launch(respond)["board"]
        self.assertEqual(state["phase"], "peer_reviewed")
        self.assertEqual(len(state["reviews"]), 4)
        self.assertEqual(state["work"]["a"]["version"], 2)
        self.assertEqual(state["work"]["b"]["version"], 1)
        changes = [r["digest"] for r in state["reviews"] if r["id"] == "a"]
        self.assertNotEqual(*changes)

    def test_competing_claims_require_explicit_agreement(self):
        self.begin(manual=True)
        self.submit(self.first, self.plan)
        self.submit(self.second, dict(self.accept, claim=["a"]))
        self.assertEqual(self.info()["board"]["phase"], "settle")
        self.submit(self.first, dict(agree=True, reason="can cover b"))
        self.assertEqual(self.info()["board"]["ownership"]["a"], self.second)

    def test_rejected_counteroffer_escalates(self):
        self.begin(manual=True)
        self.submit(self.first, self.plan)
        self.submit(self.second, dict(self.accept, alternative="new contract"))
        self.submit(self.first, dict(agree=False, reason="loses a requirement"))
        self.assertEqual(self.info()["board"]["phase"], "needs_operator")
        self.assertEqual(self.info()["budget"]["state"], "finished")

    def test_unauthorized_or_stale_submit(self):
        self.begin(manual=True)
        with self.assertRaises(ValueError):
            self.submit(self.second, self.plan)
        self.submit(self.first, self.plan)
        with self.assertRaises(ValueError):
            team.submit(self.ex, self.ident, self.first, 1, self.plan)
        self.submit(self.second, self.accept)
        with self.assertRaises(ValueError):
            self.submit(self.first, dict(items=[dict(id="b", artifact="wrong", evidence="fake")]))
        self.assertEqual(self.info()["budget"]["used"], 2)

    def test_one_claim_wins_across_connections(self):
        self.begin(manual=True)
        def claim(_):
            try:
                team.submit(Exchange(self.ex.project), self.ident, self.first, 1, self.plan)
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(claim, range(2))), 1)
        self.assertEqual(self.info()["budget"]["used"], 1)

    def test_forged_quote_cannot_approve(self):
        self.begin(manual=True)
        self.submit(self.first, self.plan)
        self.submit(self.second, self.accept)
        for actor in (self.first, self.second):
            self.submit(actor, self.fake(team.read(self.ex, self.ident, actor)["turn"], ""))
        with self.assertRaisesRegex(ValueError, "quote"):
            self.submit(self.first, dict(reviews=[dict(id="b", quote="made up", decision="accept", reason="ok")]))
        with self.assertRaises(ValueError):
            self.submit(self.first, dict(reviews=[dict(id="a", quote="result", decision="accept", reason="ok")]))

    def test_automated_turn_cannot_be_injected_or_rebound(self):
        self.begin()
        with self.assertRaises(ValueError):
            self.submit(self.first, self.plan)
        with self.assertRaises(ValueError):
            team.run(self.ex, self.ident, "changed", *self.inputs[1:], factory=self.fail)

    def test_automatic_budget_never_starts_half_round(self):
        self.inputs = (self.inputs[0], 3, *self.inputs[2:])
        self.begin()
        state = self.launch(self.fake)
        self.assertEqual((state["budget"]["state"], state["budget"]["used"]), ("budget", 2))

    def test_revoke_mid_flight(self):
        self.begin()
        def revoke(p, schema):
            schedules.control(self.ex, self.ident, "revoke")
            return self.plan
        with self.assertRaises(ValueError):
            self.launch(revoke)
        self.assertFalse(self.info()["board"]["tasks"])

    def test_pause_recover_staged_reply(self):
        self.begin()
        def pause(p, schema):
            schedules.control(self.ex, self.ident, "pause")
            return self.plan
        self.assertEqual(self.launch(pause)["turns"][0]["status"], "staged")
        schedules.control(self.ex, self.ident, "resume")
        self.assertEqual(self.launch(self.fake)["budget"]["used"], 6)

    def test_bound_mcp_capabilities(self):
        self.begin(manual=True)
        for actor in (None, self.first):
            server = build_server(self.ex, client=actor, home=self.ex.project/"local")
            tools = {t.name for t in asyncio.run(server.list_tools())}
            self.assertEqual("team_submit" in tools, actor is not None)
            self.assertIn("team_read", tools)
        asyncio.run(server.call_tool("team_submit", dict(run_id=self.ident, revision=1, answer=self.plan)))
        self.assertEqual(self.info()["board"]["phase"], "negotiate")

    def test_same_budget_cannot_be_consumed_twice_after_timeout(self):
        self.begin()
        def timeout(*_):
            raise TimeoutError()
        with self.assertRaises(TimeoutError):
            self.launch(timeout)
        state = self.launch(self.fail)
        self.assertEqual(state["budget"]["used"], 1)
        self.assertEqual(state["turns"][0]["status"], "uncertain")

    def test_timeout_only_accepts_completed_turn(self):
        from subprocess import TimeoutExpired
        from unittest.mock import patch
        from handoff_ledger_mcp import hosts
        data = b'{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}\n'
        with patch.object(hosts.subprocess, "run", side_effect=TimeoutExpired("codex", 1, output=data)):
            with self.assertRaisesRegex(ValueError, "timed out"):
                hosts._codex("codex", "one", self.ex.project, "task")
        data += b'{"type":"turn.completed"}\n'
        with patch.object(hosts.subprocess, "run", side_effect=TimeoutExpired("codex", 1, output=data)):
            self.assertEqual(hosts._codex("codex", "one", self.ex.project, "task"), "ok")

    def test_repeated_challenge_escalates_at_third_version(self):
        self.inputs = (self.inputs[0], 20, *self.inputs[2:])
        self.begin()
        def disagree(p, schema):
            reply = self.fake(p, schema)
            if p["phase"] == "review":
                reply["reviews"][0].update(decision="challenge", reason="still disputed")
            return reply
        state = self.launch(disagree)
        self.assertEqual(state["board"]["phase"], "needs_operator")
        self.assertEqual(state["board"]["work"]["a"]["version"], 3)

    def test_no_access_to_unpublished_round(self):
        self.begin(manual=True)
        self.submit(self.first, self.plan)
        self.submit(self.second, self.accept)
        self.submit(self.first, self.fake(team.read(self.ex, self.ident, self.first)["turn"], ""))
        self.assertEqual(self.info()["board"]["work"], {})
        with self.assertRaises(ValueError):
            team.read(self.ex, self.ident, revision=3)
