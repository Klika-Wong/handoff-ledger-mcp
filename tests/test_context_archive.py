import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp.context_archive import ContextArchive
from handoff_ledger_mcp.memory_flow import MemoryFlowError


class TestContextArchive(unittest.TestCase):
    def test_capture_compress_search_expand_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = ContextArchive(root)

            b1 = archive.capture("First detailed finding about retry backoff.", task_id="t1")
            b2 = archive.capture("Second detailed finding about jitter.", task_id="t1")
            summary = archive.compress(
                [b1["id"], b2["id"]],
                "Retry strategy uses exponential backoff with jitter.",
                task_id="t1",
            )
            self.assertEqual(summary["tier"], 1)

            hits = archive.search("jitter", task_id="t1")
            self.assertEqual(len(hits), 2)

            expanded = archive.expand(summary["id"], recursive=True, task_id="t1")
            self.assertEqual(len(expanded["sources"]), 2)
            self.assertEqual(expanded["sources"][0]["tier"], 0)

            status = archive.status(task_id="t1")
            self.assertEqual(status["tier_counts"][0], 2)
            self.assertEqual(status["tier_counts"][1], 1)
            self.assertEqual(status["token_quality"], "unknown")

            # Cross-scope access must be refused
            with self.assertRaises(MemoryFlowError):
                archive.expand(summary["id"], task_id="t2")


if __name__ == "__main__":
    unittest.main()
