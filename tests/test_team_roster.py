import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, redirect_stdout
from copy import deepcopy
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

from handoff_ledger_mcp import Exchange, schedules, team, team_protocol as protocol
from handoff_ledger_mcp.cli import main
from handoff_ledger_mcp.server import build_server


ROSTER = [dict(id=p, host="codex", model="model-" + p) for p in ("alpha", "beta", "gamma")]


@contextmanager
def stdio_peer(project, actor, host="codex"):
    """A real CLI/stdio connection, with synthetic tool arguments and no model host."""
    process = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "handoff_ledger_mcp", "--project", str(project),
         "--home", str(project / "home"), "serve", "--agent", host,
         *(["--team-peer", actor] if actor is not None else [])],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=dict(os.environ, PYTHONUTF8="1"))
    timer = threading.Timer(60, process.kill)
    timer.start()
    sequence = 0
    def rpc(method, params):
        nonlocal sequence
        sequence += 1
        process.stdin.write(json.dumps(dict(jsonrpc="2.0", id=sequence, method=method, params=params)) + "\n")
        process.stdin.flush()
        while True:
            line = process.stdout.readline()
            if not line:
                raise AssertionError("MCP process returned no response")
            frame = json.loads(line)
            if frame.get("id") == sequence:
                if "error" in frame:
                    raise AssertionError(frame["error"])
                return frame["result"]
    def call(name, **arguments):
        result = rpc("tools/call", dict(name=name, arguments=arguments))
        if result.get("isError"):
            raise AssertionError(result)
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])
    try:
        rpc("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                               clientInfo=dict(name="roster-regression", version="1")))
        process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}\n')
        process.stdin.flush()
        yield call
    finally:
        try:
            process.stdin.close()
            process.wait(timeout=10)
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
            process.stderr.close()


def reply(packet, _schema=""):
    phase, actor = packet["phase"], packet["you"]
    peers = packet["board"]["roster"]
    if phase == "propose":
        return dict(contract="Concatenate each peer's literal ID in roster order.",
                    tasks=[dict(id=p["id"], work="Produce " + p["id"], accept="Exact peer ID")
                           for p in peers],
                    claim=[actor], request="Each peer claims the task named after its ID.")
    if phase == "claim":
        return dict(claim=[actor], request="Follow the contract.", alternative="")
    if phase == "build":
        return dict(items=[dict(id=k, artifact=k, evidence="Expected exact string: " + k)
                           for k in packet["required"]])
    return dict(reviews=[dict(id=k, quote=k, decision="accept", reason="Exact expected string.")
                        for k in packet["required"]])


