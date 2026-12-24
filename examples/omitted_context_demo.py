"""Offline example: retrieving omitted task memory and history on demand (#10).

Builds synthetic material exceeding both the 80,000-character task memory limit
and the 20,000-character history limit, verifies beginning/middle/end markers
and pagination through OmittedContextReader, and checks stale, withdrawn, and
sibling-topic boundaries.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile

from handoff_ledger_mcp import Exchange, MemoryFlow
from handoff_ledger_mcp.peer_context import (
    HISTORY_KEYS,
    OmittedContextReader,
    context,
    digest,
    encoded,
)


def main() -> dict:
    with tempfile.TemporaryDirectory(prefix="hl-omitted-context-demo-") as tmp:
        ex = Exchange(Path(tmp).resolve())
        store = MemoryFlow(ex.project)

        # Build an oversized (>80,000 char) synthetic task memory with beginning, middle, and end markers.
        oversized_body = (
            "BEGIN_MARKER_ALPHA "
            + ("filler-section-a " * 2600)
            + "MIDDLE_MARKER_OMEGA "
            + ("filler-section-b " * 2600)
            + "END_MARKER_ZETA"
        )
        big = store.append_event(
            "tester",
            "import",
            "fact",
            {"scope": "task:checkout", "title": "Large audit log", "body": oversized_body},
        )
        store.append_event(
            "tester",
            "import",
            "risk",
            {"scope": "task:checkout", "title": "Short rule", "body": "Keep totals positive."},
        )
        # Sibling topic with identical-looking prefix must remain isolated.
        sibling = store.append_event(
            "tester",
            "import",
            "fact",
            {"scope": "task:checkout-2", "title": "Sibling note", "body": "SIBLING_SECRET_MARKER"},
        )

        # Build synthetic checkpoint history exceeding 20,000 chars.
        rev = 0
        for idx in range(1, 10):
            body = f"REV_{idx}_START " + (f"checkpoint-{idx}-detail " * 140) + f"REV_{idx}_END"
            saved = ex.task_handoff("checkout", body, rev, "tester", [])
            rev = saved["revision"]
        head = ex.task_handoff("checkout", "current summary", rev, "tester", [])
        current_rev = head["revision"]

        packet = context(ex, "checkout", current_rev, "task")
        ctx_hash = digest({k: v for k, v in packet.items() if k not in HISTORY_KEYS})

        reader = OmittedContextReader(
            ex,
            "checkout",
            mode="task",
            expected_revision=current_rev,
            max_total_chars=30000,
            expected_context_hash=ctx_hash,
            initial_input_chars=len(encoded(packet)),
        )

        mem_ref = packet["omitted_memory_refs"][0]
        hist_ref = packet["omitted_history_refs"][0]

        begin_page = reader.read(mem_ref["ref"], cursor=0, size=300, expected_seq=mem_ref["seq"])
        middle_page = reader.read(mem_ref["ref"], query="MIDDLE_MARKER_OMEGA", size=300, expected_seq=mem_ref["seq"])
        end_page = reader.read(mem_ref["ref"], query="END_MARKER_ZETA", size=300, expected_seq=mem_ref["seq"])
        hist_page_1 = reader.read(hist_ref["ref"], cursor=0, size=400)
        hist_page_2 = reader.read(hist_ref["ref"], cursor=hist_page_1["next_cursor"], size=400)

        sibling_rejected = False
        try:
            reader.read(f"memory:{sibling['entry_id']}", cursor=0, size=200)
        except ValueError:
            sibling_rejected = True

        # Withdraw the oversized entry and verify further reads stop immediately.
        store.append_event("tester", "discard", "fact", {}, entry_id=big["entry_id"])
        withdrawn_rejected = False
        try:
            reader.read(mem_ref["ref"], cursor=0, size=200)
        except ValueError:
            withdrawn_rejected = True

        return {
            "oversized_memory_chars": len(oversized_body),
            "omitted_memory_count": packet["omitted_memory"],
            "omitted_memory_reason": mem_ref["reason"],
            "omitted_history_count": packet["omitted_history"],
            "omitted_history_reason": hist_ref["reason"],
            "markers_found": {
                "beginning": "BEGIN_MARKER_ALPHA" in begin_page["text"],
                "middle": "MIDDLE_MARKER_OMEGA" in middle_page["text"],
                "end": "END_MARKER_ZETA" in end_page["text"],
            },
            "history_paginated": hist_page_1["end"] == hist_page_2["start"] and hist_page_1["has_more"],
            "total_chars_used": reader.used_chars,
            "max_total_chars": reader.max_total_chars,
            "sibling_rejected": sibling_rejected,
            "withdrawn_rejected": withdrawn_rejected,
        }


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
