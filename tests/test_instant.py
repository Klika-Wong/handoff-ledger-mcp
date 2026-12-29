"""The one-command path must never need real accounts during CI."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, hosts, instant
from handoff_ledger_mcp.cli import main


class Instant(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name).resolve()
        self.available = {"codex": "/installed/codex", "antigravity": "/installed/agy"}
        self.models = {"codex": ["gpt-6-astra", "other"],
                       "antigravity": ["gemini-4-neon-high", "gemini-4-neon-low"]}
        self.sent = []
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        mock = self.stack.enter_context
        mock(patch.object(hosts, "executable", side_effect=lambda h, p: self.available.get(h)))
        self.catalog = mock(patch.object(hosts, "catalog",
                                         side_effect=lambda p, h: dict(models=self.models[h])))
        self.session = mock(patch.object(hosts, "_antigravity_session", side_effect=self.acp))
        self.codex = mock(patch.object(hosts, "_codex_with_usage",
                                      side_effect=lambda p, m, d, text: self.reply(m, text)))

    def reply(self, model, prompt):
        packet = json.loads(prompt.split("Shared task data:\n", 1)[1])
        self.sent.append((model, packet))
        return json.dumps(dict(summary="42 AB123")), None

    @contextlib.contextmanager
    def acp(self, path, directory):
        self.assertEqual(list(Path(directory).iterdir()), [])
        yield self.models["antigravity"], self.reply

    def cli(self, *args, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = main(["--project", str(self.path), *args])
        self.assertEqual(status, code, out.getvalue())
        return out.getvalue()

    def test_presence_and_preview_without_ledger(self):
        self.assertIn("antigravity", self.cli("clients"))
        self.catalog.assert_not_called()
        result = json.loads(self.cli("run", "test", "--dry-run", "--json"))
        self.assertEqual(result["route"][0]["model"], "gemini-4-neon-low")
        self.assertFalse((self.path / ".handoff-ledger").exists())
        self.session.assert_not_called()
        self.assertEqual(self.sent, [])

    def test_first_sign_in_without_codex_cache(self):
        data = json.dumps(dict(models=[dict(slug="test-mini", visibility="list"),
                                      dict(slug="hidden", visibility="hide")]))
        with patch.dict(hosts.os.environ, CODEX_HOME=str(self.path)), patch.object(
                hosts.subprocess, "run") as query:
            query.return_value.stdout = data
            self.assertEqual(hosts._codex_models("codex"), (["test-mini"], "cli"))
            self.assertEqual(query.call_args.args[0], ["codex", "debug", "models"])
            (self.path / "models_cache.json").write_text(data, encoding="utf-8")
            self.assertEqual(hosts._codex_models("codex"), (["test-mini"], "cli_cache"))
            query.assert_called_once()

    def test_unknown_session_fails_before_any_inference(self):
        self.session.side_effect = ValueError("login expired")
        self.cli("run", "test", code=1)
        self.codex.assert_not_called()
        self.assertFalse((self.path / ".handoff-ledger").exists())

    def test_changed_topic_stops_before_forwarding(self):
        original = Exchange.task_handoff
        def change(ex, topic, *args, **kwargs):
            note = original(ex, topic, *args, **kwargs)
            if not args and note["revision"] == 2:
                note["summary"] = "unrelated change"
            return note
        with patch.object(Exchange, "task_handoff", change):
            self.cli("run", "test", code=1)
        self.codex.assert_not_called()
        self.assertEqual(len(self.sent), 1)

    def test_two_real_ledger_deliveries_even_if_answers_identical(self):
        ex = Exchange(self.path)
        ex.task_handoff("private", "not in the packet", files=[])
        result = json.loads(self.cli("run", "17 + 25", "--json"))
        self.assertTrue(result["reviewed"])
        self.assertEqual(result["answer"], "42 AB123")
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0][1]["summary"], "17 + 25")
        self.assertEqual(self.sent[1][1]["summary"], "17 + 25\n[antigravity] 42 AB123")
        self.assertEqual(self.sent[1][1]["revision"], 2)
        self.assertNotIn("not in the packet", str(self.sent))
        self.assertEqual(self.catalog.call_count, 1)
        self.session.assert_called_once()
        topic = result["topic"]
        self.assertEqual(ex.task_handoff(topic)["revision"], 3)
        self.assertIn("[antigravity]", self.cli("resume", topic))
        with ex.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM peer_listeners").fetchone()[0], 0)

    def test_reverse_and_exact_model(self):
        self.cli("run", "hello", "--from", "codex:other")
        self.assertEqual([m for m, _ in self.sent], ["other", "gemini-4-neon-low"])

    def test_draft_is_visible_before_review(self):
        import sys
        def review(path, model, directory, prompt):
            self.assertIn("42 AB123", sys.stdout.getvalue())
            return json.dumps(dict(summary="checked")), None
        self.codex.side_effect = review
        output = self.cli("run", "test")
        self.assertLess(output.index("42 AB123"), output.index("checked"))

    def test_invalid_route_never_sends_or_writes(self):
        for args in (("--from", "codex:missing"), ("--to", "antigravity:missing"),
                     ("--to", "codex", "--from", "codex"), ("--from", "missing")):
            self.cli("run", "test", *args, code=1)
        self.cli("run", " ", code=1)
        self.cli("run", "x"*1201, code=1)
        self.cli("run", "password=" + "z"*10, code=1)
        self.assertEqual(self.sent, [])
        self.assertFalse((self.path / ".handoff-ledger").exists())

    def test_only_one_or_missing_client(self):
        self.available.pop("antigravity")
        self.cli("run", "test", "--to", "codex", code=1)
        self.cli("run", "test", "--from", "antigravity", code=1)
        self.assertEqual(self.sent, [])
        result = json.loads(self.cli("run", "test", "--json"))
        self.assertFalse(result["reviewed"])
        self.assertEqual(len(self.sent), 1)
        self.available.clear()
        self.cli("run", "test", code=1)
        self.assertEqual(len(self.sent), 1)

    def test_failed_second_turn_preserves_draft_and_stops(self):
        self.codex.side_effect = ValueError("no completed answer")
        error = self.cli("run", "test", "--from", "antigravity", code=1)
        self.assertIn("hl resume run-", error)
        ex = Exchange(self.path)
        topic = ex.list_handoffs()[0]["task_id"]
        self.assertEqual(ex.task_handoff(topic)["revision"], 2)
        self.assertEqual(self.codex.call_count, 1)
        with ex.connect() as db:
            self.assertEqual(db.execute("SELECT status FROM peer_deliveries WHERE agent='codex'").fetchone()[0],
                             "uncertain")

    def test_no_forwarding_of_rejected_or_unexpected_content(self):
        self.codex.side_effect = lambda *a: (json.dumps(dict(summary="password=" + "z"*10)), None)
        self.cli("run", "test", "--from", "codex", code=1)
        self.assertEqual(self.sent, [])

    def test_project_paths_are_never_executed(self):
        from handoff_ledger_mcp import providers
        fake = self.path / "opencode.exe"
        fake.touch()
        self.assertIsNone(providers._installed(fake, self.path))
        self.assertEqual(self.sent, [])

    def test_more_installed_clients_still_only_select_two(self):
        self.available.update(claude="/c", gemini="/g", opencode="/o")
        for name in ("claude", "gemini", "opencode"):
            self.assertIn(name, self.cli("clients"))
        def planned(*args):
            return [item["host"] for item in json.loads(
                self.cli("run", "test", "--dry-run", "--json", *args))["route"]]
        self.assertEqual(planned(), ["antigravity", "codex"])
        self.assertEqual(planned("--from", "gemini", "--to", "claude"), ["gemini", "claude"])
        self.assertEqual(planned("--only", "opencode:vendor/model"), ["opencode"])
        self.cli("run", "test", "--only", "opencode:../bad", code=1)
        self.cli("run", "test", "--only", "codex", "--to", "claude", code=1)
        self.assertEqual(self.sent, [])