class RosterTeams(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ex = Exchange(Path(tmp.name).resolve())
        self.inputs = ("Produce three independent strings.", 30, 500000)
        self.roster = deepcopy(ROSTER)

    def begin(self, manual=False):
        self.ident = team.create(self.ex, *self.inputs, manual=manual, roster=self.roster)
        return self.info()

    def info(self):
        return team.read(self.ex, self.ident)

    def launch(self, respond=reply, factory=None):
        return team.run(self.ex, self.ident, *self.inputs, roster=self.roster,
                        factory=factory or (lambda *_: respond))

    def submit(self, actor, answer=None):
        info = team.read(self.ex, self.ident, actor)
        return team.submit(self.ex, self.ident, actor, info["board"]["revision"],
                           reply(info["turn"]) if answer is None else answer)

    def round(self):
        for actor in self.info()["pending"]:
            self.submit(actor)

    def test_three_and_six_peers_join_claim_build_and_independently_review(self):
        for size in (2, 3, 6):
            with self.subTest(size=size):
                self.roster = [dict(id="peer" + str(i), host="codex", model="one") for i in range(size)]
                self.begin()
                barrier = threading.Barrier(size, timeout=10)
                def parallel(packet, schema):
                    if packet["phase"] == "build":
                        barrier.wait()
                    return reply(packet, schema)
                info = self.launch(parallel)
                board = info["board"]
                self.assertEqual(board["phase"], "peer_reviewed")
                self.assertEqual(info["budget"]["used"], 3 * size)
                self.assertEqual(len(board["membership"]), size)
                self.assertEqual(board["ownership"], {p["id"]: p["id"] for p in self.roster})
                self.assertEqual(len(board["reviews"]), size)
                for review in board["reviews"]:
                    work = board["work"][review["id"]]
                    self.assertNotEqual(review["reviewer"], work["author"])
                    self.assertEqual((review["version"], review["digest"]), (work["version"], work["digest"]))

    def test_roster_validation_and_no_approval_on_invalid_inputs(self):
        bad = [[], self.roster[:1], self.roster * 3, [self.roster[0]] * 2,
               [dict(self.roster[0], id="Upper"), self.roster[1]],
               [dict(self.roster[0], host="opencode"), self.roster[1]],
               [dict(self.roster[0], model="provider/model"), self.roster[1]],
               [dict(self.roster[0], model=None), self.roster[1]],
               [dict(self.roster[0], extra="ignored"), self.roster[1]]]
        for roster in bad:
            with self.subTest(roster=roster), self.assertRaises(ValueError):
                team.create(self.ex, *self.inputs, roster=roster)
        self.assertEqual(team.recent(self.ex), [])

    def test_frozen_configuration_rejects_reordering_addition_and_host_or_model_change(self):
        self.begin()
        original = deepcopy(self.roster)
        variants = [self.roster[::-1], self.roster[:2],
                    [dict(self.roster[0], model="changed"), *self.roster[1:]],
                    [dict(self.roster[0], host="antigravity"), *self.roster[1:]],
                    self.roster + [dict(id="delta", host="codex", model="one")]]
        for variant in variants:
            with self.subTest(variant=variant), self.assertRaisesRegex(ValueError, "differ"):
                team.run(self.ex, self.ident, *self.inputs, roster=variant,
                         factory=lambda *_: self.fail("host must not start"))
        self.assertEqual(self.info()["board"]["roster"], original)
        self.assertEqual(self.info()["budget"]["used"], 0)

    def test_factory_receives_explicit_hosts_and_models_not_peer_ids(self):
        self.roster[1]["host"] = "antigravity"
        self.begin()
        endpoints = []
        def factory(_project, host, model):
            endpoints.append((host, model))
            return reply
        self.launch(factory=factory)
        self.assertCountEqual(endpoints, [(p["host"], p["model"]) for p in self.roster])

    def test_conflicting_claims_escalate_without_partial_assignment(self):
        self.begin(manual=True)
        self.round()
        actors = self.info()["pending"]
        barrier = threading.Barrier(2, timeout=10)
        def claim(actor):
            barrier.wait()
            return team.submit(Exchange(self.ex.project), self.ident, actor, 2,
                               dict(claim=[actors[0]], request="I claim this.", alternative=""))
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(claim, actors))
        state = self.info()
        self.assertEqual(state["board"]["escalation"]["code"], "conflicting_claims")
        self.assertEqual(state["board"]["phase"], "needs_operator")
        self.assertEqual(state["board"]["ownership"], {})
        self.assertEqual(state["budget"]["used"], 3)
        self.assertEqual(len(team.read(self.ex, self.ident, revision=2)["past_answers"]), 2)

    def test_unclaimed_tasks_and_contract_disputes_escalate(self):
        for kind in ("gap", "alternative"):
            with self.subTest(kind=kind):
                self.begin(manual=True)
                proposer = self.info()["board"]["proposer"]
                proposal = reply(team.read(self.ex, self.ident, proposer)["turn"])
                if kind == "gap":
                    proposal["tasks"].append(dict(id="extra", work="Produce extra", accept="Exact extra"))
                self.submit(proposer, proposal)
                for actor in self.info()["pending"]:
                    self.submit(actor, dict(claim=[actor], request="Discuss contract.",
                                            alternative="Replacement contract." if kind == "alternative" else ""))
                self.assertEqual(self.info()["board"]["escalation"]["code"],
                                 "unclaimed_tasks" if kind == "gap" else "contract_dispute")

    def test_concurrent_same_peer_submission_has_one_winner_and_one_charge(self):
        self.begin(manual=True)
        actor = self.info()["board"]["proposer"]
        answer = reply(team.read(self.ex, self.ident, actor)["turn"])
        barrier = threading.Barrier(3, timeout=10)
        def submit(_):
            ex = Exchange(self.ex.project)
            barrier.wait()
            try:
                team.submit(ex, self.ident, actor, 1, answer)
                return 1
            except ValueError:
                return 0
        with ThreadPoolExecutor(3) as pool:
            self.assertEqual(sum(pool.map(submit, range(3))), 1)
        self.assertEqual(self.info()["budget"]["used"], 1)
        self.assertEqual(len(self.info()["turns"]), 1)

    def test_two_automatic_runners_never_duplicate_a_call(self):
        self.begin()
        barrier = threading.Barrier(2, timeout=10)
        proposer = self.info()["board"]["proposer"]
        model = next(p["model"] for p in self.roster if p["id"] == proposer)
        calls = []
        lock = threading.Lock()
        def factory(_project, _host, requested):
            if requested == model:
                barrier.wait()
            def respond(packet, schema):
                with lock:
                    calls.append((packet["board"]["revision"], packet["you"]))
                return reply(packet, schema)
            return respond
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: self.launch(factory=factory), range(2)))
        self.assertEqual(len(calls), len(set(calls)))
        self.assertEqual(self.info()["board"]["phase"], "peer_reviewed")
        self.assertEqual(self.info()["budget"]["used"], 9)

    def test_stale_initialization_failure_cannot_halt_another_runner(self):
        for waitpoint in ("same_revision_running", "new_revision_running", "new_revision_unreserved"):
            with self.subTest(waitpoint=waitpoint):
                self.begin()
                proposer = self.info()["board"]["proposer"]
                proposer_model = next(p["model"] for p in self.roster if p["id"] == proposer)
                stale_started, fail_stale, release_owner = (threading.Event() for _ in range(3))
                phase = "propose" if waitpoint == "same_revision_running" else "claim"
                ready = threading.Barrier(3 if waitpoint == "new_revision_running" else 2, timeout=15)
                initialized_claim = False

                def stale_factory(*_):
                    stale_started.set()
                    if not fail_stale.wait(15):
                        raise AssertionError("test did not release stale initialization")
                    raise ValueError("stale initialization failed")

                def owner_reply(packet, schema):
                    if waitpoint != "new_revision_unreserved" and packet["phase"] == phase:
                        ready.wait()
                        if not release_owner.wait(15):
                            raise AssertionError("test did not release current owner")
                    return reply(packet, schema)

                def owner_factory(_project, _host, model):
                    nonlocal initialized_claim
                    if waitpoint == "new_revision_unreserved" and model != proposer_model and not initialized_claim:
                        initialized_claim = True
                        ready.wait()
                        if not release_owner.wait(15):
                            raise AssertionError("test did not release newer initialization")
                    return owner_reply

                with ThreadPoolExecutor(2) as pool:
                    stale = pool.submit(self.launch, factory=stale_factory)
                    owner = None
                    try:
                        self.assertTrue(stale_started.wait(15))
                        owner = pool.submit(self.launch, factory=owner_factory)
                        ready.wait()
                        fail_stale.set()
                        with self.assertRaisesRegex(ValueError, "stale initialization failed"):
                            stale.result(timeout=15)
                        current = self.info()
                    finally:
                        fail_stale.set()
                        release_owner.set()
                    try:
                        finished = owner.result(timeout=30)
                    except ValueError as exc:
                        finished = dict(error=str(exc))
                revision = 1 if phase == "propose" else 2
                statuses = [t["status"] for t in current["turns"] if t["revision"] == revision]
                expected = [] if waitpoint == "new_revision_unreserved" else ["running"] * revision
                self.assertEqual((current["board"]["revision"], current["board"]["phase"],
                                  current["budget"]["state"], statuses),
                                 (revision, phase, "active", expected))
                self.assertEqual(finished["board"]["phase"], "peer_reviewed")
                self.assertEqual(finished["budget"]["used"], 9)
                self.assertTrue(all(t["status"] == "done" for t in finished["turns"]))

    def test_concurrent_sqlite_sidecar_disappearance_does_not_fail_connection(self):
        journal = Path(str(self.ex.database) + "-journal")
        journal.write_bytes(b"synthetic transient sidecar")
        vanishing = journal
        is_file = Path.is_file
        def disappears_after_check(path):
            result = is_file(path)
            if path == vanishing and result:
                path.unlink()  # Another connection commits between is_file() and stat().
            return result
        with patch.object(Path, "is_file", disappears_after_check):
            with self.ex.connect() as db:
                self.assertEqual(db.execute("SELECT 1").fetchone()[0], 1)
        self.assertFalse(journal.exists())
        target = self.ex.project / "link-target"
        target.write_bytes(b"synthetic storage")
        os.link(target, journal)
        try:
            with self.assertRaisesRegex(ValueError, "hardlinked storage refused"):
                with self.ex.connect():
                    self.fail("hardlinked sidecar accepted")
        finally:
            journal.unlink()
        with patch("handoff_ledger_mcp.exchange.is_link", side_effect=lambda path: path == journal):
            with self.assertRaisesRegex(ValueError, "linked storage refused"):
                with self.ex.connect():
                    self.fail("linked sidecar accepted")
        journal.write_bytes(b"synthetic pending-delete sidecar")
        original_stat = Path.stat
        def pending_delete(path, *args, **kwargs):
            info = original_stat(path, *args, **kwargs)
            if path == journal:
                values = list(info)
                values[3] = 0  # Windows can report an unlinked, pending-delete sidecar.
                return os.stat_result(values)
            return info
        try:
            with patch.object(Path, "stat", pending_delete):
                self.ex._paths()
        finally:
            journal.unlink()
        vanishing = self.ex.database
        with patch.object(Path, "is_file", disappears_after_check):
            with self.assertRaises(FileNotFoundError):
                with self.ex.connect():
                    self.fail("core database disappearance ignored")

    def test_shared_call_and_character_caps_reserve_whole_automatic_round(self):
        self.inputs = (self.inputs[0], 5, 500000)
        self.begin()
        info = self.launch()
        self.assertEqual((info["budget"]["state"], info["budget"]["used"]), ("budget", 3))
        self.inputs = (self.inputs[0], 30, 500000)
        self.begin(manual=True)
        proposer = self.info()["board"]["proposer"]
        first_size = team._size(self.info()["board"], proposer)
        self.round()
        board = self.info()["board"]
        limit = first_size + sum(team._size(board, a) for a in protocol.pending(board)) - 1
        self.inputs = (self.inputs[0], 30, limit)
        self.begin()
        info = self.launch()
        self.assertEqual((info["budget"]["state"], info["budget"]["used"]), ("budget", 1))
        self.assertLessEqual(info["budget"]["spent"], limit)

    def test_manual_concurrent_peers_share_last_call(self):
        self.inputs = (self.inputs[0], 2, 500000)
        self.begin(manual=True)
        self.round()
        actors = self.info()["pending"]
        barrier = threading.Barrier(2, timeout=10)
        def submit(actor):
            ex = Exchange(self.ex.project)
            barrier.wait()
            try:
                team.submit(ex, self.ident, actor, 2,
                            dict(claim=[actor], request="Follow contract.", alternative=""))
                return 1
            except ValueError:
                return 0
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(submit, actors)), 1)
        info = self.info()
        self.assertEqual(info["budget"]["used"], 2)
        self.assertEqual(info["board"]["phase"], "claim")
        self.assertEqual(info["board"]["ownership"], {})

    def test_self_review_and_forged_quotes_rejected_without_charge(self):
        self.begin(manual=True)
        for _ in range(3):
            self.round()
        actor = self.info()["pending"][0]
        info = team.read(self.ex, self.ident, actor)
        answer = reply(info["turn"])
        answer["reviews"][0]["id"] = actor
        with self.assertRaises(ValueError):
            self.submit(actor, answer)
        answer = reply(info["turn"])
        answer["reviews"][0]["quote"] = "not in artifact"
        with self.assertRaisesRegex(ValueError, "quote"):
            self.submit(actor, answer)
        self.assertEqual(self.info()["budget"]["used"], 6)

    def test_repeated_dispute_and_repair_recheck_entire_assembly(self):
        self.begin()
        def disagree(packet, schema):
            answer = reply(packet, schema)
            if packet["phase"] == "review":
                answer["reviews"][0].update(decision="challenge", reason="Synthetic counterexample.")
            return answer
        board = self.launch(disagree)["board"]
        self.assertEqual(board["escalation"]["code"], "repeated_dispute")
        self.assertEqual(len(board["reviews"]), 9)
        self.assertTrue(all(w["version"] == 3 for w in board["work"].values()))

    def test_leave_after_evidence_preserves_history_and_escalates_missing_reviewer(self):
        self.begin(manual=True)
        for _ in range(3):
            self.round()
        before = self.info()["board"]
        info = team.unavailable(self.ex, self.ident, "gamma", "Leaving this run.", leaving=True, host="codex")
        self.assertEqual(info["board"]["escalation"]["code"], "missing_reviewer")
        self.assertEqual(info["board"]["availability"]["gamma"], "left")
        self.assertEqual(info["board"]["work"], before["work"])
        self.assertEqual(len(team.read(self.ex, self.ident, revision=3)["past_answers"]), 3)
        with self.assertRaises(ValueError):
            self.submit("gamma", {})

    def test_membership_changes_require_a_new_run(self):
        self.roster = self.roster[:2]
        self.begin(manual=True)
        old = self.ident
        self.roster = deepcopy(ROSTER)
        self.begin(manual=True)
        self.assertEqual(len(team.read(self.ex, old)["board"]["roster"]), 2)
        self.assertEqual(self.info()["board"]["availability"]["gamma"], "joined")
        self.assertNotEqual(old, self.ident)

    def test_timeout_never_replays_or_rebinds_and_requires_operator(self):
        self.begin()
        calls = []
        def disappear(packet, _schema):
            calls.append(packet["you"])
            raise TimeoutError("offline disappearance")
        with self.assertRaises(TimeoutError):
            self.launch(disappear)
        state = self.launch(factory=lambda *_: self.fail("must not relaunch"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(state["budget"]["used"], 1)
        self.assertEqual(state["board"]["escalation"]["code"], "uncertain_turn")
        self.assertEqual(state["turns"][0]["status"], "uncertain")

    def test_running_reservation_age_limit_stops_without_replay(self):
        self.begin()
        board = self.info()["board"]
        with self.ex.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            team._reserve(db, self.ident, board, board["proposer"])
        self.launch(factory=lambda *_: self.fail("recent reservation"))
        self.assertEqual(self.info()["board"]["phase"], "propose")
        with self.ex.connect() as db:
            db.execute("UPDATE team_turns SET started=?", (time.time() - team.TURN_TIMEOUT - 1,))
        state = self.launch(factory=lambda *_: self.fail("expired reservation"))
        self.assertEqual(state["board"]["phase"], "needs_operator")
        self.assertEqual(state["budget"]["used"], 1)

    def test_wall_clock_jump_conservatively_stops_even_a_live_responder(self):
        self.begin()
        started, release = threading.Event(), threading.Event()
        calls = []
        def live(packet, schema):
            calls.append(packet["you"])
            started.set()
            if not release.wait(15):
                raise AssertionError("test did not release live responder")
            return reply(packet, schema)
        with ThreadPoolExecutor(1) as pool:
            active = pool.submit(self.launch, live)
            try:
                self.assertTrue(started.wait(15))
                jumped = time.time() + team.TURN_TIMEOUT + 1
                with patch.object(team.time, "time", return_value=jumped):
                    stopped = self.launch(factory=lambda *_: self.fail("reserved call must not replay"))
                self.assertEqual(stopped["board"]["phase"], "needs_operator")
                self.assertEqual(stopped["turns"][0]["status"], "uncertain")
                self.assertEqual(stopped["budget"]["used"], 1)
                self.assertFalse(active.done())
            finally:
                release.set()
            with self.assertRaises(ValueError):
                active.result(timeout=15)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.info()["board"]["tasks"], [])

    def test_unavailable_host_does_not_fallback_or_charge(self):
        self.begin()
        with self.assertRaises(ValueError):
            self.launch(factory=lambda *_: (_ for _ in ()).throw(ValueError("unavailable")))
        state = self.launch(factory=lambda *_: self.fail("must not retry"))
        self.assertEqual(state["board"]["escalation"]["code"], "host_unavailable")
        self.assertEqual(state["budget"]["used"], 0)

    def test_pause_staged_reply_and_revoke_keep_existing_boundaries(self):
        self.begin()
        def pause(packet, schema):
            schedules.control(self.ex, self.ident, "pause")
            return reply(packet, schema)
        self.launch(pause)
        self.assertEqual(self.info()["turns"][0]["status"], "staged")
        schedules.control(self.ex, self.ident, "resume")
        self.assertEqual(self.launch()["board"]["phase"], "peer_reviewed")
        self.begin()
        def revoke(packet, schema):
            schedules.control(self.ex, self.ident, "revoke")
            return reply(packet, schema)
        with self.assertRaises(ValueError):
            self.launch(revoke)
        self.assertEqual(self.info()["budget"]["state"], "revoked")
        self.assertEqual(self.info()["board"]["tasks"], [])

    def test_mcp_three_bound_peers_and_leave_are_publicly_reachable(self):
        self.begin(manual=True)
        servers = {p["id"]: build_server(self.ex, client=p["host"], team_peer=p["id"],
                                        home=self.ex.project / "home") for p in self.roster}
        for server in servers.values():
            tools = {t.name for t in asyncio.run(server.list_tools())}
            self.assertTrue({"team_read", "team_submit", "team_leave"} <= tools)
            self.assertNotIn("team_create", tools)
        for _ in range(3):
            for actor in self.info()["pending"]:
                server = servers[actor]
                response = asyncio.run(server.call_tool("team_read", dict(run_id=self.ident)))
                # Both supported SDK generations expose JSON text content.
                content = (response.content if hasattr(response, "content")
                           else response[0] if isinstance(response, tuple) else response)
                data = json.loads(content[0].text)
                asyncio.run(server.call_tool("team_submit", dict(run_id=self.ident,
                             revision=data["board"]["revision"], answer=reply(data["turn"]))))
        self.assertEqual(len(self.info()["board"]["work"]), 3)
        asyncio.run(servers["gamma"].call_tool("team_leave", dict(run_id=self.ident, reason="Finished contribution.")))
        self.assertEqual(self.info()["board"]["availability"]["gamma"], "left")

    def test_wrong_bound_host_and_nonmembers_cannot_contribute(self):
        self.begin(manual=True)
        actor = self.info()["board"]["proposer"]
        with self.assertRaisesRegex(ValueError, "frozen roster"):
            team.read(self.ex, self.ident, actor, host="antigravity")
        with self.assertRaises(ValueError):
            team.unavailable(self.ex, self.ident, "outsider", "Leaving.", leaving=True)
        with self.assertRaises(ValueError):
            team.submit(self.ex, self.ident, "outsider", 1, {})
        for options in (dict(client="codex", team_peer="Upper"),
                        dict(client="opencode", team_peer="alpha"),
                        dict(client="codex", instance="worker", team_peer="alpha")):
            with self.assertRaises(ValueError):
                build_server(self.ex, home=self.ex.project / "home", **options)

    def test_cli_roster_manual_and_unavailable_and_automatic_wiring(self):
        path = self.ex.project / "roster.json"
        path.write_text(json.dumps(self.roster), encoding="utf-8")
        args = ["--project", str(self.ex.project), "team", "--goal", self.inputs[0],
                "--calls", str(self.inputs[1]), "--chars", str(self.inputs[2]), "--roster", str(path)]
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(args + ["--manual"]), 0)
        self.ident = json.loads(out.getvalue())["run"]
        self.assertEqual(self.info()["board"]["roster"], self.roster)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--project", str(self.ex.project), "team-unavailable", "--run",
                                   self.ident, "--peer", "gamma", "--reason", "Disconnected."]), 0)
        self.assertEqual(self.info()["board"]["phase"], "needs_operator")
        actual_run = team.run
        with patch.object(team, "run", side_effect=lambda *a, **kw: actual_run(
                *a, **kw, factory=lambda *_: reply)), redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)

    def test_cli_serve_passes_explicit_peer_binding(self):
        with patch("handoff_ledger_mcp.cli.serve") as serve:
            self.assertEqual(main(["--project", str(self.ex.project), "serve", "--agent", "codex",
                                   "--team-peer", "gamma"]), 0)
        self.assertEqual(serve.call_args.kwargs["team_peer"], "gamma")

    def test_three_real_stdio_connections_complete_and_reopen_history(self):
        self.begin(manual=True)
        with ExitStack() as stack:
            clients = {p["id"]: stack.enter_context(stdio_peer(self.ex.project, p["id"]))
                       for p in self.roster}
            for actor, call in clients.items():
                self.assertEqual(call("handoff_status")["team_peer"], actor)
            for _ in range(4):
                for actor in self.info()["pending"]:
                    data = clients[actor]("team_read", run_id=self.ident)
                    clients[actor]("team_submit", run_id=self.ident, revision=data["board"]["revision"],
                                   answer=reply(data["turn"]))
            self.assertEqual(self.info()["board"]["phase"], "peer_reviewed")
            clients["gamma"]("team_leave", run_id=self.ident, reason="Completed contribution.")
        with stdio_peer(self.ex.project, "gamma") as restarted:
            history = restarted("team_read", run_id=self.ident, revision=3)
            self.assertEqual(len(history["past_answers"]), 3)
            self.assertEqual(history["board"]["phase"], "peer_reviewed")
            self.assertEqual(history["board"]["availability"]["gamma"], "left")

    def test_stdio_roster_alias_preserves_legacy_host_identity(self):
        for host in protocol.PEERS:
            alias = protocol.other(host)
            with self.subTest(host=host, alias=alias):
                goal = next(f"Legacy task {i}" for i in range(32)
                            if protocol.start(f"Legacy task {i}")["proposer"] == alias)
                legacy = team.create(self.ex, goal, 12, 100000,
                                     dict(codex="one", antigravity="two"), manual=True)
                proposal = dict(contract="Combine a and b.",
                                tasks=[dict(id=k, work="Produce " + k, accept="Exact ID") for k in "ab"],
                                claim=["a"], request="Please take b.")
                with stdio_peer(self.ex.project, None, host=host) as plain:
                    self.assertNotIn("turn", plain("team_read", run_id=legacy))
                with stdio_peer(self.ex.project, alias, host=host) as bound:
                    alias_has_turn = "turn" in bound("team_read", run_id=legacy)
                    try:
                        bound("team_submit", run_id=legacy, revision=1, answer=proposal)
                        submitted = True
                    except AssertionError as exc:
                        self.assertIn("unexpected author", str(exc))
                        submitted = False
                    state = team.read(self.ex, legacy)
                    self.assertEqual((alias_has_turn, submitted, state["board"]["phase"],
                                      state["budget"]["used"]), (False, False, "propose", 0))
                    # The same connection still owns its original legacy host's next turn.
                    with stdio_peer(self.ex.project, None, host=alias) as proposer:
                        proposer("team_submit", run_id=legacy, revision=1, answer=proposal)
                    turn = bound("team_read", run_id=legacy)
                    self.assertEqual(turn["turn"]["you"], host)
                    bound("team_submit", run_id=legacy, revision=2,
                          answer=dict(claim=["b"], request="Please complete a.", alternative=""))
                    self.assertEqual(team.read(self.ex, legacy)["board"]["ownership"]["b"], host)
                    # An explicit roster may legitimately name a different host as this alias.
                    roster = [dict(id=alias, host=host, model="one"),
                              dict(id="helper", host=alias, model="two")]
                    roster_goal = next(f"Roster task {i}" for i in range(32)
                                       if protocol.start(f"Roster task {i}", roster)["proposer"] == alias)
                    roster_run = team.create(self.ex, roster_goal, 12, 100000, roster=roster, manual=True)
                    turn = bound("team_read", run_id=roster_run)
                    self.assertEqual(turn["turn"]["you"], alias)
                    bound("team_submit", run_id=roster_run, revision=1, answer=reply(turn["turn"]))
                    self.assertEqual(team.read(self.ex, roster_run)["board"]["phase"], "claim")
