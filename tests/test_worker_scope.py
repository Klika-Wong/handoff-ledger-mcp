"""Connection-private storage must also isolate direct lookups by block id."""
import asyncio
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp.agent_memory import client_store
from handoff_ledger_mcp.cli import build_parser, _config_snippet
from handoff_ledger_mcp.context_archive import ContextArchive
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.server import build_server, _load_tool_error_class


class WorkerScope(unittest.TestCase):
    def test_same_agent_same_task_independent_archives_and_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            exchange = Exchange(repo)
            def worker(name):
                return build_server(exchange, client="codex", instance=name, home=tmp, private_home=tmp)
            a, b = worker("first"), worker("second")
            def call(server, name, **kw):
                return asyncio.run(server.call_tool(name, kw))
            def store(name):
                return client_store(repo, "codex", instance=name, home=tmp)
            call(a, "private_note", title="local", body="privateone")
            self.assertEqual(store("first").query(q="privateone", stage=None)["total"], 1)
            self.assertEqual(store("second").query(q="privateone", stage=None)["total"], 0)
            scope = dict(task_id="same", session_id="same")
            call(a, "context_capture", content="workerone", **scope)
            block = ContextArchive(store("first")).search("workerone", **scope)[0]["id"]
            self.assertEqual(ContextArchive(str(repo)).search("workerone", **scope), [])
            call(a, "context_expand", block_id=block, **scope)
            for tool, args in [("context_expand", dict(block_id=block, recursive=True)),
                               ("context_compress", dict(source_ids=[block], summary="other"))]:
                with self.assertRaises(_load_tool_error_class()):
                    call(b, tool, **scope, **args)
            with self.assertRaises(_load_tool_error_class()):
                call(a, "context_capture", content="missing task")
            with self.assertRaises(ValueError):
                build_server(exchange, client="codex", private_home=tmp)

    def test_generated_config_generates_identity_at_launch_only(self):
        import json
        snippet = json.dumps(_config_snippet(None, "codex", "generic", isolated_instance=True))
        self.assertIn("--isolated-instance", snippet)
        self.assertNotIn("worker-", snippet)
        self.assertTrue(build_parser().parse_args(["serve", "--agent", "codex",
                                                  "--isolated-instance"]).isolated_instance)
