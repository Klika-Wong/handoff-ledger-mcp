import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import hosts, providers


class ProviderAdapters(unittest.TestCase):
    def setUp(self):
        # Isolate these tests from the user's endpoint and proxy settings.
        clean = patch.object(hosts, "_env", side_effect=lambda: {"HTTPS_PROXY": "local-test"})
        clean.start()
        self.addCleanup(clean.stop)

    def test_inactive_local_claude_gateway_stops_before_launch(self):
        with patch.object(hosts, "_env", return_value={"ANTHROPIC_BASE_URL": "http://localhost:1"}), \
                patch.object(providers.socket, "create_connection", side_effect=OSError), \
                patch.object(providers.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "gateway"):
                providers.invoke("claude", "installed", "default", ".", "test")
            run.assert_not_called()

    def test_real_argument_boundaries_and_replies(self):
        reply = json.dumps({"summary": "42"})
        payloads = {
            "claude": json.dumps(dict(subtype="success", is_error=False, result=reply)),
            "gemini": json.dumps(dict(response=reply, stats={"tools": {"totalCalls": 0}})),
            "opencode": "\n".join(json.dumps(e) for e in [
                dict(type="step_start"),
                dict(type="text", part={"text": reply[:5]}),
                dict(type="text", part={"text": reply[5:]}),
                dict(type="step_finish", part={"reason": "stop"})]),
        }
        for name, raw in payloads.items():
            with self.subTest(name=name), patch.object(providers.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, stdout=raw, stderr="")
                path = ("node.exe", "gemini.js") if name == "gemini" else name
                fn = hosts._bound_responder(path, name, "default", "Inspect the data")
                self.assertEqual(fn({"summary": "a&b|c%"}), "42")
                cmd, options = run.call_args.args[0], run.call_args.kwargs
                self.assertIn("a&b|c%", options["input"])
                self.assertNotIn("a&b|c%", " ".join(cmd))
                self.assertFalse(options.get("shell"))
                self.assertFalse(Path(options["cwd"]).exists())
                self.assertNotIn("--model", cmd)
                if name == "gemini":
                    self.assertEqual(cmd[:2], list(path))
                    self.assertIn("--admin-policy", cmd)
                elif name == "claude":
                    self.assertEqual(cmd[cmd.index("--tools")+1], "")
                    self.assertIn("--strict-mcp-config", cmd)
                else:
                    self.assertEqual(options["env"]["OPENCODE_PERMISSION"], '{"*":"deny"}')

    def test_rejects_incomplete_and_tool_events(self):
        with self.assertRaises(ValueError):
            providers._parse("claude", '{"subtype":"success","is_error":true,"result":"x"}')
        with self.assertRaises(ValueError):
            providers._parse("gemini", '{"response":"x","stats":{"tools":{"totalCalls":1}}}')
        for line in ('{"type":"text","part":{"text":"x"}}', '{"type":"error"}', '{"type":"tool_use"}'):
            with self.assertRaises(ValueError):
                providers._parse("opencode", line)

    def test_nonzero_or_timeout_hides_raw_diagnostics(self):
        with tempfile.TemporaryDirectory() as root, patch.object(providers.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, stdout="", stderr="403 private-line")
            with self.assertRaisesRegex(ValueError, "403") as failure:
                providers.invoke("claude", "installed", "default", root, "hello")
            self.assertNotIn("private-line", str(failure.exception))
            run.side_effect = subprocess.TimeoutExpired("test", 5)
            with self.assertRaisesRegex(ValueError, "timeout"):
                providers.invoke("opencode", "installed", "default", root, "test")
            self.assertEqual(run.call_count, 2)

    def test_reject_invalid_model_before_launch(self):
        with patch.object(providers.subprocess, "run") as run:
            for name, model in [("gemini", "--version"), ("claude", "bad/arg"),
                                ("opencode", "arbitrary"), ("opencode", "x/--reset")]:
                with self.assertRaises(ValueError):
                    providers.invoke(name, "installed", model, ".", "test")
            run.assert_not_called()
