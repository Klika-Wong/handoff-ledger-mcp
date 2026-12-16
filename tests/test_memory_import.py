import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp.agent_memory import client_store
from handoff_ledger_mcp.memory_flow import MemoryFlow
from handoff_ledger_mcp.memory_import import discover, import_selected, pinned_context


class TestMemoryImport(unittest.TestCase):
    def test_discover_import_dedup_and_secret_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CLAUDE.md").write_text(
                "# Coding Rules\nAlways run unit tests.\n\n## Style\nKeep diffs small.\n",
                encoding="utf-8",
            )
            (root / "AGENTS.md").write_text(
                "# Leaky\napi_key = sk-1234567890abcdef\n",
                encoding="utf-8",
            )
            cursor_dir = root / ".cursor" / "rules"
            cursor_dir.mkdir(parents=True)
            (cursor_dir / "backend.mdc").write_text(
                "# Coding Rules\nAlways run unit tests.\n",
                encoding="utf-8",
            )

            found = discover(root)
            paths = {item["path"] for item in found}
            self.assertIn("CLAUDE.md", paths)
            self.assertIn("AGENTS.md", paths)
            self.assertIn(".cursor/rules/backend.mdc", paths)

            mf = MemoryFlow(root)
            res = import_selected(mf, ["CLAUDE.md", "AGENTS.md", ".cursor/rules/backend.mdc"])
            self.assertEqual(res["added"], 2)
            self.assertEqual(res["duplicate"], 1)
            self.assertEqual(len(res["errors"]), 1)
            self.assertEqual(res["errors"][0]["path"], "AGENTS.md")

            # Confirm and pin one imported entry
            cand = mf.query(stage="candidate")["entries"][0]
            mf.append_event("maintainer", "confirm", cand["kind"], {}, entry_id=cand["id"])
            mf.append_event("maintainer", "pin", cand["kind"], {}, entry_id=cand["id"])
            pinned = pinned_context(mf)
            self.assertEqual(len(pinned), 1)

    def test_private_agent_memory_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            root.mkdir()
            claude = client_store(root, "claude-code", home=home)
            codex = client_store(root, "codex", home=home)

            claude.append_event(
                "claude-code", "propose", "fact", {"title": "Claude scratch", "body": "Only for Claude"}
            )
            self.assertEqual(claude.query(stage=None)["total"], 1)
            self.assertEqual(codex.query(stage=None)["total"], 0)


if __name__ == "__main__":
    unittest.main()
