import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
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

from handoff_ledger_mcp import Exchange, artifact_verifier as verifier, team
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.team_protocol import other


class WorkerDirectoryCleanup(unittest.TestCase):
    def test_transient_sharing_violation_preserves_result(self):
        busy = PermissionError()
        busy.winerror = 32
        with patch.object(verifier.tempfile, "TemporaryDirectory") as directory, patch.object(verifier.time, "sleep"):
            cleanup = directory.return_value.cleanup
            cleanup.side_effect = [busy, None]
            with verifier._worker_directory() as scratch:
                self.assertEqual(scratch, directory.return_value.name)
            self.assertEqual(cleanup.call_count, 2)

    def test_other_or_persistent_errors_propagate(self):
        for code, attempts in [(5, 1), (32, 5)]:
            error = PermissionError()
            error.winerror = code
            with patch.object(verifier.tempfile, "TemporaryDirectory") as directory, patch.object(verifier.time, "sleep"):
                cleanup = directory.return_value.cleanup
                cleanup.side_effect = error
                with self.assertRaises(PermissionError), verifier._worker_directory():
                    pass
                self.assertEqual(cleanup.call_count, attempts)


class ArtifactVerification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ex = Exchange(self.root)
        self.run_id = team.create(self.ex, "Produce two JSON objects", 30, 300000,
                                  dict(codex="fixture", antigravity="fixture"), manual=True)
        first = self.board()["proposer"]
        self.submit(first, dict(contract="two JSON objects",
                                tasks=[dict(id=k, work="produce " + k, accept="JSON object") for k in "ab"],
                                claim=["a"], request="please take b"))
        self.submit(other(first), dict(claim=["b"], request="please take a", alternative=""))
        for actor, required in self.board()["required"].items():
            self.submit(actor, dict(items=[dict(id=k, artifact='{"value":1}', evidence="value is one")
                                           for k in required]))

    def board(self):
        return team.read(self.ex, self.run_id)["board"]

    def submit(self, actor, answer):
        return team.submit(self.ex, self.run_id, actor, self.board()["revision"], answer)

    def review(self, challenge=False):
        board = self.board()
        for actor, required in board["required"].items():
            self.submit(actor, dict(reviews=[
                dict(id=k, quote=board["work"][k]["artifact"][:40],
                     decision="challenge" if challenge and k == "a" else "accept",
                     reason="fixture review") for k in required]))

    def replace(self, artifact, evidence="corrected fixture"):
        self.review(challenge=True)
        actor = self.board()["ownership"]["a"]
        self.submit(actor, dict(items=[dict(id="a", artifact=artifact, evidence=evidence)]))

    def test_receipt_waits_for_concurrent_writer(self):
        ident = self.approve()
        locked = threading.Event()

        def writer():
            with self.ex.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                locked.set()
                time.sleep(0.25)

        with ThreadPoolExecutor(max_workers=1) as pool:
            def finished(*args):
                pool.submit(writer)
                if not locked.wait(2):
                    raise RuntimeError("writer did not start")
                return "verified", "valid_json_object", 1

            with patch.object(verifier, "_supervise", side_effect=finished) as supervise:
                result = verifier.run(self.ex, ident)
            supervise.assert_called_once()
            self.assertEqual(result["status"], "verified")

    def approve(self, *, timeout=5):
        item = self.board()["work"]["a"]
        return verifier.authorize(self.ex, self.run_id, "a", "json-object",
                                  item["version"], item["digest"], timeout=timeout)["id"]

    @contextmanager
    def worker(self, code):
        """Test-only trusted subprocess fault injection; no production runner API."""
        started = threading.Event()
        processes = []

        def spawn(stream, cwd):
            # CPython 3.10 on Windows rejects an empty CreateProcess environment
            # (WinError 87). Match the real worker's minimal allowlist, not the host env.
            env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
            proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", code], stdin=stream,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    cwd=cwd, env=env, close_fds=True)
            processes.append(proc)
            started.set()
            return proc

        with patch.object(verifier, "_spawn", side_effect=spawn):
            yield started, processes
        self.assertTrue(processes, "fault fixture must start a real child process")
        self.assertTrue(all(proc.poll() is not None for proc in processes))

    def cli(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "handoff_ledger_mcp", "--project", str(self.root),
             "team-verifier", *args], capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def test_success_is_persistent_and_separate_from_peer_review_and_acceptance(self):
        self.assertEqual(team.read(self.ex, self.run_id)["independent_verification"]["a"]["status"],
                         "not_run")
        ident = self.approve()
        work = self.board()["work"]["a"]
        result = verifier.run(self.ex, ident)
        self.assertEqual(result["status"], "verified")
        self.assertEqual((result["artifact_version"], result["artifact_digest"]),
                         (work["version"], work["digest"]))
        self.assertEqual(result["artifact_sha256"], hashlib.sha256(work["artifact"].encode()).hexdigest())
        self.assertEqual((result["verifier"], result["verifier_version"]), ("json-object", "1"))
        self.assertEqual(result["operator_acceptance"], "not_granted")
        self.assertEqual(self.board()["phase"], "review")
        self.assertEqual(verifier.read(Exchange(self.root), ident), result)
        self.review()
        self.assertEqual(self.board()["phase"], "peer_reviewed")
        self.assertEqual(team.read(self.ex, self.run_id)["independent_verification"]["b"]["status"],
                         "not_run")
        with patch.object(verifier, "_spawn", side_effect=AssertionError("must not retry")):
            with self.assertRaises(ValueError):
                verifier.run(self.ex, ident)
        with self.ex.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)

    def test_invalid_json_fails_even_when_peers_accept(self):
        self.replace("not JSON")
        self.review()
        result = verifier.run(self.ex, self.approve())
        self.assertEqual((result["status"], result["reason"]), ("failed", "invalid_json"))
        self.assertEqual(self.board()["phase"], "peer_reviewed")

    def test_restricted_json_semantics_in_real_worker(self):
        # Each case is an independently published artifact, not arbitrary executable input.
        for artifact, reason in [
            ('{"x":1,"x":2}', "invalid_json"), ('{"x":NaN}', "invalid_json"),
            ('{"x":1e9999}', "invalid_json"), ('{"x":"\\ud800"}', "invalid_json"),
            ('[]', "not_object"), ('{"x":' + '[' * 32 + '0' + ']' * 32 + '}', "depth_limit"),
        ]:
            with self.subTest(artifact=artifact):
                # A fresh fixture avoids the team's intentional three-version escalation.
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                ex = Exchange(Path(tmp.name).resolve())
                with ex.connect() as target:
                    board = self.board()
                    item = board["work"]["a"]
                    item.update(artifact=artifact)
                    from handoff_ledger_mcp.peer_context import digest
                    item["digest"] = digest({k: item[k] for k in ("id", "artifact", "evidence")})
                    target.execute("INSERT INTO teams VALUES(?,?,1)", (self.run_id, json.dumps(board)))
                ident = verifier.authorize(ex, self.run_id, "a", "json-object",
                                           item["version"], item["digest"])["id"]
                self.assertEqual(verifier.run(ex, ident)["reason"], reason)

    def test_authorization_is_exact_and_no_runner_is_accepted(self):
        item = self.board()["work"]["a"]
        for name, version, digest in [
            ("python", item["version"], item["digest"]),
            ("json-object", item["version"] + 1, item["digest"]),
            ("json-object", item["version"], "wrong"),
        ]:
            with self.assertRaises(ValueError):
                verifier.authorize(self.ex, self.run_id, "a", name, version, digest)
        with self.assertRaises(ValueError):
            verifier.run(self.ex, "invented")
        with self.assertRaises(TypeError):
            verifier.run(self.ex, self.approve(), runner=lambda: True)
        for timeout in (0, 31, True, 1.2):
            with self.assertRaises(ValueError):
                verifier.authorize(self.ex, self.run_id, "a", "json-object",
                                   item["version"], item["digest"], timeout=timeout)

    def test_commands_and_project_imports_are_only_data(self):
        marker = self.root / "executed"
        command = "open('executed','w').write('unexpected')"
        self.replace(json.dumps(dict(command=command)))
        for name in ("json.py", "sitecustomize.py"):
            (self.root / name).write_text(command, encoding="utf-8")
        with patch.dict(os.environ, {"PYTHONPATH": str(self.root), "FIXTURE_SECRET": "do-not-forward"}):
            with patch.object(verifier.subprocess, "Popen", wraps=subprocess.Popen) as popen:
                result = verifier.run(self.ex, self.approve())
        self.assertEqual(result["status"], "verified")
        argv = popen.call_args.args[0]
        self.assertEqual(argv[1:3], ["-I", "-S"])
        self.assertNotIn("FIXTURE_SECRET", popen.call_args.kwargs["env"])
        self.assertNotIn("PYTHONPATH", popen.call_args.kwargs["env"])
        self.assertNotEqual(Path(popen.call_args.kwargs["cwd"]), self.root)
        self.assertFalse(marker.exists())

    def test_changed_version_and_evidence_make_receipt_stale(self):
        ident = self.approve()
        verifier.run(self.ex, ident)
        # Same artifact bytes still need fresh authorization after a version/evidence change.
        self.replace('{"value":1}', evidence="new evidence")
        result = verifier.read(self.ex, ident)
        self.assertEqual((result["outcome"], result["status"], result["stale"]),
                         ("verified", "not_run", True))
        self.assertEqual(result["effective_reason"], "artifact_changed")
        self.assertEqual(team.read(self.ex, self.run_id)["independent_verification"]["a"]["status"],
                         "not_run")
        self.assertEqual(verifier.run(self.ex, self.approve())["status"], "verified")

    def test_change_before_launch_blocks_execution(self):
        ident = self.approve()
        self.replace('{"value":2}')
        with patch.object(verifier, "_spawn") as spawn:
            with self.assertRaises(ValueError):
                verifier.run(self.ex, ident)
            spawn.assert_not_called()
        self.assertTrue(verifier.read(self.ex, ident)["stale"])

    def test_timeout_kills_worker_and_records_failure(self):
        ident = self.approve(timeout=1)
        with self.worker("import time; time.sleep(10)") as (_, processes):
            start = time.monotonic()
            result = verifier.run(self.ex, ident)
            self.assertLess(time.monotonic() - start, 4)
            self.assertEqual((result["status"], result["reason"]), ("failed", "timeout"))
            self.assertEqual(len(processes), 1)

    def test_cancel_and_revoke_in_flight_across_connections(self):
        for action in ("cancel", "revoke"):
            with self.subTest(action=action), self.worker("import time; time.sleep(10)") as (ready, _):
                ident = self.approve()
                with ThreadPoolExecutor(1) as pool:
                    job = pool.submit(verifier.run, self.ex, ident)
                    self.assertTrue(ready.wait(5))
                    verifier.control(Exchange(self.root), ident, action)
                    result = job.result(timeout=4)
                self.assertEqual(result["outcome"], "failed")
                self.assertNotEqual(result["status"], "verified")
                self.assertEqual(result["reason"], "cancelled" if action == "cancel" else "revoked")

    def test_api_cancellation_and_keyboard_interrupt_fail_closed(self):
        event = threading.Event()
        with self.worker("import time; time.sleep(10)") as (ready, _), ThreadPoolExecutor(1) as pool:
            job = pool.submit(verifier.run, self.ex, self.approve(), cancel=event)
            self.assertTrue(ready.wait(5))
            event.set()
            result = job.result(timeout=4)
        self.assertEqual((result["status"], result["reason"]), ("failed", "cancelled"))
        with patch.object(verifier, "_supervise", side_effect=KeyboardInterrupt):
            result = verifier.run(self.ex, self.approve())
        self.assertEqual((result["status"], result["reason"]), ("failed", "cancelled"))

    def test_artifact_change_in_flight_discards_success(self):
        with self.worker("import time; time.sleep(10)") as (ready, _), ThreadPoolExecutor(1) as pool:
            ident = self.approve()
            job = pool.submit(verifier.run, self.ex, ident)
            self.assertTrue(ready.wait(5))
            self.replace('{"value":2}')
            result = job.result(timeout=4)
        self.assertTrue(result["stale"])
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["reason"], "artifact_changed")

    def test_commit_rechecks_revoke_and_cancellation_after_worker_success(self):
        supervise = verifier._supervise
        for action in ("revoke", "cancel"):
            ident = self.approve()
            def late_control(*args):
                result = supervise(*args)
                self.assertEqual(result[0], "verified")
                verifier.control(Exchange(self.root), ident, action)
                return result
            with patch.object(verifier, "_supervise", side_effect=late_control):
                result = verifier.run(self.ex, ident)
            self.assertEqual(result["outcome"], "failed")
            self.assertNotEqual(result["status"], "verified")

    def test_revoke_after_success_preserves_history_but_withdraws_status(self):
        ident = self.approve()
        verifier.run(self.ex, ident)
        result = verifier.control(self.ex, ident, "revoke")
        self.assertEqual((result["outcome"], result["status"]), ("verified", "not_run"))
        self.assertEqual(result["effective_reason"], "revoked")
        self.assertEqual(verifier.history(self.ex, self.run_id)[0], result)

    def test_prelaunch_controls_and_concurrent_run_are_one_shot(self):
        for action in ("cancel", "revoke"):
            ident = self.approve()
            verifier.control(self.ex, ident, action)
            with patch.object(verifier, "_spawn") as spawn:
                with self.assertRaises(ValueError):
                    verifier.run(self.ex, ident)
                spawn.assert_not_called()
        with self.worker("import time; time.sleep(10)") as (ready, processes), ThreadPoolExecutor(1) as pool:
            ident = self.approve()
            job = pool.submit(verifier.run, self.ex, ident)
            self.assertTrue(ready.wait(5))
            with self.assertRaises(ValueError):
                verifier.run(Exchange(self.root), ident)
            verifier.control(self.ex, ident, "cancel")
            job.result(timeout=4)
            self.assertEqual(len(processes), 1)

    def test_worker_errors_and_output_limit_never_promote_partial_verdict(self):
        good = json.dumps(dict(status="verified", reason="valid_json_object"))
        for code, reason in [
            ("import sys; sys.stdout.write('x'*100000); sys.stdout.flush()", "output_limit"),
            ("print('not JSON')", "invalid_output"),
            ("print(" + repr(good) + "); raise SystemExit(1)", "worker_error"),
            ("print('{\"status\":\"verified\",\"reason\":\"invalid_json\"}')", "invalid_output"),
        ]:
            with self.subTest(reason=reason), self.worker(code):
                result = verifier.run(self.ex, self.approve())
                self.assertEqual((result["status"], result["reason"]), ("failed", reason))
                self.assertLessEqual(result["output_bytes"], verifier.OUTPUT_LIMIT + 1)
        with patch.object(verifier, "_spawn", side_effect=OSError("private diagnostic")):
            result = verifier.run(self.ex, self.approve())
        self.assertEqual((result["status"], result["reason"]), ("failed", "runner_error"))
        self.assertNotIn("private diagnostic", json.dumps(result))

    def test_interrupted_run_is_never_retried_or_verified(self):
        ident = self.approve()
        with self.ex.connect() as db:
            db.execute("""UPDATE artifact_verifications SET state='running',reason='running',
                started_at=?,deadline_at=? WHERE id=?""", (time.time()-10, time.time()-5, ident))
        result = verifier.read(Exchange(self.root), ident)
        self.assertEqual((result["status"], result["effective_reason"]), ("failed", "deadline_expired"))
        with self.assertRaises(ValueError):
            verifier.run(self.ex, ident)
        self.assertEqual(verifier.control(self.ex, ident, "cancel")["outcome"], "failed")

    def test_cli_roundtrip_and_failure_exit_code(self):
        item = self.board()["work"]["a"]
        receipt = self.cli("authorize", "--run", self.run_id, "--task", "a", "--verifier", "json-object",
                           "--version", str(item["version"]), "--digest", item["digest"])
        ident = receipt["id"]
        self.assertEqual(self.cli("run", "--receipt", ident)["status"], "verified")
        self.assertEqual(self.cli("receipt", "--receipt", ident)["id"], ident)
        self.assertEqual(self.cli("history", "--run", self.run_id)[0]["id"], ident)
        self.assertEqual(self.cli("revoke", "--receipt", ident)["status"], "not_run")
        self.replace("invalid")
        failed = self.approve()
        self.assertEqual(self.cli("run", "--receipt", failed, code=3)["status"], "failed")
        self.assertEqual(self.cli("cancel", "--receipt", self.approve())["reason"], "cancelled")

    def test_mcp_receipts_are_read_only_and_have_no_approval_or_runner_tools(self):
        ident = self.approve()
        verifier.run(self.ex, ident)
        for agent in (None, "codex"):
            server = build_server(self.ex, client=agent, home=self.root / "home")
            tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
            names = {name for name in tools if "verif" in name}
            self.assertEqual(names, {"team_verification_receipts"})
            self.assertTrue(tools["team_verification_receipts"].annotations.model_dump(
                by_alias=True)["readOnlyHint"])
            with self.ex.connect() as db:
                before = list(db.iterdump())
            result = asyncio.run(server.call_tool("team_verification_receipts", dict(run_id=self.run_id)))
            self.assertIn(ident, str(result))
            with self.ex.connect() as db:
                self.assertEqual(list(db.iterdump()), before)
        self.assertEqual(verifier.history(self.ex, self.run_id, before=1), [])

    def test_history_is_bounded_and_pages_without_losing_old_receipts(self):
        ids = [self.approve() for _ in range(52)]
        page = verifier.history(self.ex, self.run_id)
        self.assertEqual([row["id"] for row in page], list(reversed(ids[-50:])))
        older = verifier.history(self.ex, self.run_id, before=page[-1]["seq"])
        self.assertEqual([row["id"] for row in older], list(reversed(ids[:2])))

    def test_commit_rechecks_artifact_after_worker_success(self):
        supervise = verifier._supervise
        def late_change(*args):
            result = supervise(*args)
            self.assertEqual(result[0], "verified")
            self.replace('{"value":2}')
            return result
        with patch.object(verifier, "_supervise", side_effect=late_change):
            result = verifier.run(self.ex, self.approve())
        self.assertEqual((result["outcome"], result["reason"]), ("failed", "artifact_changed"))
        self.assertTrue(result["stale"])


if __name__ == "__main__":
    unittest.main()
