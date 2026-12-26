"""Offline regression tests for bridging peer-reviewed team runs to draft formal tasks (#30)."""
from __future__ import annotations

import asyncio
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp import Exchange, artifact_verifier as verifier, team
from handoff_ledger_mcp.cli import main
from handoff_ledger_mcp.exchange import ConnectorError
from handoff_ledger_mcp.resume import resume
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.team_protocol import other


class TestTeamDraftBridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "repo"
        self.root.mkdir()
        self.src_file = self.root / "module.py"
        self.src_file.write_text("VALUE = 1\n", encoding="utf-8")
        self.ex = Exchange(self.root)
        self.run_id = team.create(
            self.ex,
            "Design API contract and JSON schema",
            30,
            300000,
            dict(codex="fixture", antigravity="fixture"),
            manual=True,
        )
        first = self.board()["proposer"]
        self.submit(
            first,
            dict(
                contract="two JSON artifacts",
                tasks=[
                    dict(id="a", work="spec a", accept="valid JSON"),
                    dict(id="b", work="spec b", accept="valid JSON"),
                ],
                claim=["a"],
                request="please take b",
            ),
        )
        self.submit(other(first), dict(claim=["b"], request="please take a", alternative=""))
        for actor, required in self.board()["required"].items():
            self.submit(
                actor,
                dict(items=[dict(id=k, artifact='{"value": 1}', evidence="verified spec") for k in required]),
            )

    def board(self):
        return team.read(self.ex, self.run_id)["board"]

    def submit(self, actor, answer):
        return team.submit(self.ex, self.run_id, actor, self.board()["revision"], answer)

    def finish_peer_review(self):
        board = self.board()
        for actor, required in board["required"].items():
            self.submit(
                actor,
                dict(reviews=[
                    dict(
                        id=k, quote=board["work"][k]["artifact"][:40],
                        decision="accept", reason="looks consistent",
                    )
                    for k in required
                ]),
            )
        self.assertEqual(self.board()["phase"], "peer_reviewed")

    def _cli(self, *args: str, expected: int = 0) -> tuple[str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--project", str(self.root), *args])
        self.assertEqual(code, expected, err.getvalue())
        return out.getvalue(), err.getvalue()

    def test_stage1_team_draft_requires_peer_reviewed_and_never_edits_or_approves(self):
        # Refused while still in review phase.
        with self.assertRaisesRegex(ValueError, "peer_reviewed"):
            team.draft_task(self.ex, self.run_id, ["module.py"], ["tests pass"])

        self.finish_peer_review()
        work_a = self.board()["work"]["a"]
        receipt = verifier.authorize(
            self.ex, self.run_id, "a", "json-object", work_a["version"], work_a["digest"]
        )
        verifier.run(self.ex, receipt["id"])

        before_bytes = self.src_file.read_bytes()
        stdout, _ = self._cli(
            "team-draft",
            "--run", self.run_id,
            "--file", "module.py",
            "--accept", "Unit tests pass",
        )
        draft = json.loads(stdout)
        self.assertEqual(draft["state"], "draft")
        self.assertIsNone(draft["worker"])
        self.assertEqual(self.src_file.read_bytes(), before_bytes)

        prov = draft["body"]["team_provenance"]
        self.assertEqual(prov["run_id"], self.run_id)
        by_task = {item["task"]: item for item in prov["artifacts"]}
        self.assertEqual(by_task["a"]["digest"], work_a["digest"])
        self.assertEqual(by_task["a"]["verification_receipt_id"], receipt["id"])
        self.assertEqual(by_task["a"]["verification_status_at_draft"], "verified")
        self.assertIsNone(by_task["b"]["verification_receipt_id"])
        self.assertEqual(by_task["b"]["verification_status_at_draft"], "not_run")

        # Draft cannot be claimed before explicit operator approval.
        with self.assertRaises(ConnectorError):
            self.ex.claim(draft["id"], "codex")

    def test_stage2_provenance_display_and_revocation_warnings_across_resume_approve_review(self):
        self.finish_peer_review()
        work_a = self.board()["work"]["a"]
        receipt = verifier.authorize(
            self.ex, self.run_id, "a", "json-object", work_a["version"], work_a["digest"]
        )
        verifier.run(self.ex, receipt["id"])

        draft = team.draft_task(
            self.ex, self.run_id, ["module.py"], ["tests pass"], tasks=["a"]
        )
        tid = draft["id"]

        # Clean resume before revocation shows verified provenance and no revocation warning.
        before_resume = resume(self.ex, tid)
        self.assertEqual(before_resume["state"], "draft")
        self.assertEqual(before_resume["team_provenance"]["run_id"], self.run_id)
        self.assertEqual(
            before_resume["team_provenance"]["artifacts"][0]["verification_status"], "verified"
        )
        self.assertNotIn("linked_verification_revoked", before_resume["warnings"])

        # Revoke the linked verification receipt; resume, approve, and review all warn.
        verifier.control(self.ex, receipt["id"], "revoke")

        after_resume = resume(self.ex, tid)
        self.assertIn("linked_verification_revoked", after_resume["warnings"])
        self.assertTrue(after_resume["team_provenance"]["artifacts"][0]["revoked"])
        self.assertEqual(
            after_resume["team_provenance"]["artifacts"][0]["effective_reason"], "revoked"
        )

        # Validate MCP task_resume schema accepts team_provenance.
        home = Path(self.tmp.name) / "home"
        server = build_server(self.ex, client="codex", home=home)
        self.assertTrue(asyncio.run(server.call_tool("task_resume", {"task_id": tid})))

        # `hl approve --task <id>` displays provenance and revocation warning on stderr.
        approve_out, approve_err = self._cli("approve", "--task", tid)
        approved = json.loads(approve_out)
        self.assertEqual(approved["state"], "queued")
        self.assertIn(self.run_id, approve_err)
        self.assertIn(work_a["digest"], approve_err)
        self.assertIn("revoked", approve_err.lower())

        # Claim -> modify -> submit -> `hl review` also surfaces provenance and revocation warning.
        claimed = self.ex.claim(tid, "codex")
        self.src_file.write_text("VALUE = 2\n", encoding="utf-8")
        self.ex.submit(tid, claimed["claim"], "updated module")

        checks = self.ex.review_checks(self.ex.get(tid))
        self.assertIn("linked_verification_revoked", checks["team_provenance"]["warnings"])

        review_out, review_err = self._cli(
            "review", "--task", tid, "--verdict", "accepted", "--evidence", "manually rechecked"
        )
        self.assertEqual(json.loads(review_out)["state"], "accepted")
        self.assertIn(self.run_id, review_err)
        self.assertIn("revoked", review_err.lower())

    def test_stage3_boundary_mcp_cannot_create_or_approve_team_drafts(self):
        home = Path(self.tmp.name) / "home"
        server = build_server(self.ex, client="codex", home=home)
        names = {t.name for t in asyncio.run(server.list_tools())}
        for forbidden in ("team_draft", "approve_task", "task_approve", "task_review"):
            self.assertNotIn(forbidden, names)


if __name__ == "__main__":
    unittest.main()
