import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp.brief import read_brief
from handoff_ledger_mcp.context_routes import ContextRouteError, load_source, plan_context


class TestContextRoutes(unittest.TestCase):
    def test_plan_and_hash_pinned_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            doc = root / "docs" / "auth.md"
            doc.write_text("# Auth\nUse OAuth PKCE.\n", encoding="utf-8")
            (root / "PROJECT_CONTEXT.md").write_text(
                "# Demo Repo\n\nSummary line.\n\n### match: auth login oauth\n- docs/auth.md\n",
                encoding="utf-8",
            )

            brief = read_brief(root)
            self.assertTrue(brief["available"])
            self.assertEqual(brief["summary"], "Summary line.")

            plan = plan_context(root, "Fix oauth login flow")
            self.assertTrue(plan["available"])
            self.assertEqual(len(plan["sources"]), 1)
            src = plan["sources"][0]
            self.assertEqual(src["path"], "docs/auth.md")

            loaded = load_source(
                root,
                "Fix oauth login flow",
                src["path"],
                source_sha256=src["sha256"],
                brief_sha256=plan["brief_sha256"],
            )
            self.assertIn("OAuth PKCE", loaded["text"])

            # Mutating source after planning invalidates pinned hash
            doc.write_text("# Auth\nTampered.\n", encoding="utf-8")
            with self.assertRaises(ContextRouteError):
                load_source(
                    root,
                    "Fix oauth login flow",
                    src["path"],
                    source_sha256=src["sha256"],
                    brief_sha256=plan["brief_sha256"],
                )


if __name__ == "__main__":
    unittest.main()
