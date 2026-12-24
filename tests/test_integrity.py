"""Regression cases for cross-task references, stale updates and recovery."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, MemoryFlow
from handoff_ledger_mcp.server import build_server


class Registry:
    def __init__(self, *args, **kwargs):
        self.tools = {}

    def tool(self, **kwargs):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        return register


class Integrity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.ex = Exchange(self.root)
        (self.root / "example.py").write_text("one", encoding="utf8")
        with patch("handoff_ledger_mcp.server._load_mcp_server_class", return_value=Registry), \
                patch("handoff_ledger_mcp.server._load_tool_error_class", return_value=ValueError):
            self.tools = build_server(self.ex, client="codex", home=self.root).tools
        self.note = self.tools["task_handoff"]
        self.resume = self.tools["task_resume"]

    def memory(self, task, code):
        self.tools["memory_propose"]("fact", "audit", "ticket " + code,
                                     task_id=task, identifiers=[code])
        result = self.tools["memory_search"]("audit", stage="candidate", task_id=task)
        self.assertEqual(result["total"], 1)
        entry = result["entries"][0]
        return dict(entry_id=entry["id"], seq=entry["seq"], quote=code)

    def test_full_resume_including_budget_zero(self):
        body = "长" * 3996 + "tail"
        self.note("A", body)
        self.assertEqual(self.resume("A", remaining_chars=0)["summary"], body)
        self.assertFalse(self.resume("A")["summary_truncated"])

    def test_scoped_search_and_recall(self):
        first = self.memory("A", "FIRST0001")
        second = self.memory("AX", "OTHER0002")
        search = self.tools["memory_search"]
        self.assertEqual(search(entry_id=first["entry_id"], stage="", task_id="AX")["total"], 0)
        self.assertEqual(search("audit", stage="candidate")["total"], 0)
        m = MemoryFlow(self.root)
        for ref in (first, second):
            m.append_event("reviewer", "confirm", "fact", {}, entry_id=ref["entry_id"])
        self.note("A", "audit")
        rows = self.resume("A")["related_memory"]
        self.assertEqual([r["id"] for r in rows], [first["entry_id"]])
        self.assertEqual(rows[0]["task_id"], "A")

    def test_reject_cross_task_and_stale_references(self):
        ref = self.memory("A", "FIRST0001")
        other = self.memory("AX", "OTHER0002")
        for bad in [other, dict(ref, seq=999), dict(ref, quote="invented")]:
            with self.assertRaises(ValueError):
                self.note("A", "FIRST0001", memory_refs=[bad])
        with self.assertRaisesRegex(ValueError, "foreign"):
            self.note("A", "review", progress={"done": "OTHER0002"})
        self.assertEqual(self.note("A")["revision"], 0)
        self.note("A", "FIRST0001", memory_refs=[ref])
        self.assertEqual(self.resume("A")["memory_refs"], [ref])
        with self.assertRaises(ValueError):
            self.note("A", "different", 1, memory_refs=[ref])
        MemoryFlow(self.root).append_event("reviewer", "reject", "fact", {}, entry_id=ref["entry_id"])
        with self.assertRaises(ValueError):
            self.note("A", "FIRST0001", 1, memory_refs=[ref])
        self.assertEqual(self.note("A")["revision"], 1)

    def test_stale_additions_not_replacements(self):
        self.note("A", "base", progress={"goal": "audit"})
        def add(n):
            return self.note("A", "delta-" + str(n), 1, append=True,
                             progress={"done": "done-" + str(n)})
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(x["revision"] for x in pool.map(add, range(4))), [2, 3, 4, 5])
        cur = self.resume("A")
        self.assertEqual(cur["appended_from"], 1)
        self.assertEqual(cur["progress"]["goal"], "audit")
        self.assertEqual(set(cur["summary"].splitlines()), {"base", "delta-0", "delta-1", "delta-2", "delta-3"})
        self.assertEqual(len(cur["progress"]["done"].splitlines()), 4)
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.note("A", "replace", 1)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            add(0)

    def test_overlapping_decisions_and_overflow_do_not_write(self):
        self.note("A", "base")
        self.note("A", "change", 1, append=True, progress={"decisions": "yes"})
        with self.assertRaisesRegex(ValueError, "concurrent"):
            self.note("A", "addition", 1, append=True, progress={"decisions": "no"})
        with self.assertRaises(ValueError):
            self.note("A", "z" * 4000, 2, append=True)
        self.assertEqual(self.note("A")["revision"], 2)

    def test_restore_is_forward_only_and_captures_new_evidence(self):
        self.note("A", "correct", files=["example.py"], progress={"done": "one"},
                  checks=[{"command": "test", "exit_code": 0}])
        self.note("A", "mistake", 1)
        (self.root / "example.py").write_text("two", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.note("A", revision=1, restore_revision=1)
        for args in [dict(restore_revision=2), dict(restore_revision=1, summary="override"),
                     dict(restore_revision=1, at_revision=1), dict(restore_revision=1, history=True)]:
            with self.assertRaises(ValueError):
                self.note("A", revision=2, **args)
        n = self.note("A", revision=2, restore_revision=1, files=["example.py"])
        self.assertEqual((n["revision"], n["restored_from"], n["summary"]), (3, 1, "correct"))
        self.assertEqual(n["checks"], [])
        self.assertTrue(n["receipt"]["verified"])
        self.assertEqual(self.resume("A")["progress"], {"done": "one"})
        self.assertFalse(self.note("A", at_revision=1)["receipt"]["verified"])
        self.assertEqual(self.note("A", at_revision=2)["summary"], "mistake")
        with self.assertRaisesRegex(ValueError, "restored"):
            self.note("A", "late writer", 2, append=True)

    def test_independent_catchup_and_full_retrieval(self):
        for i in range(6):
            self.note("A", "r" + str(i + 1), i)
        self.note("AX", "another note")
        self.memory("AX", "OTHER0002")
        for i in range(5):
            self.tools["memory_propose"]("fact", "item" + str(i), str(i) * 3200, task_id="A")
        first = self.resume("A", since_revision=0, after_seq=0)
        c, m = first["changes"], first["task_memory"]
        self.assertTrue(c["has_more"] and m["has_more"])
        self.assertEqual([x["revision"] for x in c["items"]], [1, 2, 3])
        clipped = m["items"][-1]
        self.assertTrue(clipped["truncated"])
        exact = self.tools["memory_search"](task_id="A", stage="candidate", entry_id=clipped["entry_id"])
        self.assertEqual(len(exact["entries"][0]["body"]), 3200)
        second = self.resume("A", since_revision=c["next_revision"], after_seq=m["next_seq"])
        self.assertEqual([x["revision"] for x in second["changes"]["items"]], [4, 5, 6])
        self.assertFalse(second["task_memory"]["has_more"])
        self.assertEqual(len(second["task_memory"]["items"]), 1)
        self.assertEqual(first["changes"], self.resume("A", since_revision=0)["changes"])
        with self.assertRaises(ValueError):
            self.resume("A", since_revision=7)

    def test_task_feed_keeps_confirmation_on_original_task(self):
        a = self.memory("A", "FIRST0001")
        self.memory("AX", "OTHER0002")
        MemoryFlow(self.root).append_event("operator", "confirm", "fact", {}, entry_id=a["entry_id"])
        feed = self.tools["memory_feed"]
        self.assertEqual(feed("inbox")["count"], 0)
        self.assertEqual(feed("inbox", task_id="AX")["count"], 1)
        rows = feed("inbox", task_id="A")["events"]
        self.assertEqual([r["entry_id"] for r in rows], [a["entry_id"], a["entry_id"]])
        self.assertEqual(feed("inbox", task_id="A")["count"], 0)

    def test_foreign_search_match_cannot_suppress_local_fallback(self):
        self.tools["memory_propose"]("fact", "same", "preflight", task_id="A")
        self.tools["memory_propose"]("fact", "same", "flight", task_id="AX")
        result = self.tools["memory_search"]("flight", stage="candidate", task_id="A", limit=1)
        self.assertEqual([r["body"] for r in result["entries"]], ["preflight"])

    def test_append_carries_citations_and_never_replays_a_block(self):
        ref = self.memory("A", "FIRST0001")
        self.note("A", "FIRST0001", memory_refs=[ref])
        self.note("A", "one\ntwo", 1, append=True)
        self.note("A", "three", 1, append=True)
        self.assertEqual(self.resume("A")["memory_refs"], [ref])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.note("A", "one\ntwo", 1, append=True)

    def test_identifier_is_literal_and_does_not_block_longer_codes(self):
        self.memory("A", "FIRST0001")
        self.note("B", "FIRST00012")
        with self.assertRaisesRegex(ValueError, "foreign"):
            self.note("B", "value=FIRST0001", 1)
        with self.assertRaisesRegex(ValueError, "codes copied"):
            self.tools["memory_propose"]("fact", "name", "other", task_id="B",
                                         identifiers=["MISSING12"])
