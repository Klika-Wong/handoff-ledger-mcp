"""Protocol-layer regression tests for Issue #14 Stage 2 evidence-backed finding reuse."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.resume import resume
from handoff_ledger_mcp.server import build_server

EXPIRY = "docs/expiry.md"
RETRY = "docs/retry.md"
SENTENCES = {
    EXPIRY: "Login expires after 60 seconds",
    RETRY: "Retry a failed login twice",
}


class FindingReuseProtocolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "project"
        self.home = Path(folder.name).resolve() / "home"
        (self.root / "docs").mkdir(parents=True)
        (self.root / "login.py").write_text("ttl = 60\n", encoding="utf-8")
        for source, sentence in SENTENCES.items():
            (self.root / source).write_text(f"# Policy\n{sentence}.\n", encoding="utf-8")
        (self.root / "PROJECT_CONTEXT.md").write_text(
            f"# Context\n### match: login\n- {EXPIRY}\n- {RETRY}\n",
            encoding="utf-8",
        )
        self.a = Exchange(self.root)
        self.b = Exchange(self.root)
        self.task = self.a.enqueue("Login", "Check login policy", ["login.py"], ["Policy confirmed"])
        self.tid = self.task["id"]

    def read_window(self, ledger, task_id, source, reader, query=None):
        plan = ledger.context_plan(task_id)
        digest = {s["path"]: s["sha256"] for s in plan["sources"]}[source]
        q = SENTENCES[source] if query is None else query
        return ledger.context_read(
            task_id,
            source,
            digest,
            plan["brief_sha256"],
            window_options=dict(query=q, size=max(1, len(q))),
            reader=reader,
        )

    def test_valid_and_recheck_findings_distinguish_changed_and_missing_sources(self):
        r_exp = self.read_window(self.a, self.tid, EXPIRY, "agent-a")
        r_ret = self.read_window(self.a, self.tid, RETRY, "agent-a")
        self.a.context_share(self.tid, r_exp["read_id"], "Expiry is 60s", reader="agent-a")
        self.a.context_share(self.tid, r_ret["read_id"], "Two retries", reader="agent-a")

        live = resume(self.b, self.tid)
        self.assertEqual(len(live["evidence"]), 2)
        self.assertEqual(live["evidence_recheck"], [])
        self.assertNotIn("evidence_recheck_required", live["warnings"])
        for item in live["evidence"]:
            self.assertEqual(item["status"], "valid")
            self.assertEqual(item["freshness"], "source_unchanged")
            self.assertEqual(item["verification_status"], "agent_claim")
            self.assertEqual(len(item["applicable_revision"]), 64)
            self.assertEqual(len(item["sources"]), 1)
            self.assertEqual(item["sources"][0]["source"], item["source"])

        # Change only docs/expiry.md: expiry finding is flagged for recheck, retry stays valid.
        (self.root / EXPIRY).write_text("# Policy\nLogin expires after 90 seconds.\n", encoding="utf-8")
        after_edit = resume(self.b, self.tid)
        self.assertEqual([f["source"] for f in after_edit["evidence"]], [RETRY])
        self.assertEqual(len(after_edit["evidence_recheck"]), 1)
        flagged = after_edit["evidence_recheck"][0]
        self.assertEqual(flagged["source"], EXPIRY)
        self.assertEqual(flagged["status"], "recheck")
        self.assertEqual(flagged["freshness"], "stale")
        self.assertEqual(flagged["verification_status"], "agent_claim")
        self.assertEqual(flagged["recheck_reason"], "source_changed")
        self.assertEqual(flagged["changed_sources"], [EXPIRY])
        self.assertNotEqual(flagged["current_sha256"], flagged["sha256"])
        self.assertIn("evidence_recheck_required", after_edit["warnings"])

        # Delete docs/expiry.md: flagged as source_missing while retry still survives.
        (self.root / EXPIRY).unlink()
        after_delete = resume(self.b, self.tid)
        self.assertEqual([f["source"] for f in after_delete["evidence"]], [RETRY])
        self.assertEqual(len(after_delete["evidence_recheck"]), 1)
        missing = after_delete["evidence_recheck"][0]
        self.assertEqual(missing["recheck_reason"], "source_missing")
        self.assertEqual(missing["missing_sources"], [EXPIRY])
        self.assertNotIn("current_sha256", missing)

        # Author can still retract a stale finding after its source disappeared; others cannot.
        with self.assertRaises(ValueError):
            self.a.context_share(self.tid, r_exp["read_id"], "", reader="agent-b")
        retracted = self.a.context_share(self.tid, r_exp["read_id"], "", reader="agent-a")
        self.assertFalse(retracted["shared"])
        after_retract = resume(self.b, self.tid)
        self.assertEqual([f["source"] for f in after_retract["evidence"]], [RETRY])
        self.assertEqual(after_retract["evidence_recheck"], [])
        self.assertNotIn("evidence_recheck_required", after_retract["warnings"])

    def test_brief_change_and_task_recovery_flag_recheck(self):
        r_exp = self.read_window(self.a, self.tid, EXPIRY, "agent-a")
        self.a.context_share(self.tid, r_exp["read_id"], "Expiry is 60s", reader="agent-a")

        # Edit PROJECT_CONTEXT.md brief -> brief_changed.
        (self.root / "PROJECT_CONTEXT.md").write_text(
            f"# Context v2\n### match: login\n- {EXPIRY}\n- {RETRY}\n",
            encoding="utf-8",
        )
        plan = self.b.context_plan(self.tid)
        self.assertEqual(plan["evidence"], [])
        self.assertEqual(len(plan["evidence_recheck"]), 1)
        self.assertEqual(plan["evidence_recheck"][0]["recheck_reason"], "brief_changed")

        # Share fresh finding under v2 brief, then recover task -> task_scope_changed.
        r_exp2 = self.read_window(self.a, self.tid, EXPIRY, "agent-a")
        self.a.context_share(self.tid, r_exp2["read_id"], "Expiry is 60s v2", reader="agent-a")
        self.a.claim(self.tid, "agent-a")
        self.a.recover(self.tid, "worker interrupted")
        resumed = resume(self.b, self.tid)
        self.assertEqual(resumed["evidence"], [])
        self.assertEqual(resumed["evidence_recheck"][0]["recheck_reason"], "task_scope_changed")
        self.assertIn("current_revision", resumed["evidence_recheck"][0])
        self.assertIn("evidence_recheck_required", resumed["warnings"])

    def test_directed_topic_direction_change_flags_findings_and_preserves_boundaries(self):
        topic = "login-policy"
        self.a.set_direction(topic, "Check login policy", ["login.py"], ["Policy confirmed"])
        r_exp = self.read_window(self.a, topic, EXPIRY, "agent-a")
        r_ret = self.read_window(self.a, topic, RETRY, "agent-a")
        self.a.context_share(topic, r_exp["read_id"], "Expiry is 60s", reader="agent-a")
        self.a.context_share(topic, r_ret["read_id"], "Two retries", reader="agent-a")

        initial = resume(self.b, topic)
        self.assertEqual(len(initial["evidence"]), 2)
        self.assertEqual(initial["evidence_recheck"], [])
        self.assertEqual(initial["evidence"][0]["applicable_revision"], "direction:1")

        # Pending unapproved proposal does NOT alter approved scope or invalidate existing findings.
        proposal = dict(
            field="goal",
            proposed="Raise login expiry to 90s",
            reason="Match new product requirement",
            risk="Changes login timeout",
        )
        self.a.task_handoff(
            topic,
            "Proposed goal update",
            0,
            "agent-a",
            files=["login.py"],
            direction_revision=1,
            proposal=proposal,
        )
        pending = resume(self.b, topic)
        self.assertEqual(len(pending["evidence"]), 2)
        self.assertEqual(pending["evidence_recheck"], [])
        self.assertIsNotNone(pending["direction"]["pending"])

        # Operator accepts the direction change -> old findings move to evidence_recheck.
        self.a.decide_direction(topic, 2, "accepted", "Raise expiry to 90s")
        after_dir = resume(self.b, topic)
        self.assertEqual(after_dir["direction"]["revision"], 3)
        self.assertEqual(after_dir["evidence"], [])
        self.assertEqual(len(after_dir["evidence_recheck"]), 2)
        for item in after_dir["evidence_recheck"]:
            self.assertEqual(item["recheck_reason"], "direction_changed")
            self.assertEqual(item["applicable_revision"], "direction:1")
            self.assertEqual(item["current_revision"], "direction:3")
            self.assertEqual(item["verification_status"], "agent_claim")
        self.assertIn("evidence_recheck_required", after_dir["warnings"])

        # Stale receipt from direction:1 cannot be re-shared under direction:3.
        with self.assertRaises(ValueError):
            self.a.context_share(topic, r_exp["read_id"], "Still 60s", reader="agent-a")

        # Different directed topic with identical filenames has no shared findings.
        other_topic = "login-other"
        self.a.set_direction(other_topic, "Check login policy", ["login.py"], ["Policy confirmed"])
        other_resumed = resume(self.b, other_topic)
        self.assertEqual(other_resumed["evidence"], [])
        self.assertEqual(other_resumed["evidence_recheck"], [])
        with self.assertRaises(ValueError):
            self.a.context_share(other_topic, r_exp["read_id"], "Cross-topic", reader="agent-a")

    def test_multi_source_finding_recheck_and_validation(self):
        r_exp = self.read_window(self.a, self.tid, EXPIRY, "agent-a")
        r_ret = self.read_window(self.a, self.tid, RETRY, "agent-a")
        r_other_agent = self.read_window(self.b, self.tid, RETRY, "agent-b")

        # Reject invalid supporting_read_ids shapes, duplicates, self-reference, cross-owner.
        for bad in (
            r_ret["read_id"],  # not a list
            [r_exp["read_id"]],  # duplicates primary read_id
            [r_ret["read_id"], r_ret["read_id"]],  # duplicate entries
            ["a" * 32, "b" * 32, "c" * 32, "d" * 32],  # > 3 supporting receipts
            [r_other_agent["read_id"]],  # belongs to agent-b, not agent-a
        ):
            with self.assertRaises(ValueError):
                self.a.context_share(
                    self.tid,
                    r_exp["read_id"],
                    "Combined policy",
                    reader="agent-a",
                    supporting_read_ids=bad,
                )

        # Share one combined finding resting on BOTH files, plus one single-source finding on retry.
        shared = self.a.context_share(
            self.tid,
            r_exp["read_id"],
            "Login allows 60s expiry with 2 retries",
            reader="agent-a",
            supporting_read_ids=[r_ret["read_id"]],
        )
        self.assertTrue(shared["shared"])
        self.assertEqual(shared["supporting_read_ids"], [r_ret["read_id"]])
        self.assertEqual(shared["verification_status"], "agent_claim")

        r_ret_only = self.read_window(self.a, self.tid, RETRY, "agent-a")
        self.a.context_share(self.tid, r_ret_only["read_id"], "Retry limit is 2", reader="agent-a")

        both_valid = resume(self.b, self.tid)
        self.assertEqual(len(both_valid["evidence"]), 2)
        combined = next(f for f in both_valid["evidence"] if len(f["sources"]) == 2)
        self.assertEqual([s["source"] for s in combined["sources"]], [EXPIRY, RETRY])

        # Edit ONLY docs/expiry.md: the combined finding moves to evidence_recheck, while
        # the retry-only finding remains valid.
        (self.root / EXPIRY).write_text("# Policy\nLogin expires after 90 seconds.\n", encoding="utf-8")
        after_edit = resume(self.b, self.tid)
        self.assertEqual([f["finding"] for f in after_edit["evidence"]], ["Retry limit is 2"])
        self.assertEqual(len(after_edit["evidence_recheck"]), 1)
        stale = after_edit["evidence_recheck"][0]
        self.assertEqual(stale["finding"], "Login allows 60s expiry with 2 retries")
        self.assertEqual(stale["recheck_reason"], "source_changed")
        self.assertEqual(stale["changed_sources"], [EXPIRY])
        self.assertEqual([s["source"] for s in stale["sources"]], [EXPIRY, RETRY])

    def test_legacy_task_windows_without_meta_table_remain_readable(self):
        r_exp = self.read_window(self.a, self.tid, EXPIRY, "agent-a")
        self.a.context_share(self.tid, r_exp["read_id"], "Legacy finding", reader="agent-a")
        with self.a.connect() as db:
            db.execute("DROP TABLE task_finding_meta")
        resumed = resume(self.b, self.tid)
        self.assertEqual(len(resumed["evidence"]), 1)
        item = resumed["evidence"][0]
        self.assertEqual(item["finding"], "Legacy finding")
        self.assertEqual(item["status"], "valid")
        self.assertEqual(item["verification_status"], "agent_claim")
        self.assertEqual(len(item["applicable_revision"]), 64)

        (self.root / EXPIRY).write_text("# Policy\nChanged legacy source.\n", encoding="utf-8")
        stale = resume(self.b, self.tid)
        self.assertEqual(stale["evidence"], [])
        self.assertEqual(stale["evidence_recheck"][0]["recheck_reason"], "source_changed")

    def test_mcp_end_to_end_multi_source_and_recheck_without_granting_permission(self):
        srv_a = build_server(self.a, client="agent-a", home=self.home)
        srv_b = build_server(self.b, client="agent-b", home=self.home)

        def call(server, name, args):
            raw = asyncio.run(server.call_tool(name, args))
            if isinstance(raw, tuple):
                _, payload = raw
                if isinstance(payload, dict) and "result" in payload:
                    return payload["result"]
                return payload
            if hasattr(raw, "structuredContent") and raw.structuredContent is not None:
                sc = raw.structuredContent
                return sc["result"] if isinstance(sc, dict) and "result" in sc else sc
            if isinstance(raw, list) and raw:
                return json.loads(raw[0].text)
            return json.loads(raw.content[0].text)

        # Agent A also saves a private note; Agent B must never see it during resume.
        call(srv_a, "private_note", dict(title="Scratch", body="private-scratch-only-for-agent-a"))
        plan = call(srv_a, "context_plan", dict(task_id=self.tid))
        digests = {s["path"]: s["sha256"] for s in plan["sources"]}
        w1 = call(
            srv_a,
            "context_window",
            dict(
                task_id=self.tid,
                source=EXPIRY,
                source_sha256=digests[EXPIRY],
                brief_sha256=plan["brief_sha256"],
                query=SENTENCES[EXPIRY],
                size=len(SENTENCES[EXPIRY]),
            ),
        )
        w2 = call(
            srv_a,
            "context_window",
            dict(
                task_id=self.tid,
                source=RETRY,
                source_sha256=digests[RETRY],
                brief_sha256=plan["brief_sha256"],
                query=SENTENCES[RETRY],
                size=len(SENTENCES[RETRY]),
            ),
        )
        call(
            srv_a,
            "context_share",
            dict(
                task_id=self.tid,
                read_id=w1["read_id"],
                finding="Expiry 60s + 2 retries",
                supporting_read_ids=[w2["read_id"]],
            ),
        )

        # Agent B resumes via MCP: sees the finding, zero private notes, task still queued.
        res_ok = call(srv_b, "task_resume", dict(task_id=self.tid))
        self.assertNotIn("private-scratch-only-for-agent-a", json.dumps(res_ok))
        self.assertEqual(res_ok["state"], "queued")
        self.assertNotIn("independent_evidence", res_ok)
        self.assertEqual(len(res_ok["evidence"]), 1)
        self.assertEqual(res_ok["evidence"][0]["verification_status"], "agent_claim")
        self.assertEqual(res_ok["evidence_recheck"], [])

        # Modify docs/retry.md: Agent B immediately gets an explicit recheck flag.
        (self.root / RETRY).write_text("# Policy\nRetry three times.\n", encoding="utf-8")
        res_stale = call(srv_b, "task_resume", dict(task_id=self.tid))
        self.assertEqual(res_stale["evidence"], [])
        self.assertEqual(len(res_stale["evidence_recheck"]), 1)
        self.assertEqual(res_stale["evidence_recheck"][0]["recheck_reason"], "source_changed")
        self.assertEqual(res_stale["evidence_recheck"][0]["changed_sources"], [RETRY])
        self.assertIn("evidence_recheck_required", res_stale["warnings"])
        self.assertEqual(self.b.get(self.tid)["state"], "queued")

    def test_evicted_supporting_receipt_fails_closed_as_recheck(self):
        r_exp = self.read_window(self.a, self.tid, EXPIRY, "agent-a")
        r_ret = self.read_window(self.a, self.tid, RETRY, "agent-a")
        self.a.context_share(
            self.tid,
            r_exp["read_id"],
            "Depends on both",
            reader="agent-a",
            supporting_read_ids=[r_ret["read_id"]],
        )
        # Simulate eviction of the supporting window row while primary row remains.
        with self.a.connect() as db:
            db.execute("DELETE FROM task_windows WHERE read_id=?", (r_ret["read_id"],))
        resumed = resume(self.b, self.tid)
        self.assertEqual(resumed["evidence"], [])
        self.assertEqual(len(resumed["evidence_recheck"]), 1)
        self.assertEqual(resumed["evidence_recheck"][0]["recheck_reason"], "supporting_receipt_missing")

    def test_ended_formal_task_and_undirected_topic_cannot_use_context(self):
        claim = self.a.claim(self.tid, "agent-a")["claim"]
        self.a.submit(self.tid, claim, "Done")
        self.a.review(self.tid, "accepted", "Checked")
        with self.assertRaises(ValueError):
            self.a.context_plan(self.tid)
        self.a.task_handoff("plain-topic", "Just a note", files=["login.py"])
        with self.assertRaises(ValueError):
            self.a.context_plan("plain-topic")


if __name__ == "__main__":
    unittest.main()
