"""Contract tests verifying MCP tool schema quality, annotations, and metadata."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.server import build_server

PURE_READ_ONLY_TOOLS = {
    "handoff_status",
    "task_get",
    "context_plan",
    "team_read",
    "team_verification_receipts",
}


class TestMcpSchemaQuality(unittest.TestCase):
    def _collect_all_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            root.mkdir()
            ex = Exchange(root)
            all_tools = {}
            for kwargs in (
                dict(home=home),
                dict(client="claude-code", home=home),
                dict(client="codex", home=home),
                dict(client="codex", team_peer="alpha", home=home),
            ):
                server = build_server(ex, **kwargs)
                for tool in asyncio.run(server.list_tools()):
                    all_tools[tool.name] = tool.model_dump(by_alias=True)
            return all_tools

    def test_every_tool_has_complete_annotations_and_descriptions(self):
        tools = self._collect_all_tools()
        self.assertGreaterEqual(len(tools), 27)

        for name, dumped in sorted(tools.items()):
            with self.subTest(tool=name):
                desc = (dumped.get("description") or "").strip()
                self.assertGreater(len(desc), 40, f"{name} description too short")

                ann = dumped.get("annotations")
                self.assertIsInstance(ann, dict, f"{name} missing annotations")
                for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                    self.assertIsInstance(ann.get(key), bool, f"{name} missing boolean {key}")
                self.assertFalse(ann["destructiveHint"], f"{name} must be non-destructive")
                self.assertFalse(ann["openWorldHint"], f"{name} must be local-only")
                self.assertEqual(
                    ann["readOnlyHint"],
                    name in PURE_READ_ONLY_TOOLS,
                    f"{name} readOnlyHint mismatch",
                )

                input_schema = dumped.get("inputSchema") or {}
                props = input_schema.get("properties") or {}
                for param_name, param_schema in props.items():
                    param_desc = (param_schema.get("description") or "").strip()
                    self.assertTrue(
                        param_desc,
                        f"{name}.{param_name} is missing JSON Schema description",
                    )

                output_schema = dumped.get("outputSchema")
                self.assertIsInstance(output_schema, dict, f"{name} missing outputSchema")
                out_props = output_schema.get("properties") or {}
                self.assertTrue(out_props, f"{name} outputSchema has no properties")
                if "result" in out_props and "$defs" in output_schema:
                    defs = output_schema["$defs"]
                    self.assertTrue(defs, f"{name} list outputSchema missing $defs")
                    for def_schema in defs.values():
                        for field_name, field_schema in (def_schema.get("properties") or {}).items():
                            self.assertTrue(
                                (field_schema.get("description") or "").strip(),
                                f"{name} output field {field_name} missing description",
                            )
                else:
                    for field_name, field_schema in out_props.items():
                        self.assertTrue(
                            (field_schema.get("description") or "").strip(),
                            f"{name} output field {field_name} missing description",
                        )

    def test_glama_metadata_is_valid(self):
        repo_root = Path(__file__).resolve().parents[1]
        glama_path = repo_root / "glama.json"
        self.assertTrue(glama_path.is_file(), "glama.json missing from repo root")
        data = json.loads(glama_path.read_text(encoding="utf-8"))
        self.assertEqual(data.get("$schema"), "https://glama.ai/mcp/schemas/server.json")
        self.assertIn("Klika-Wong", data.get("maintainers", []))

    def test_live_tools_validate_against_output_schemas(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            root.mkdir()
            (root / "demo.py").write_text("x = 1\n", encoding="utf-8")
            (root / "PROJECT_CONTEXT.md").write_text(
                "# Demo\nSummary text.\n\n### match: demo\n- demo.py\n",
                encoding="utf-8",
            )
            ex = Exchange(root)
            server = build_server(ex, client="claude-code", home=home)

            def call(name, args=None):
                return asyncio.run(server.call_tool(name, args or {}))

            self.assertTrue(call("handoff_status"))
            self.assertTrue(call("project_brief"))
            self.assertTrue(call("shared_catalog"))
            self.assertTrue(call("private_note", {"title": "t", "body": "b"}))
            self.assertTrue(call("private_recall"))
            self.assertTrue(call("memory_propose", {"kind": "fact", "title": "f", "body": "v"}))
            self.assertTrue(call("memory_search"))
            self.assertTrue(call("memory_feed", {"reader_id": "r1"}))
            cap = call("context_capture", {"content": "hello archive"})
            self.assertTrue(cap)
            self.assertTrue(call("context_search", {"query": "hello"}))
            self.assertTrue(call("context_status"))
            self.assertTrue(call("task_handoff", {"summary": "checkpoint 1", "revision": 0, "files": ["demo.py"]}))
            self.assertTrue(call("task_handoff", {"history": True}))
            self.assertTrue(call("task_resume"))


if __name__ == "__main__":
    unittest.main()
