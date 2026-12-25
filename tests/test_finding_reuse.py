"""Two shared findings with separate sources: what a second agent can and cannot reuse."""
from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.resume import resume

EXPIRY, RETRY = "docs/expiry.md", "docs/retry.md"
SENTENCES = {EXPIRY: "Login expires after 60 seconds", RETRY: "Retry a failed login twice"}
FINDINGS = {EXPIRY: "Expiry is 60s", RETRY: "Two retries"}


class FindingReuseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "project"
        (self.root / "docs").mkdir(parents=True)
        (self.root / "login.py").write_text("ttl = 60\n", encoding="utf-8")
        for source, sentence in SENTENCES.items():
            (self.root / source).write_text(f"# Policy\n{sentence}.\n", encoding="utf-8")
        (self.root / "PROJECT_CONTEXT.md").write_text(
            f"### match: login\n- {EXPIRY}\n- {RETRY}\n", encoding="utf-8")
        self.a, self.b = Exchange(self.root), Exchange(self.root)
        self.task = self.enqueue("Check login policy")
        self.tid = self.task["id"]
        self.receipts = {source: self.read(self.a, source, "agent-a") for source in SENTENCES}

    def enqueue(self, goal):
        return self.a.enqueue("Login", goal, ["login.py"], ["Policy confirmed"])

    def read(self, ledger, source, reader):
        plan = ledger.context_plan(self.tid)
        digest = {s["path"]: s["sha256"] for s in plan["sources"]}[source]
        query = SENTENCES[source]
        return ledger.context_read(self.tid, source, digest, plan["brief_sha256"], reader=reader,
                                   window_options=dict(query=query, size=len(query)))

    def share(self, source):
        return self.a.context_share(
            self.tid, self.receipts[source]["read_id"], FINDINGS[source], reader="agent-a")

    def share_both(self):
        for source in SENTENCES:
            self.share(source)

    def findings(self, task_id=None):
        return {f["source"]: f for f in resume(self.b, task_id or self.tid)["evidence"]}

    def test_second_agent_traces_both_findings_without_reading_again(self):
        self.share_both()
        reads = self.b.context_history(self.tid)["loaded_total"]
        found = self.findings()
        self.assertEqual({s: f["finding"] for s, f in found.items()}, FINDINGS)
        current = {s["path"]: s["sha256"] for s in self.b.context_plan(self.tid)["sources"]}
        for source, finding in found.items():
            self.assertEqual(finding["author"], "agent-a")
            self.assertEqual(finding["read_id"], self.receipts[source]["read_id"])
            self.assertEqual(finding["sha256"], current[source])
            self.assertEqual((finding["line"], finding["last_line"]), (2, 2))
            text = (self.root / source).read_text(encoding="utf-8")
            self.assertEqual(text[finding["start"]:finding["end"]], SENTENCES[source])
            self.assertNotIn("text", finding)
        self.assertEqual(self.b.context_history(self.tid)["loaded_total"], reads)

    def test_changed_source_drops_only_its_own_finding(self):
        self.share_both()
        kept = self.findings()[RETRY]
        (self.root / EXPIRY).write_text("Login expires after 90 seconds.\n", encoding="utf-8")
        self.assertEqual(self.findings(), {RETRY: kept})
        # Still listed as a planned source, so the reader can tell what to read again.
        self.assertIn(EXPIRY, [s["path"] for s in self.b.context_plan(self.tid)["sources"]])
        with self.assertRaises(ValueError):
            self.share(EXPIRY)

    def test_missing_source_drops_only_its_own_finding(self):
        self.share_both()
        kept = self.findings()[RETRY]
        (self.root / EXPIRY).unlink()
        self.assertEqual(self.findings(), {RETRY: kept})
        plan = self.b.context_plan(self.tid)
        self.assertEqual([s["path"] for s in plan["sources"]], [RETRY])
        self.assertEqual([u["index"] for u in plan["unavailable"]], [0])

    def test_new_operator_goal_with_same_files_starts_without_findings(self):
        self.share_both()
        # A formal task keeps its approved goal, so a new direction is a new task.
        with self.assertRaisesRegex(ValueError, "approved specification"):
            self.a.set_direction(self.tid, "Raise the expiry", ["login.py"], ["Policy confirmed"])
        other = self.enqueue("Raise login expiry")
        self.assertEqual(self.findings(other["id"]), {})
        with self.assertRaises(ValueError):
            self.a.context_share(other["id"], self.receipts[EXPIRY]["read_id"], "Expiry is 60s",
                                 reader="agent-a")
        self.assertEqual(set(self.findings()), set(SENTENCES))

    def test_sharing_does_not_decide_approve_or_accept(self):
        self.a.task_handoff(self.tid, "Need a decision", files=["login.py"], author="agent-a",
                            progress={"question": "Keep the current expiry?"})
        before = resume(self.b, self.tid)
        self.share_both()
        after = resume(self.b, self.tid)
        self.assertEqual(len(after.pop("evidence")), 2)
        self.assertEqual(before.pop("evidence"), [])
        self.assertEqual(after, before)
        self.assertEqual(after["recommended_action"], "ask_human")
        self.assertNotIn("independent_evidence", after)
        self.assertEqual(self.b.get(self.tid), self.task)

    def test_handoffs_without_findings_stay_readable(self):
        self.a.task_handoff(self.tid, "Plain note", files=["login.py"], author="agent-a")
        self.a.task_handoff("quick", "Plain quick note", files=["login.py"], author="agent-a")
        self.assertEqual(resume(self.b, self.tid)["summary"], "Plain note")
        self.assertEqual(self.findings(), {})
        self.assertEqual(resume(self.b, "quick")["summary"], "Plain quick note")

    def test_example_reads_one_excerpt_instead_of_two(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "finding_reuse_demo.py"
        spec = importlib.util.spec_from_file_location("finding_reuse_demo", path)
        example = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(example)
        with redirect_stdout(io.StringIO()) as output:
            example.demo()
        self.assertIn("1 with the shared findings, 2 without", output.getvalue())


if __name__ == "__main__":
    unittest.main()
