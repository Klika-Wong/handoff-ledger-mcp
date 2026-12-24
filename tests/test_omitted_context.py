"""Offline tests for bounded on-demand retrieval of omitted context (#10)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from handoff_ledger_mcp import Exchange, MemoryFlow
from handoff_ledger_mcp.agent_memory import client_store
from handoff_ledger_mcp.peer_context import (
    HISTORY_KEYS,
    OmittedContextReader,
    context,
    digest,
    read_omitted,
)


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


if __name__ == "__main__":
    unittest.main()
