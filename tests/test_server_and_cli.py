import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from handoff_ledger_mcp.cli import main, mcp_main
from handoff_ledger_mcp.exchange import Exchange


class TestServerAndCLI(unittest.TestCase):
    def _run_cli(self, *args: str) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(list(args))
        return code, buf.getvalue()

    def test_bare_module_starts_stdio_without_banner(self):
        request = {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "bare-launch", "version": "1"}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, "-m", "handoff_ledger_mcp"],
                cwd=tmp, env=dict(os.environ, PYTHONUTF8="1",
                                  HANDOFF_LEDGER_EXCHANGE_DIR=".handoff-ledger",
                                  HANDOFF_LEDGER_MEMORY_DIR=".handoff-ledger/memory"),
                input=json.dumps(request) + "\n", encoding="utf-8",
                capture_output=True, timeout=45,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            reply = json.loads(proc.stdout)
            self.assertEqual(reply["id"], 1)
            self.assertIn("tools", reply["result"]["capabilities"])

    def test_package_launcher_defaults_only_when_empty(self):
        for args, expected in [([], ["serve"]), (["--help"], ["--help"]),
                               (["serve", "--agent", "codex"], ["serve", "--agent", "codex"]),
                               (["--project", "."], ["--project", "."])]:
            with self.subTest(args=args), patch.object(sys, "argv", ["handoff-ledger-mcp", *args]), \
                    patch("handoff_ledger_mcp.cli.main", return_value=0) as run:
                self.assertEqual(mcp_main(), 0)
                run.assert_called_once_with(expected)

    def test_short_cli_requires_a_command(self):
        with self.assertRaises(SystemExit) as stop, redirect_stderr(io.StringIO()):
            main([])
        self.assertEqual(stop.exception.code, 2)

    def test_config_client_identity(self):
        for fmt in ("claude-code", "codex", "opencode", "gemini-cli", "cursor", "generic"):
            for flags in ([], ["--installed"]):
                for override in ([], ["--agent", "reviewer"]):
                    with self.subTest(fmt=fmt, flags=flags, override=override):
                        code, out = self._run_cli("config", "--format", fmt, *flags, *override)
                        self.assertEqual(code, 0)
                        if fmt == "codex":
                            line = next(s for s in out.splitlines() if s.startswith("args = "))
                            args = json.loads(line.split(" = ", 1)[1])
                        elif fmt == "opencode":
                            args = json.loads(out)["mcp"]["handoff-ledger"]["command"]
                        else:
                            args = json.loads(out)["mcpServers"]["handoff-ledger"]["args"]
                        default = "claude-code" if fmt == "generic" else fmt
                        self.assertEqual(args[-3:], ["serve", "--agent", "reviewer" if override else default])

    def test_batch_config_limits_unattended_tools(self):
        code, out = self._run_cli("config", "--format", "codex", "--codex-batch")
        self.assertEqual(code, 0)
        tools = ["handoff_status", "task_handoff", "task_propose"]
        self.assertIn("enabled_tools = " + json.dumps(tools), out.splitlines())
        self.assertEqual(
            [line for line in out.splitlines() if "approval_mode" in line],
            [f'tools.{name}.approval_mode = "approve"' for name in tools],
        )
        _, normal = self._run_cli("config", "--format", "codex")
        self.assertNotIn("approval_mode", normal)

    def test_installed_configs_use_local_interpreter(self):
        for fmt in ("claude-code", "codex", "opencode", "gemini-cli", "cursor"):
            code, out = self._run_cli("config", "--installed", "--agent", fmt, "--format", fmt)
            self.assertEqual(code, 0)
            self.assertNotIn("uvx", out)
            if fmt == "codex":
                self.assertIn(json.dumps(sys.executable, ensure_ascii=False), out)
                self.assertIn('args = ["-m", "handoff_ledger_mcp", "serve", "--agent", "codex"]', out)
                continue
            cfg = json.loads(out)
            if fmt == "opencode":
                command = cfg["mcp"]["handoff-ledger"]["command"]
            else:
                item = cfg["mcpServers"]["handoff-ledger"]
                command = [item["command"], *item["args"]]
            self.assertEqual(command, [sys.executable, "-m", "handoff_ledger_mcp", "serve", "--agent", fmt])

    def test_interactive_decisions_show_full_text_and_skip_is_safe(self):
        from unittest.mock import Mock
        from handoff_ledger_mcp.cli import _interactive_approve, _interactive_review

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "demo.py").write_text("value = 1\n", encoding="utf-8")
            ex = Exchange(root)
            goal = "g" * 205 + " keep the interface"
            body = "b" * 250 + " only for the demo"
            summary = "s" * 250 + " tests still pending"
            draft = ex.propose_task("Task", goal, ["demo.py"], ["Check the result"])
            mf = Mock()
            mf.query.return_value = {"entries": [
                {"id": "candidate", "kind": "fact", "title": "Example", "body": body}
            ]}
            err = io.StringIO()
            with redirect_stderr(err), patch("handoff_ledger_mcp.cli._prompt", return_value="s"):
                _interactive_approve(ex, mf, actor="tester")
                self.assertIn(goal, err.getvalue())
                self.assertIn(body, err.getvalue())
                self.assertEqual(ex.get(draft["id"])["state"], "draft")
                mf.append_event.assert_not_called()
                ex.approve_task(draft["id"])
                work = ex.claim(draft["id"], "tester")
                ex.submit(draft["id"], work["claim"], summary)
                _interactive_review(ex)
                self.assertIn(summary, err.getvalue())
                self.assertEqual(ex.get(draft["id"])["state"], "review")

    def test_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "demo.py").write_text("x = 1\n", encoding="utf-8")

            code, out = self._run_cli("--project", str(root), "init")
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(out)["brief_created"])

            # Global one-time config snippets (no --project needed)
            for fmt in ("claude-code", "codex", "opencode", "gemini-cli", "cursor"):
                code, cfg = self._run_cli("config", "--agent", fmt, "--format", fmt)
                self.assertEqual(code, 0)
                self.assertIn("handoff-ledger-mcp", cfg)
                self.assertNotIn("--project", cfg)

            # AI drafts strict task -> hl approve --yes -> claim -> submit -> hl review --yes
            ex = Exchange(root)
            draft = ex.propose_task("Draft bump", "Set x=3", ["demo.py"], ["x == 3"], author="claude-code")
            self.assertEqual(draft["state"], "draft")
            code, out = self._run_cli("--project", str(root), "approve", "--yes")
            self.assertEqual(code, 0)
            self.assertIn(draft["id"], json.loads(out)["tasks_approved"])

            claimed_draft = ex.claim(draft["id"], "codex")
            (root / "demo.py").write_text("x = 3\n", encoding="utf-8")
            ex.submit(draft["id"], claimed_draft["claim"], "Updated x to 3")
            code, out = self._run_cli("--project", str(root), "review", "--yes")
            self.assertEqual(code, 0)
            self.assertIn(draft["id"], json.loads(out)["accepted"])

            # Enqueue -> claim -> submit -> review via CLI
            code, out = self._run_cli(
                "--project", str(root), "enqueue",
                "--title", "Bump x", "--goal", "Change x to 2",
                "--file", "demo.py", "--accept", "x == 2",
            )
            self.assertEqual(code, 0)
            tid = json.loads(out)["id"]

            code, out = self._run_cli(
                "--project", str(root), "claim", "--task", tid, "--worker", "codex"
            )
            self.assertEqual(code, 0)
            claim = json.loads(out)["claim"]

            (root / "demo.py").write_text("x = 2\n", encoding="utf-8")
            code, out = self._run_cli(
                "--project", str(root), "submit", "--task", tid, "--claim", claim, "--summary", "Done"
            )
            self.assertEqual(code, 0)

            code, out = self._run_cli(
                "--project", str(root), "review",
                "--task", tid, "--verdict", "accepted", "--evidence", "Checked demo.py",
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["state"], "accepted")

            # Memory discover / import / approve / pin via CLI
            (root / "CLAUDE.md").write_text("# Rule\nUse type hints.\n", encoding="utf-8")
            code, out = self._run_cli("--project", str(root), "memory", "import", "--all")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["added"], 1)

            code, out = self._run_cli("--project", str(root), "memory", "list", "--stage", "candidate")
            self.assertEqual(code, 0)
            eid = json.loads(out)["entries"][0]["id"]

            code, _ = self._run_cli("--project", str(root), "memory", "approve", eid)
            self.assertEqual(code, 0)
            code, _ = self._run_cli("--project", str(root), "memory", "pin", eid)
            self.assertEqual(code, 0)

    def test_fastmcp_server_registers_all_tools(self):
        from handoff_ledger_mcp.server import build_server

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            home = Path(tmp) / "home"
            root.mkdir()
            ex = Exchange(root)
            server = build_server(ex, client="claude-code", home=home)
            import asyncio

            tools = asyncio.run(server.list_tools())
            tool_names = {tool.name for tool in tools}
            expected = {
                "handoff_status",
                "team_read",
                "team_verification_receipts",
                "project_brief",
                "task_propose",
                "task_get",
                "task_claim",
                "task_submit",
                "task_handoff",
                "task_resume",
                "context_plan",
                "context_read",
                "context_window",
                "context_share",
                "context_capture",
                "context_compress",
                "context_search",
                "context_expand",
                "context_status",
                "memory_search",
                "memory_propose",
                "memory_feed",
                "shared_catalog",
                "private_note",
                "private_recall",
            }
            # New MCP tools need explicit review of their authority before exposure.
            self.assertEqual(expected, tool_names)
            readonly = {
                t.name for t in tools if t.annotations
                and t.annotations.model_dump(by_alias=True)["readOnlyHint"] is True
                and t.annotations.model_dump(by_alias=True)["destructiveHint"] is False
            }
            self.assertEqual(readonly, {"handoff_status", "task_get", "context_plan", "team_read",
                                       "team_verification_receipts"})
            anonymous = build_server(ex, home=home)
            public = {t.name for t in asyncio.run(anonymous.list_tools())}
            self.assertEqual(public, expected - {"private_note", "private_recall", "context_share"})

            # Actually invoke MCP tools through the live MCP server
            status_res = asyncio.run(server.call_tool("handoff_status", {}))
            self.assertTrue(status_res)
            note_res = asyncio.run(
                server.call_tool(
                    "private_note",
                    {"title": "Smoke test", "body": "Live MCP invocation works"},
                )
            )
            self.assertTrue(note_res)

            (root / "work.py").write_text("pass\n", encoding="utf-8")
            tid = ex.enqueue("Job", "Inspect work", ["work.py"], ["Checked"])["id"]
            credential = ex.claim(tid, "writer")["claim"]
            for name, args in (("task_get", {"task_id": tid}), ("handoff_status", {})):
                public = asyncio.run(server.call_tool(name, args))
                self.assertFalse(credential in str(public), "claim was exposed to another client")
            submitted = asyncio.run(server.call_tool(
                "task_submit", {"task_id": tid, "claim": credential, "summary": "Checked"}
            ))
            self.assertFalse(credential in str(submitted), "claim was echoed after submission")
            self.assertEqual(ex.get(tid)["state"], "review")

            # Zero-friction ad-hoc handoff works immediately without enqueue
            h1 = asyncio.run(
                server.call_tool(
                    "task_handoff",
                    {"summary": "Claude investigated issue", "revision": 0},
                )
            )
            self.assertTrue(h1)

            # Bug 1 regression: stale revision must surface actionable conflict text via ToolError
            from handoff_ledger_mcp.server import _load_tool_error_class

            tool_error_cls = _load_tool_error_class()
            with self.assertRaises(tool_error_cls) as ctx:
                asyncio.run(
                    server.call_tool(
                        "task_handoff",
                        {"summary": "Stale write", "revision": 0},
                    )
                )
            self.assertIn("handoff conflict", str(ctx.exception))
            self.assertIn("expected revision 1", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
