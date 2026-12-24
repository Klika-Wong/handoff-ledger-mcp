"""Offline tests for bounded on-demand retrieval of omitted context (#10)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, MemoryFlow, hosts, schedules
from handoff_ledger_mcp.agent_memory import client_store
from handoff_ledger_mcp.peers import Listener, presence
from handoff_ledger_mcp.peer_context import (
    HISTORY_KEYS,
    OmittedContextReader,
    context,
    digest,
    encoded,
    memory_block,
    read_omitted,
)


def large_progress(prefix):
    return {
        key: (f"{prefix}_{key.upper()}_BEGIN " + "ß" * 900
              + f" {prefix}_{key.upper()}_MIDDLE " + '"quoted"\\path\n'
              + "x" * 900 + f" {prefix}_{key.upper()}_END")
        for key in ("goal", "done", "decisions", "attempts", "pending", "next")
    }


class TestOmittedContextRetrieval(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ex = Exchange(self.root)
        self.store = MemoryFlow(self.ex.project)

    def test_oversized_task_memory_markers_pagination_and_reasons(self):
        body = (
            "START_MARKER_001 "
            + ("alpha-block " * 3800)
            + "MIDDLE_MARKER_555 "
            + ("beta-block " * 3800)
            + "END_MARKER_999"
        )
        self.assertGreater(len(body), 80000)
        big = self.store.append_event(
            "tester",
            "import",
            "fact",
            {"scope": "task:north", "title": "Huge notes", "body": body},
        )
        self.store.append_event(
            "tester",
            "import",
            "decision",
            {"scope": "task:north", "title": "Core rule", "body": "Must keep decision inline"},
        )
        head = self.ex.task_handoff("north", "current note", 0, "tester", [])
        pkt = context(self.ex, "north", head["revision"], "task")
        ctx_hash = digest({k: v for k, v in pkt.items() if k not in HISTORY_KEYS})

        self.assertEqual(pkt["omitted_memory"], 1)
        self.assertEqual(len(pkt["omitted_memory_refs"]), 1)
        ref = pkt["omitted_memory_refs"][0]
        self.assertEqual(ref["ref"], f"memory:{big['entry_id']}")
        self.assertEqual(ref["reason"], "oversized_single_entry")
        self.assertEqual(ref["scope"], "task:north")

        reader = OmittedContextReader(
            self.ex,
            "north",
            mode="task",
            expected_revision=head["revision"],
            max_total_chars=8000,
            expected_context_hash=ctx_hash,
        )
        p1 = reader.read(ref["ref"], cursor=0, size=400, expected_seq=ref["seq"])
        self.assertIn("START_MARKER_001", p1["text"])
        self.assertTrue(p1["has_more"])
        self.assertEqual(p1["next_cursor"], 400)

        p2 = reader.read(ref["ref"], cursor=p1["next_cursor"], size=400, expected_seq=ref["seq"])
        self.assertEqual(p2["start"], 400)
        self.assertEqual(p2["end"], 800)

        mid = reader.read(ref["ref"], query="MIDDLE_MARKER_555", size=400, expected_seq=ref["seq"])
        self.assertTrue(mid["matched"])
        self.assertIn("MIDDLE_MARKER_555", mid["text"])
        self.assertGreater(mid["start"], 10000)

        end = reader.read(ref["ref"], query="END_MARKER_999", size=400, expected_seq=ref["seq"])
        self.assertTrue(end["matched"])
        self.assertIn("END_MARKER_999", end["text"])
        self.assertEqual(end["end"], len(body))
        self.assertFalse(end["has_more"])
        self.assertIsNone(end["next_cursor"])
        self.assertLessEqual(reader.used_chars, 8000)

    def test_oversized_history_beyond_20000_chars_and_pagination(self):
        rev = 0
        for idx in range(1, 10):
            body = (
                f"HIST_{idx}_BEGIN "
                + (f"entry-{idx}-payload " * 140)
                + f"HIST_{idx}_MID "
                + (f"tail-{idx}-payload " * 80)
                + f"HIST_{idx}_END"
            )
            rev = self.ex.task_handoff("north", body, rev, "tester", [])["revision"]
        head = self.ex.task_handoff("north", "latest head", rev, "tester", [])
        pkt = context(self.ex, "north", head["revision"], "task")
        self.assertGreater(pkt["omitted_history"], 0)
        self.assertTrue(pkt["omitted_history_refs"])

        omitted = pkt["omitted_history_refs"][0]
        self.assertEqual(omitted["source_type"], "history")
        self.assertIn(omitted["reason"], ("exceeds_history_budget", "compacted_history"))
        target_rev = omitted["revision"]

        p1 = read_omitted(
            self.ex,
            "north",
            mode="task",
            expected_revision=head["revision"],
            ref=omitted["ref"],
            cursor=0,
            size=500,
        )
        self.assertIn(f"HIST_{target_rev}_BEGIN", p1["text"])
        self.assertTrue(p1["has_more"])

        p2 = read_omitted(
            self.ex,
            "north",
            mode="task",
            expected_revision=head["revision"],
            ref=omitted["ref"],
            cursor=p1["next_cursor"],
            size=500,
        )
        self.assertEqual(p2["start"], p1["end"])

        mid = read_omitted(
            self.ex,
            "north",
            mode="task",
            expected_revision=head["revision"],
            ref=omitted["ref"],
            query=f"HIST_{target_rev}_MID",
            size=400,
        )
        self.assertIn(f"HIST_{target_rev}_MID", mid["text"])

        end = read_omitted(
            self.ex,
            "north",
            mode="task",
            expected_revision=head["revision"],
            ref=omitted["ref"],
            query=f"HIST_{target_rev}_END",
            size=400,
        )
        self.assertIn(f"HIST_{target_rev}_END", end["text"])
        self.assertFalse(end["has_more"])

    def test_context_mode_project_pins_and_operator_setting_enforced(self):
        pin = self.store.append_event(
            "tester",
            "import",
            "fact",
            {"scope": "project", "title": "Long shared policy", "body": "PIN_START " + ("policy " * 200) + "PIN_END"},
        )
        self.store.append_event("tester", "pin", "fact", {}, entry_id=pin["entry_id"])
        head = self.ex.task_handoff("north", "head", 0, "tester", [])

        # head mode returns empty context and rejects all omitted reads.
        self.assertEqual(context(self.ex, "north", head["revision"], "head"), {})
        with self.assertRaisesRegex(ValueError, "head"):
            OmittedContextReader(self.ex, "north", mode="head", expected_revision=head["revision"])
        with self.assertRaisesRegex(ValueError, "head"):
            read_omitted(
                self.ex,
                "north",
                mode="head",
                expected_revision=head["revision"],
                ref=f"pin:{pin['entry_id']}",
            )

        # task mode must never expose or read project pins.
        task_pkt = context(self.ex, "north", head["revision"], "task")
        self.assertEqual(task_pkt["omitted_project_refs"], [])
        with self.assertRaisesRegex(ValueError, "shared"):
            read_omitted(
                self.ex,
                "north",
                mode="task",
                expected_revision=head["revision"],
                ref=f"pin:{pin['entry_id']}",
            )

        # shared mode exposes the truncated pin ref and allows reading PIN_END.
        shared_pkt = context(self.ex, "north", head["revision"], "shared")
        self.assertEqual(len(shared_pkt["omitted_project_refs"]), 1)
        pin_ref = shared_pkt["omitted_project_refs"][0]
        self.assertEqual(pin_ref["reason"], "truncated_project_pin")
        page = read_omitted(
            self.ex,
            "north",
            mode="shared",
            expected_revision=head["revision"],
            ref=pin_ref["ref"],
            query="PIN_END",
            size=300,
        )
        self.assertIn("PIN_END", page["text"])

        # Unpinning immediately stops future pin reads.
        self.store.append_event("tester", "unpin", "fact", {}, entry_id=pin["entry_id"])
        with self.assertRaisesRegex(ValueError, "unpinned|withdrawn"):
            read_omitted(
                self.ex,
                "north",
                mode="shared",
                expected_revision=head["revision"],
                ref=pin_ref["ref"],
            )

    def test_sibling_topics_private_notes_stale_and_withdrawn_stop(self):
        north_entry = self.store.append_event(
            "tester",
            "import",
            "fact",
            {"scope": "task:north", "title": "North item", "body": "NORTH_BODY"},
        )
        sibling_entry = self.store.append_event(
            "tester",
            "import",
            "fact",
            {"scope": "task:north-2", "title": "North-2 item", "body": "SIBLING_BODY"},
        )
        candidate_entry = self.store.append_event(
            "tester",
            "propose",
            "fact",
            {"scope": "task:north", "title": "Unconfirmed", "body": "CANDIDATE_BODY"},
        )
        # Private note stored in the client partition must never be reachable.
        private_home = self.root / "private-home"
        priv = client_store(self.ex.project, "codex", home=private_home)
        priv_entry = priv.append_event(
            "codex",
            "propose",
            "fact",
            {"scope": "private", "title": "Secret scratch", "body": "PRIVATE_NOTE_BODY"},
        )

        h1 = self.ex.task_handoff("north", "v1", 0, "tester", [])
        self.ex.task_handoff("north-2", "sibling v1", 0, "tester", [])
        pkt = context(self.ex, "north", h1["revision"], "shared")
        ctx_hash = digest({k: v for k, v in pkt.items() if k not in HISTORY_KEYS})

        # Identical-looking sibling topic rejected.
        with self.assertRaisesRegex(ValueError, "outside approved scope"):
            read_omitted(
                self.ex,
                "north",
                mode="shared",
                expected_revision=h1["revision"],
                ref=f"memory:{sibling_entry['entry_id']}",
            )
        # Unconfirmed candidate rejected.
        with self.assertRaisesRegex(ValueError, "not active|withdrawn"):
            read_omitted(
                self.ex,
                "north",
                mode="shared",
                expected_revision=h1["revision"],
                ref=f"memory:{candidate_entry['entry_id']}",
            )
        # Private note unreachable (never opens client store).
        with self.assertRaisesRegex(ValueError, "not found|private"):
            read_omitted(
                self.ex,
                "north",
                mode="shared",
                expected_revision=h1["revision"],
                ref=f"memory:{priv_entry['entry_id']}",
            )

        # Withdrawn entry stops immediately.
        self.store.append_event("tester", "discard", "fact", {}, entry_id=north_entry["entry_id"])
        with self.assertRaisesRegex(ValueError, "withdrawn|stale"):
            read_omitted(
                self.ex,
                "north",
                mode="task",
                expected_revision=h1["revision"],
                ref=f"memory:{north_entry['entry_id']}",
            )
        # Stale context hash stops immediately.
        with self.assertRaisesRegex(ValueError, "stale context hash"):
            read_omitted(
                self.ex,
                "north",
                mode="shared",
                expected_revision=h1["revision"],
                ref="history:1",
                expected_context_hash=ctx_hash,
            )

        # Stale task revision stops immediately once topic advances.
        self.ex.task_handoff("north", "v2", h1["revision"], "tester", [])
        with self.assertRaisesRegex(ValueError, "stale task revision"):
            read_omitted(
                self.ex,
                "north",
                mode="task",
                expected_revision=h1["revision"],
                ref=f"memory:{north_entry['entry_id']}",
            )

    def test_total_input_limit_enforced_across_reads(self):
        big = self.store.append_event(
            "tester",
            "import",
            "fact",
            {"scope": "task:north", "title": "Long text", "body": "A" * 85000},
        )
        head = self.ex.task_handoff("north", "head", 0, "tester", [])
        reader = OmittedContextReader(
            self.ex,
            "north",
            mode="task",
            expected_revision=head["revision"],
            max_total_chars=1200,
        )
        first = reader.read(f"memory:{big['entry_id']}", cursor=0, size=500)
        self.assertLessEqual(first["returned_chars"], 1200)
        self.assertEqual(reader.remaining_chars, 1200 - reader.used_chars)
        # Keep reading until the cumulative budget is exhausted; must never exceed 1200.
        with self.assertRaisesRegex(ValueError, "total input limit"):
            while True:
                reader.read(f"memory:{big['entry_id']}", cursor=first["next_cursor"], size=500)
        self.assertLessEqual(reader.used_chars, 1200)

    def test_unicode_search_keeps_original_offsets_and_next_match(self):
        body = "ß" * 100 + "FIRST Straße " + "x" * 100 + "SECOND Straße END"
        entry = self.store.append_event("tester", "import", "fact",
                                       dict(scope="task:north", body=body))
        self.ex.task_handoff("north", "head", 0, "tester", [])
        reader = OmittedContextReader(self.ex, "north", mode="task", expected_revision=1)
        first = reader.read(f"memory:{entry['entry_id']}", query="STRASSE", size=20)
        self.assertIn("FIRST Straße", first["text"])
        self.assertEqual(first["text"], body[first["start"]:first["end"]])
        self.assertEqual(first["next_match"], body.rindex("Straße"))
        second = reader.read(first["ref"], query="strasse", cursor=first["next_match"], size=20)
        self.assertIn("Straße", second["text"])
        self.assertEqual(second["start"], body.rindex("Straße"))
        self.assertIsNone(second["next_match"])
        self.assertFalse(reader.read(first["ref"], query="STRASSE",
                                     cursor=second["end"])["matched"])

    def test_serialized_budget_counts_escapes_and_size_fields(self):
        entry = self.store.append_event("tester", "import", "fact",
                                       dict(scope="task:north", body=('"\\\n\tß' * 200)))
        self.ex.task_handoff("north", "head", 0, "tester", [])
        # Exercise digit boundaries as well as JSON escaping, not just body size.
        for budget in (900, 999, 1000, 1001, 1100, 9999, 10000):
            with self.subTest(budget=budget):
                page = read_omitted(self.ex, "north", mode="task", expected_revision=1,
                                    ref=f"memory:{entry['entry_id']}", size=500,
                                    remaining_input_chars=budget)
                self.assertLessEqual(len(encoded(page)), page["returned_chars"])
                self.assertLessEqual(page["returned_chars"], budget)
                self.assertEqual(page["remaining_input_chars"], budget - page["returned_chars"])
        plain = self.store.append_event("tester", "import", "fact",
                                       dict(scope="task:north", body="x" * 10000))
        # Near 1,000 serialized characters the original two-pass calculation
        # charged 1,000 while actually returning 1,001.
        for size in range(480, 501):
            page = read_omitted(self.ex, "north", mode="task", expected_revision=1,
                                ref=f"memory:{plain['entry_id']}", size=size,
                                remaining_input_chars=2000)
            self.assertLessEqual(len(encoded(page)), page["returned_chars"])

    def test_reader_snapshots_freshness_without_optional_guards(self):
        entry = self.store.append_event("tester", "import", "fact",
                                       dict(scope="task:north", body="A" * 85000))
        self.ex.task_handoff("north", "head", 0, "tester", [])
        reader = OmittedContextReader(self.ex, "north", mode="task", expected_revision=1)
        reader.read(f"memory:{entry['entry_id']}", size=20)
        self.store.append_event("tester", "cite", "fact", {}, entry_id=entry["entry_id"])
        with self.assertRaisesRegex(ValueError, "stale"):
            reader.read(f"memory:{entry['entry_id']}", cursor=20, size=20)

    def test_reader_initial_packet_and_concurrent_reads_share_budget(self):
        entry = self.store.append_event("tester", "import", "fact",
                                       dict(scope="task:north", body="A" * 85000))
        self.ex.task_handoff("north", "head", 0, "tester", [])
        reader = OmittedContextReader(self.ex, "north", mode="task", expected_revision=1,
                                      initial_input_chars=1000, max_total_chars=2000)
        def read(_):
            try:
                return reader.read(f"memory:{entry['entry_id']}", size=500)
            except ValueError as exc:
                self.assertIn("total input limit", str(exc))
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            pages = [p for p in pool.map(read, range(2)) if p]
        self.assertEqual(len(pages), 1)
        self.assertLessEqual(1000 + sum(len(encoded(p)) for p in pages), reader.used_chars)
        self.assertLessEqual(reader.used_chars, 2000)

    def test_item_limit_and_compacted_history_emit_source_reasons(self):
        rows = [dict(id=f"item-{i}", seq=i, kind="fact", title="same", body="small",
                     scope="task:north", stage="active", needs_review_reason="", pinned=False)
                for i in range(201)]
        block = memory_block(rows, "north", "task")
        self.assertEqual(block["omitted_memory_refs"][0]["reason"], "exceeds_memory_item_limit")
        # One prior record is compacted when the other recent versions fill history.
        summary = "Goal: keep.\n" + "neutral sentence.\n" * 200 + "End."
        revision = 0
        for _ in range(7):
            revision = self.ex.task_handoff("north", summary, revision, "tester", [])["revision"]
        revision = self.ex.task_handoff("north", "head", revision, "tester", [])["revision"]
        packet = context(self.ex, "north", revision, "task")
        ref = next(r for r in packet["omitted_history_refs"] if r["reason"] == "compacted_history")
        page = read_omitted(self.ex, "north", mode="task", expected_revision=revision,
                            ref=ref["ref"], query="neutral sentence", size=200)
        self.assertIn("neutral sentence", page["text"])

    def test_review_regression_history_progress_is_searchable_and_pageable(self):
        progress = large_progress("OLD")
        self.ex.task_handoff("north", "old summary", 0, "tester", [], progress=progress)
        self.ex.task_handoff("north", "recent summary", 1, "tester", [],
                             progress=large_progress("NEW"))
        self.ex.task_handoff("north", "head", 2, "tester", [], progress={})
        record = dict(revision=1, author="tester", summary="old summary", progress=progress)
        source = encoded(record)
        self.assertGreater(2 * len(source), 20000)
        packet = context(self.ex, "north", 3, "task")
        ref = next(r for r in packet["omitted_history_refs"] if r["ref"] == "history:1")
        self.assertEqual(ref["reason"], "exceeds_history_budget")
        initial = len(encoded(packet))
        reader = OmittedContextReader(self.ex, "north", mode="task", expected_revision=3,
                                      initial_input_chars=initial, max_total_chars=50000)
        pages = []
        for marker in ("OLD_DECISIONS_BEGIN", "OLD_DECISIONS_MIDDLE", "OLD_DECISIONS_END"):
            page = reader.read(ref["ref"], query=marker.lower(), size=100)
            self.assertTrue(page["matched"], marker)
            self.assertIn(marker, page["text"])
            self.assertEqual(page["text"], source[page["start"]:page["end"]])
            self.assertEqual((page["revision"], page["task_revision"], page["scope"]),
                             (1, 3, "task:north"))
            pages.append(page)
        self.assertEqual(ref["chars"], len(source))
        self.assertEqual(ref["text_format"], "handoff_json")
        chunks, cursor = [], 0
        while True:
            page = reader.read(ref["ref"], cursor=cursor, size=3000)
            self.assertEqual(page["start"], cursor)
            self.assertEqual(page["total_chars"], len(source))
            self.assertEqual(page["text_format"], "handoff_json")
            chunks.append(page["text"])
            pages.append(page)
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        self.assertEqual(json.loads("".join(chunks)), record)
        self.assertLessEqual(initial + sum(len(encoded(p)) for p in pages), reader.used_chars)
        self.assertLessEqual(reader.used_chars, 50000)
        self.ex.task_handoff("north", "new head", 3, "tester", [])
        with self.assertRaisesRegex(ValueError, "stale task revision"):
            reader.read(ref["ref"], size=100)

    def test_reference_manifest_reports_truncated_counts(self):
        rows = [dict(id=f"task-{i}", seq=i, kind="fact", title="same", body="small",
                     scope="task:north", stage="active", needs_review_reason="", pinned=False)
                for i in range(301)]
        rows.extend(dict(id=f"pin-{i}", seq=i + 301, kind="fact", title=f"pin {i}",
                         body="p" * 500, scope="project", stage="active",
                         needs_review_reason="", pinned=True) for i in range(105))
        block = memory_block(rows, "north", "shared")
        self.assertEqual(len(block["memory"]), 200)
        self.assertEqual(block["omitted_memory"], 101)
        self.assertEqual(len(block["omitted_memory_refs"]), 100)
        self.assertEqual(block["omitted_memory_refs_truncated"], 1)
        self.assertEqual(len(block["omitted_project_refs"]), 100)
        self.assertEqual(block["omitted_project_refs_truncated"], 5)
        revision = 0
        for _ in range(3):
            revision = self.ex.task_handoff("north", "summary", revision, "tester", [],
                                            progress=large_progress("OLD"))["revision"]
        self.ex.task_handoff("north", "head", revision, "tester", [], progress={})
        with patch("handoff_ledger_mcp.peer_context.MAX_OMITTED_REFS", 1):
            packet = context(self.ex, "north", 4, "task")
        self.assertEqual(packet["omitted_history"], 2)
        self.assertEqual(len(packet["omitted_history_refs"]), 1)
        self.assertEqual(packet["omitted_history_refs_truncated"], 1)
        self.assertEqual(digest({k: v for k, v in packet.items() if k not in HISTORY_KEYS}),
                         digest(memory_block([], "north", "task")))

    def test_omitted_context_demo_runs_offline(self):
        repo = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=str(repo / "src"))
        proc = subprocess.run(
            [sys.executable, str(repo / "examples" / "omitted_context_demo.py")],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        data = json.loads(proc.stdout)
        self.assertGreater(data["oversized_memory_chars"], 80000)
        self.assertEqual(data["omitted_memory_reason"], "oversized_single_entry")
        self.assertEqual(data["markers_found"], {"beginning": True, "middle": True, "end": True})
        self.assertTrue(data["history_paginated"])
        self.assertLessEqual(data["total_chars_used"], data["max_total_chars"])
        self.assertTrue(data["sibling_rejected"])
        self.assertTrue(data["withdrawn_rejected"])


class TestOmittedContextListener(unittest.TestCase):
    """Exercise the production listener/host boundary without a paid model call."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ex = Exchange(Path(tmp.name).resolve())
        self.store = MemoryFlow(self.ex.project)
        self.entry = self.store.append_event(
            "tester", "import", "fact",
            dict(scope="task:north", title="large", body="BEGIN " + "x" * 85000 + " END"))
        self.ref = f"memory:{self.entry['entry_id']}"

    def request(self, **kwargs):
        return {"read_omitted": dict(ref=self.ref, size=100, **kwargs)}

    def grant(self, *, calls=5, chars=150000, limit=5, mode="task"):
        spec = dict(calls=calls, chars=chars, ttl=120, parallel=1, routes=[
            dict(topic="north", host="codex", model="local", brief="review",
                 context=mode, limit=limit, follow_up=False)])
        return schedules.authorize(self.ex, spec)

    def worker(self, ident, *, mode="task"):
        return Listener(self.ex, "north", "codex", "local", plan=ident, context=mode)

    def emit(self):
        return self.ex.task_handoff("north", "head", 0, "tester", [])

    def test_real_host_adapter_can_request_and_receive_bounded_pages(self):
        ident = self.grant()
        seen = []
        def invoke(path, model, directory, prompt):
            self.assertIn("read_omitted", prompt)
            packet = json.loads(prompt.split("Shared task data:\n", 1)[1])
            seen.append(packet)
            if len(seen) == 1:
                self.assertEqual(packet["context"]["omitted_memory_refs"][0]["ref"], self.ref)
                return json.dumps(self.request())
            page = packet["omitted_reads"][-1]
            if len(seen) == 2:
                self.assertIn("BEGIN", page["text"])
                return json.dumps(self.request(cursor=page["next_cursor"]))
            if len(seen) == 3:
                self.assertEqual(page["start"], packet["omitted_reads"][0]["end"])
                return json.dumps(self.request(query="END"))
            self.assertIn("END", page["text"])
            self.assertEqual((page["mode"], page["scope"], page["seq"]),
                             ("task", "task:north", self.entry["seq"]))
            return '{"summary":"checked end"}'
        with patch.object(hosts, "executable", return_value="test"), \
                patch.object(hosts, "catalog", return_value=dict(models=["local"])), \
                patch.object(hosts, "_codex", side_effect=invoke):
            with self.worker(ident) as worker:
                self.emit()
                worker.step(hosts.responder(self.ex.project, "codex", "local", "review"))
        state = schedules.control(self.ex, ident)
        total = sum(len(encoded(packet)) for packet in seen)
        self.assertEqual((state["used"], state["spent"]), (4, total))
        self.assertEqual(state["routes"][0]["used"], 4)
        self.assertEqual(presence(self.ex)["recent"][0]["input_chars"], total)
        self.assertEqual(state["jobs"], {"done": 1})
        self.assertIn("checked end", self.ex.task_handoff("north")["summary"])

    def test_model_cannot_change_scope_mode_revision_or_budget(self):
        for field, value in (("topic", "north-2"), ("mode", "shared"),
                             ("expected_revision", 0), ("remaining_input_chars", 150000)):
            with self.subTest(field=field), Listener(
                    self.ex, "north", "codex", "local", context="task") as worker:
                revision = self.ex.task_handoff("north")["revision"]
                self.ex.task_handoff("north", "head", revision, "tester", [])
                with self.assertRaisesRegex(ValueError, "outside"):
                    worker.step(lambda _: self.request(**{field: value}))

    def test_review_regression_every_dispatch_validates_omitted_text(self):
        synthetic = "password=FAKE_REVIEW_ONLY_NOT_A_REAL_SECRET"
        for omitted, clean_first in ((False, False), (True, False), (True, True)):
            with self.subTest(omitted=omitted, clean_first=clean_first):
                body = ("CLEAN " + "x" * 85000 + " " if omitted else "") + synthetic
                entry = self.store.append_event("tester", "import", "fact",
                                               dict(scope="task:north", title="synthetic", body=body))
                ident = self.grant()
                seen, error = [], None
                def respond(packet):
                    seen.append(packet)
                    if len(seen) == 1 and clean_first:
                        return {"read_omitted": dict(ref=f"memory:{entry['entry_id']}", size=100)}
                    if len(seen) == 1 or (len(seen) == 2 and clean_first):
                        return {"read_omitted": dict(ref=f"memory:{entry['entry_id']}",
                                                    query="password", size=100)}
                    return "unexpected continuation"
                with self.worker(ident) as worker:
                    revision = self.ex.task_handoff("north")["revision"]
                    self.ex.task_handoff("north", "head", revision, "tester", [])
                    try:
                        worker.step(respond)
                    except ValueError as exc:
                        error = exc
                state = schedules.control(self.ex, ident)
                self.store.append_event("tester", "discard", "fact", {}, entry_id=entry["entry_id"])
                schedules.control(self.ex, ident, "revoke")
                expected_calls = 0 if not omitted else 2 if clean_first else 1
                self.assertEqual(len(seen), expected_calls)
                self.assertIsNotNone(error)
                self.assertIn("suspected credentials", str(error))
                self.assertTrue(all(synthetic not in encoded(p) for p in seen))
                self.assertEqual((state["used"], state["routes"][0]["used"]),
                                 (expected_calls, expected_calls))
                self.assertEqual(state["spent"], sum(len(encoded(p)) for p in seen))
                self.assertEqual(state["jobs"], {"uncertain" if omitted else "blocked": 1})
                self.assertEqual(self.ex.task_handoff("north")["revision"], revision + 1)

    def test_review_regression_host_receives_omitted_history_progress(self):
        self.ex.task_handoff("north", "old summary", 0, "tester", [],
                             progress=large_progress("OLD"))
        self.ex.task_handoff("north", "recent summary", 1, "tester", [],
                             progress=large_progress("NEW"))
        ident = self.grant()
        seen = []
        def invoke(path, model, directory, prompt):
            packet = json.loads(prompt.split("Shared task data:\n", 1)[1])
            seen.append(packet)
            if len(seen) == 1:
                refs = packet["context"]["omitted_history_refs"]
                self.assertIn("history:1", [r["ref"] for r in refs])
                return json.dumps({"read_omitted": dict(ref="history:1",
                                  query="OLD_DECISIONS_MIDDLE", size=100)})
            page = packet["omitted_reads"][-1]
            self.assertTrue(page["matched"])
            self.assertIn("OLD_DECISIONS_MIDDLE", page["text"])
            self.assertEqual((page["revision"], page["task_revision"], page["scope"]),
                             (1, 3, "task:north"))
            return '{"summary":"checked historical progress"}'
        with patch.object(hosts, "executable", return_value="test"), \
                patch.object(hosts, "catalog", return_value=dict(models=["local"])), \
                patch.object(hosts, "_codex", side_effect=invoke):
            with self.worker(ident) as worker:
                self.ex.task_handoff("north", "head", 2, "tester", [], progress={})
                worker.step(hosts.responder(self.ex.project, "codex", "local", "review"))
        state = schedules.control(self.ex, ident)
        self.assertEqual(state["used"], 2)
        self.assertEqual(state["spent"], sum(len(encoded(p)) for p in seen))
        self.assertEqual(state["jobs"], {"done": 1})

    def test_unissued_sibling_private_and_project_refs_are_rejected(self):
        sibling = self.store.append_event("tester", "import", "fact",
                                         dict(scope="task:north-2", title="large", body="PRIVATE SIBLING"))
        pin = self.store.append_event("tester", "import", "fact", dict(scope="project", body="PIN"))
        self.store.append_event("tester", "pin", "fact", {}, entry_id=pin["entry_id"])
        private = client_store(self.ex.project, "codex", home=self.ex.project / "private")
        secret = private.append_event("codex", "propose", "fact", dict(scope="private", body="SECRET"))
        for ref in (f"memory:{sibling['entry_id']}", f"memory:{secret['entry_id']}", f"pin:{pin['entry_id']}"):
            with self.subTest(ref=ref), Listener(
                    self.ex, "north", "codex", "local", context="task") as worker:
                rev = self.ex.task_handoff("north")["revision"]
                self.ex.task_handoff("north", "head", rev, "tester", [])
                def respond(packet):
                    self.assertNotIn("PRIVATE SIBLING", encoded(packet))
                    self.assertNotIn("SECRET", encoded(packet))
                    self.assertNotIn("PIN", encoded(packet))
                    return {"read_omitted": {"ref": ref}}
                with self.assertRaisesRegex(ValueError, "outside"):
                    worker.step(respond)

    def test_head_mode_never_allows_context_reads(self):
        ident = self.grant(mode="head")
        with self.worker(ident, mode="head") as worker:
            self.emit()
            def respond(packet):
                self.assertNotIn("context", packet)
                return self.request()
            with self.assertRaisesRegex(ValueError, "outside"):
                worker.step(respond)
        self.assertEqual(schedules.control(self.ex, ident)["used"], 1)
        # A malformed summary must not be reinterpreted as a context request.
        with patch.object(hosts, "executable", return_value="test"), \
                patch.object(hosts, "catalog", return_value=dict(models=["local"])), \
                patch.object(hosts, "_codex", return_value=json.dumps({"summary": self.request()})):
            with self.assertRaisesRegex(ValueError, "expected summary"):
                hosts.responder(self.ex.project, "codex", "local", "review")({"context": {"memory": []}})

    def test_continuations_obey_call_route_and_character_caps(self):
        for limits in (dict(calls=1), dict(limit=1), dict(chars=1500)):
            with self.subTest(limits=limits):
                ident = self.grant(**limits)
                seen = []
                with self.worker(ident) as worker:
                    rev = self.ex.task_handoff("north")["revision"]
                    self.ex.task_handoff("north", "head", rev, "tester", [])
                    with self.assertRaisesRegex(ValueError, "budget"):
                        worker.step(lambda p: seen.append(p) or self.request())
                state = schedules.control(self.ex, ident)
                self.assertEqual(len(seen), 1)
                self.assertEqual(state["used"], 1)
                self.assertEqual(state["spent"], len(encoded(seen[0])))
                self.assertEqual(state["jobs"], {"uncertain": 1})
                schedules.control(self.ex, ident, "revoke")

    def test_initial_and_repeated_packets_count_towards_delivery_limit(self):
        self.store.append_event("tester", "import", "fact",
                                dict(scope="task:north", body="y" * 60000))
        ident = self.grant(chars=1000000)
        seen = []
        with self.worker(ident) as worker:
            self.emit()
            with self.assertRaisesRegex(ValueError, "total input limit"):
                worker.step(lambda p: seen.append(p) or self.request())
        state = schedules.control(self.ex, ident)
        self.assertEqual(len(seen), 2)
        self.assertEqual(state["spent"], sum(len(encoded(p)) for p in seen))
        self.assertLessEqual(state["spent"], 150000)

    def test_stale_revision_and_withdrawal_stop_before_second_host_call(self):
        for change in ("revision", "withdraw"):
            with self.subTest(change=change):
                ident = self.grant()
                seen = []
                with self.worker(ident) as worker:
                    rev = self.ex.task_handoff("north")["revision"]
                    self.ex.task_handoff("north", "head", rev, "tester", [])
                    def respond(packet):
                        seen.append(packet)
                        if change == "revision":
                            self.ex.task_handoff("north", "new", rev + 1, "tester", [])
                        else:
                            self.store.append_event("tester", "discard", "fact", {},
                                                    entry_id=self.entry["entry_id"])
                        return self.request()
                    with self.assertRaisesRegex(ValueError, "stale"):
                        worker.step(respond)
                self.assertEqual(len(seen), 1)
                self.assertEqual(schedules.control(self.ex, ident)["used"], 1)
                schedules.control(self.ex, ident, "revoke")

    def test_approval_changes_and_lease_expiry_stop_before_continuation(self):
        for action in ("pause", "revoke", "expire"):
            with self.subTest(action=action):
                ident = self.grant()
                seen = []
                with self.worker(ident) as worker:
                    rev = self.ex.task_handoff("north")["revision"]
                    self.ex.task_handoff("north", "head", rev, "tester", [])
                    def respond(packet):
                        seen.append(packet)
                        if action == "expire":
                            with self.ex.connect() as db:
                                db.execute("UPDATE peer_listeners SET expires=0 WHERE owner=?", (worker.owner,))
                        else:
                            schedules.control(self.ex, ident, action)
                        return self.request()
                    with self.assertRaises(ValueError):
                        worker.step(respond)
                self.assertEqual(len(seen), 1)
                self.assertEqual(schedules.control(self.ex, ident)["used"], 1)
                schedules.control(self.ex, ident, "revoke")

    def test_withdrawal_between_page_read_and_dispatch_is_fenced(self):
        ident = self.grant()
        seen = []
        with self.worker(ident) as worker:
            self.emit()
            reserve = worker._reserve_more
            def withdraw(*args):
                self.store.append_event("tester", "discard", "fact", {},
                                        entry_id=self.entry["entry_id"])
                return reserve(*args)
            with patch.object(worker, "_reserve_more", side_effect=withdraw):
                with self.assertRaisesRegex(ValueError, "shared memory changed"):
                    worker.step(lambda p: seen.append(p) or self.request())
        self.assertEqual(len(seen), 1)
        self.assertEqual(schedules.control(self.ex, ident)["used"], 1)


if __name__ == "__main__":
    unittest.main()
