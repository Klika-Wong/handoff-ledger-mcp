"""Local memory contract tests. The CI roles demo covers actual concurrent stdio."""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp.agent_memory import binding, client_store
from handoff_ledger_mcp.cli import _approve_memory_entry, _config_snippet, main
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.memory_flow import MemoryFlow, MemoryFlowError
from handoff_ledger_mcp.recall import proposal_hints, recall, report
from handoff_ledger_mcp.server import build_server


class Registry:
    def __init__(self, *args, **kwargs):
        self.tools = {}

    def tool(self, *, annotations=None):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


class MemoryRoles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.repo = self.home / "first"
        self.repo.mkdir()
        self.ex = Exchange(self.repo)
        self.m = MemoryFlow(self.repo)

    def tools(self, role="review", task=None, agent="host"):
        with patch("handoff_ledger_mcp.server._load_mcp_server_class", return_value=Registry), \
                patch("handoff_ledger_mcp.server._load_tool_error_class", return_value=ValueError):
            return build_server(self.ex, client=agent, home=self.home, instance=role,
                                archive_task=task).tools

    def add(self, title, body, kind="fact", *, pin=False, active=True):
        e = self.m.append_event("writer", "propose", kind, dict(title=title, body=body))
        eid = e["entry_id"]
        if active:
            _approve_memory_entry(self.m, eid, "demo")
        if pin:
            self.m.append_event("demo", "pin", kind, {}, entry_id=eid)
        return eid

    def cli(self, repo, *args, ok=True):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = main(["--project", str(repo), "--home", str(self.home), "memory", *args])
        self.assertEqual(rc == 0, ok)
        return json.loads(out.getvalue()) if ok else None

    def test_binding_and_generated_config(self):
        for name in ("", "../a", "x:y", "Review", "a/b", "a" * 49):
            with self.assertRaises(ValueError):
                binding("host", name)
        with self.assertRaises(ValueError):
            binding(None, "writer")
        for fmt in ("claude-code", "opencode", "codex", "gemini-cli", "cursor"):
            config = _config_snippet(self.repo, "host", fmt, instance="review", archive_task="one")
            for arg in ("--archive-task", "--instance", "review", "one"):
                self.assertIn(arg, str(config))
        self.assertNotIn("--instance", str(_config_snippet(self.repo, "host", "codex")))

    def test_private_scope_survives_restart(self):
        self.tools()["private_note"]("draft", "not project context")
        self.assertEqual(self.tools()["private_recall"]()["total"], 1)
        for agent, role in (("host", None), ("host", "author"), ("peer", "review")):
            self.assertEqual(self.tools(role, agent=agent)["private_recall"]()["total"], 0)
        self.assertEqual(self.m.feed("other")["count"], 0)
        self.assertNotIn("private_note", self.tools(None, agent=None))
        self.assertEqual(client_store(self.repo, "host", home=self.home).query()["total"], 0)

    def test_task_guard_on_all_archive_tools(self):
        one, two = self.tools(task="one"), self.tools(task="two")
        block = one["context_capture"]("scoped")["id"]
        self.assertEqual(one["context_expand"](block)["content"], "scoped")
        self.assertEqual(two["context_status"]()["total_blocks"], 0)
        self.assertEqual(two["context_search"]("scoped"), [])
        for name, args in (("context_capture", ("abc",)), ("context_search", ("scoped",)),
                           ("context_compress", ([block], "summary")), ("context_expand", (block,)),
                           ("context_status", ())):
            with self.assertRaises(ValueError):
                two[name](*args, task_id="one")
            with self.assertRaises(ValueError):
                self.tools()[name](*args)
        with self.assertRaises(ValueError):
            two["context_expand"](block, recursive=True)
        with self.assertRaises(ValueError):
            two["context_compress"]([block], "summary")
        self.assertEqual(len(self.tools(None)["context_search"]("scoped")), 1)
        self.assertEqual(self.tools()["context_status"](task_id="two")["total_blocks"], 0)

    def test_cursor_ack_does_not_swallow_late_arrivals(self):
        one, two = self.tools()["memory_feed"], self.tools("peer")["memory_feed"]
        self.add("First", "a", active=False)
        seq = one("slot", advance=False)["next_cursor"]
        self.add("Later", "b", active=False)
        after = one("slot", advance=False, ack_seq=seq)
        self.assertEqual([r["seq"] for r in after["events"]], [2])
        self.assertEqual(self.tools()["memory_feed"]("slot")["count"], 1)
        self.assertEqual(two("slot")["count"], 2)
        self.assertEqual(self.tools(None)["memory_feed"]("slot")["count"], 2)
        for value in (-1, 0, 3, True):
            with self.assertRaises(ValueError):
                one("slot", advance=False, ack_seq=value)
        with self.assertRaises(ValueError):
            one("slot", ack_seq=2)

    def test_decision_survives_pin_churn_and_budget(self):
        key = self.add("Operator", "approved", "decision")
        self.add("Unconfirmed", "pending", "decision", active=False)
        for i in range(10):
            self.add("pin " + str(i), "content", pin=True)
        view = recall(self.m, 10)
        self.assertEqual(len(view["pinned_memory"]), 5)
        self.assertEqual([e["id"] for e in view["decisions"]], [key])
        self.assertEqual(view["decisions"][0]["body"], "approved")
        self.assertLessEqual(sum(len(r["body"]) for r in view["decisions"] + view["pinned_memory"]), 10)
        empty = recall(self.m, 0)
        self.assertEqual(empty["decisions"][0]["body"], "")
        self.assertEqual(empty["pinned_memory"], [])
        self.assertEqual(self.tools()["memory_search"](entry_id=key)["entries"][0]["body"], "approved")

    def test_critical_overflow_and_relevance(self):
        for i in range(7):
            self.add(f"key {i}", "only needle" if i == 0 else "option", "agreement")
        view = recall(self.m, 240, "needle")
        self.assertEqual(view["decisions_omitted"], 2)
        self.assertEqual(view["decisions"][0]["title"], "key 0")
        lookup = self.tools()["memory_search"]
        page = lookup(decisions_only=True, limit=5)
        self.assertEqual(page["next_offset"], 5)
        self.assertEqual(len(lookup(decisions_only=True, offset=5)["entries"]), 2)
        with self.assertRaises(ValueError):
            lookup(decisions_only=True, stage="candidate")

    def test_deduplicate_before_limiting(self):
        self.add("Important", "older", pin=True)
        for _ in range(6):
            self.add("Newer", "same", pin=True)
        self.assertEqual(len(recall(self.m, 240)["pinned_memory"]), 2)
        self.assertEqual(report(self.m, self.ex)["duplicate_entries"], 5)

    def test_pinned_rule_once(self):
        self.add("Pin", "once", "decision", pin=True)
        view = recall(self.m, 200)
        self.assertTrue(view["decisions"][0]["see_pin"])
        self.assertEqual(str(view).count("once"), 1)

    def test_relevance_conflicts_and_usage(self):
        tools = self.tools()
        key = self.add("归档范围", "分任务保存")
        self.add("Other", "outside")
        self.assertEqual(proposal_hints(self.m, "归档范围", "分任务保存", "fact")["duplicates"], [key])
        event = tools["memory_propose"]("fact", "  归档范围 ", "按项目保存")
        self.assertEqual(event["possible_conflicts"], [key])
        self.assertEqual(tools["memory_search"](entry_id=event["entry_id"])["total"], 0)
        brief = tools["project_brief"]("如何进行归档？")
        self.assertEqual([r["id"] for r in brief["related_memory"]], [key])
        self.assertEqual(brief["conflict_topics"], 0)
        _approve_memory_entry(self.m, event["entry_id"], "demo")
        self.assertEqual(recall(self.m, 240)["conflict_topics"], 1)
        stats = self.cli(self.repo, "report")
        self.assertEqual(stats["reads"]["project_brief"]["nonempty"], 1)
        self.assertNotIn("分任务保存", str(stats))

    def test_explicit_reuse_is_pending_and_never_overwrites(self):
        key = self.add("Rule", "local only", "decision")
        target = self.home / "second"
        target.mkdir()
        result = self.cli(self.repo, "export", key, "--pool", "public")
        self.cli(self.repo, "export", key, "--pool", "public", ok=False)
        self.cli(target, "reuse", result["path"], "--pool", "public")
        other = MemoryFlow(target)
        self.assertEqual(other.query(stage="active")["total"], 0)
        self.assertEqual(other.query(stage="candidate")["total"], 1)
        self.assertEqual(recall(other, 240)["decisions"], [])
        self.cli(target, "reuse", "../other", "--pool", "public", ok=False)

    def test_refuse_candidate_or_sensitive_export(self):
        key = self.add("Draft", "not approved", active=False)
        self.cli(self.repo, "export", key, "--pool", "public", ok=False)
        key = self.add("Sample", "path /home/example/source.txt")
        self.cli(self.repo, "export", key, "--pool", "public", ok=False)

    def test_only_candidates_can_be_reviewed(self):
        key = self.add("Rule", "draft", "decision", active=False)
        self.cli(self.repo, "reject", key)
        self.cli(self.repo, "approve", key, ok=False)
        approved = self.add("Rule", "approved", "decision")
        self.cli(self.repo, "reject", approved, ok=False)
        self.assertEqual(self.m.get_entry(approved)["stage"], "active")
        self.assertEqual(self.m.get_entry(key)["stage"], "rejected")

    def test_reuse_rejects_sensitive_nested_metadata_before_writing(self):
        pool = self.home / "pools" / "public"
        pool.mkdir(parents=True)
        (pool / "clean.md").write_text("Sample", encoding="utf-8")
        item = dict(title="Fixture", body="data", extras=[dict(access_token="<REDACTED>")])
        (pool / "unsafe.json").write_text(json.dumps(item), encoding="utf-8")
        self.cli(self.repo, "reuse", "clean.md", "unsafe.json", "--pool", "public", ok=False)
        self.assertEqual(self.m.query()["total"], 0)

    def test_old_pin_can_return_by_relevance_and_distinct_kind_is_retained(self):
        old = self.add("needle", "older", pin=True)
        for i in range(4):
            self.add(str(i), "other", pin=True)
        fact = self.add("common", "same", pin=True)
        rule = self.add("common", "same", "decision")
        view = self.tools(None, agent=None)["project_brief"]("needle")
        self.assertIn(old, [r["id"] for r in view["related_memory"]])
        self.assertIn(fact, [r["id"] for r in view["pinned_memory"]])
        self.assertIn(rule, [r["id"] for r in view["decisions"]])
        self.assertEqual(self.ex.read_stats()["project_brief"]["calls"], 1)
        self.assertEqual(self.ex.memory_reads(), {})

    def test_recover_fsynced_event_after_interrupted_index_update(self):
        self.m.rebuild_index()
        with patch.object(self.m, "_version_control_commit", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.m.append_event("demo", "propose", "lesson", {"title": "saved", "body": "once"})
        restored = MemoryFlow(self.repo)
        self.assertEqual(restored.query(stage="candidate")["total"], 1)
        restored.append_event("demo", "propose", "fact", {"title": "next", "body": "ok"})
        self.assertEqual([e["seq"] for e in restored.feed("check")["events"]], [1, 2])

    def test_rebuild_and_consumed_grant(self):
        key = self.add("Rule", "Scope", "agreement", active=False)
        grant = self.m.issue_grant("confirm:" + key)["token"]
        self.m.append_event("review", "confirm", "agreement", {}, entry_id=key, grant_token=grant)
        with self.assertRaises(MemoryFlowError):
            self.m.append_event("review", "confirm", "agreement", {}, entry_id=key, grant_token=grant)
        self.assertEqual(self.m.rebuild_index()["counts"]["active"], 1)
        self.assertEqual(recall(self.m, 240)["decisions"][0]["id"], key)
