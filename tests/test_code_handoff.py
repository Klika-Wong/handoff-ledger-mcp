"""Real local test processes, deterministic provider replies, no model accounts."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, coding, hosts
from handoff_ledger_mcp.cli import main


class CodeHandoff(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.source = self.root / "totals.py"
        self.source.write_bytes(b"# existing WIP\r\ndef total(a, b):\r\n    return 0\r\n")
        self.check = self.root / "test_totals.py"
        self.check.write_text(
            "import unittest\nfrom totals import total\nclass Tests(unittest.TestCase):\n"
            "    def test_one(self): self.assertEqual(total(2,0),2)\n"
            "    def test_both(self): self.assertEqual(total(2,3),5)\n", encoding="utf8")
        self.files = ["--file", self.source.name, "--test", self.check.name]
        self.calls = []
        installed = patch.object(hosts, "executable", side_effect=lambda name, _root:
                                 {"claude": "/a", "opencode": "/b"}.get(name))
        installed.start()
        self.addCleanup(installed.stop)
        invoke = patch.object(hosts, "_invoke", side_effect=self.reply)
        self.invoke = invoke.start()
        self.addCleanup(invoke.stop)

    def reply(self, path, host, model, prompt, **kwargs):
        data = json.loads(prompt.split("\nData:\n", 1)[1])
        self.calls.append(data)
        old, new = ("return 0", "return a") if len(self.calls) == 1 else ("return a", "return a + b")
        return json.dumps({"summary": host, "edits": [{"old": old, "new": new}]}), None

    def cli(self, *args, code=0, review=False, files=None):
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            rc = main(["--project", str(self.root), "code", "Implement sum",
                       *(files or self.files), *args, *([] if review else ["--yes"])])
        self.assertEqual(rc, code, stream.getvalue())
        return stream.getvalue()

    def topic(self):
        return Exchange(self.root).list_handoffs()[0]["task_id"]

    def test_handoff_uses_current_half_edited_file_and_real_test_failures(self):
        original = self.check.read_bytes()
        output = self.cli()
        self.assertIn("failed test_both", output)
        self.assertIn("return a", self.calls[1]["source"])
        self.assertIn("test_both", self.calls[1]["previous"]["tests"][0])
        self.assertIn(b"# existing WIP\r\n", self.source.read_bytes())
        self.assertEqual(self.check.read_bytes(), original)
        note = Exchange(self.root).task_handoff(self.topic())
        self.assertEqual(note["revision"], 5)
        self.assertTrue(note["receipt"]["verified"])
        self.assertEqual(note["checks"][0]["status"], "passed")
        self.assertEqual(len(list(Exchange(self.root).directory.glob("*.bak"))), 2)

    def test_later_invocation_resumes_failed_checkpoint(self):
        self.cli("--only", "claude", code=1)
        topic = self.topic()
        self.cli("--take-over", topic, "--to", "opencode")
        self.assertEqual(self.calls[-1]["previous"]["author"], "claude")
        self.assertEqual(self.calls[-1]["previous"]["revision"], 3)
        self.assertEqual(Exchange(self.root).task_handoff(topic)["author"], "opencode")

    def test_stale_input_stops_before_sending(self):
        self.cli("--only", "claude", code=1)
        self.check.write_text("changed", encoding="utf8")
        self.cli("--take-over", self.topic(), "--to", "opencode", code=1)
        self.assertEqual(len(self.calls), 1)

    def test_cannot_swap_test_and_source_on_takeover(self):
        self.cli("--only", "claude", code=1)
        self.cli("--take-over", self.topic(), "--to", "opencode", code=1,
                 files=["--file", self.check.name, "--test", self.source.name])
        self.assertEqual(len(self.calls), 1)

    def test_skip_only_suite_is_not_a_pass(self):
        self.check.write_text("import unittest\nclass T(unittest.TestCase):\n"
                              "    @unittest.skip('not ready')\n    def test_x(self): pass\n", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "did not confirm"):
            coding._test(self.root, coding._runner(self.root, self.check.name))

    def test_concurrent_edit_survives(self):
        def change(*args, **kwargs):
            self.source.write_text("someone else", encoding="utf8")
            return self.reply(*args, **kwargs)
        self.invoke.side_effect = change
        with patch.object(coding, "_test") as run:
            self.cli(code=1)
            run.assert_not_called()
        self.assertEqual(self.source.read_text(), "someone else")

    def test_rejects_extra_command_duplicate_anchors_and_overlap(self):
        for edits in ([dict(old="a", new="x")], [dict(old="ab", new="x"), dict(old="bc", new="y")],
                      [dict(old="abc", new="x", command="untrusted")]):
            with self.assertRaises(ValueError):
                coding._apply(b"abca", edits)
        self.invoke.side_effect = lambda *a, **k: ('{"summary":"x","edits":[],"run":"x"}', None)
        with patch.object(coding, "_test") as test:
            self.cli(code=1)
            test.assert_not_called()

    def test_dry_run_and_decline_do_not_edit(self):
        old = self.source.read_bytes()
        self.cli("--dry-run")
        self.assertFalse((self.root / ".handoff-ledger").exists())
        self.invoke.assert_not_called()
        with patch("builtins.input", return_value="no"), patch.object(coding, "_test") as test:
            self.cli(code=1, review=True)
            test.assert_not_called()
        self.assertEqual(self.source.read_bytes(), old)

    def test_denies_sensitive_or_out_of_scope_files(self):
        for name in ("../outside.py", ".env", "totals.py"):
            self.cli(files=["--file", name, "--test", "totals.py"], code=1)
        self.source.write_text("password=" + "x"*12, encoding="utf8")
        self.cli(code=1)
        self.invoke.assert_not_called()

    def test_test_mutation_cannot_be_recorded_as_passing(self):
        def mutate(*args):
            self.check.write_text("new tests", encoding="utf8")
            return dict(command="test", exit_code=0, result="passed")
        with patch.object(coding, "_test", side_effect=mutate):
            self.cli(code=1)
        self.assertEqual(Exchange(self.root).task_handoff(self.topic())["checks"], [])

    @unittest.skipUnless(shutil.which("node"), "Node not installed")
    def test_node_runner(self):
        test = self.root / "check.cjs"
        test.write_text("require('node:test')('sum', () => { require('node:assert').equal(1+1, 2) })",
                        encoding="utf8")
        check = coding._test(self.root, coding._runner(self.root, test.name))
        self.assertEqual(check["exit_code"], 0)
