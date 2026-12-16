import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp.memory_flow import MemoryFlow, MemoryFlowError


class TestMemoryFlow(unittest.TestCase):
    def test_candidate_grant_approval_search_rebuild_and_feed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mf = MemoryFlow(root)

            ev = mf.append_event(
                actor="claude-code",
                event_type="propose",
                kind="decision",
                payload={"title": "Use SQLite FTS5", "body": "Zero external vector DB required."},
            )
            eid = ev["entry_id"]

            # Candidate is not active yet
            self.assertEqual(mf.query(stage="active")["total"], 0)
            self.assertEqual(mf.query(stage="candidate")["total"], 1)

            # Confirming a decision without a grant token must fail
            with self.assertRaises(MemoryFlowError):
                mf.append_event(
                    actor="claude-code",
                    event_type="confirm",
                    kind="decision",
                    payload={},
                    entry_id=eid,
                )

            # Controller issues a one-time grant and confirms
            grant = mf.issue_grant(f"confirm:{eid}")
            mf.append_event(
                actor="maintainer",
                event_type="confirm",
                kind="decision",
                payload={},
                entry_id=eid,
                grant_token=grant["token"],
            )
            res = mf.query(stage="active", q="FTS5")
            self.assertEqual(res["total"], 1)
            self.assertEqual(res["entries"][0]["id"], eid)

            # Delete SQLite index and verify 100% rebuild from JSONL
            mf.index_path.unlink()
            res2 = mf.query(stage="active", q="SQLite")
            self.assertEqual(res2["total"], 1)

            # Cursor-based incremental feed
            feed1 = mf.feed("codex/session-1", advance=True)
            self.assertGreaterEqual(len(feed1["events"]), 2)
            feed2 = mf.feed("codex/session-1", advance=True)
            self.assertEqual(len(feed2["events"]), 0)

    def test_custom_memory_dir_interoperability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mf = MemoryFlow(root, memory_dir=".workbench-memory")
            mf.append_event(
                actor="codex",
                event_type="propose",
                kind="fact",
                payload={"title": "Legacy dir", "body": "Interop test"},
            )
            self.assertTrue((root / ".workbench-memory" / "events").is_dir())
            self.assertEqual(mf.query(stage="candidate")["total"], 1)


if __name__ == "__main__":
    unittest.main()
