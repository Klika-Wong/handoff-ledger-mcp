import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from handoff_ledger_mcp import cli


class OpenCodeConfigCompatibility(unittest.TestCase):
    def test_enabled_flag_is_specific_to_v1(self):
        v1 = cli._config_snippet(None, "opencode", "opencode-v1", installed=True)
        self.assertEqual(v1["mcp"]["handoff-ledger"]["enabled"], True)
        self.assertNotIn("servers", v1["mcp"])
        self.assertNotIn("disabled", v1["mcp"]["handoff-ledger"])

        v2 = cli._config_snippet(None, "opencode", "opencode-v2", installed=True)
        self.assertEqual(
            set(v2["mcp"]["servers"]["handoff-ledger"]),
            {"type", "command"},
        )
        self.assertNotIn("enabled", v2["mcp"]["servers"]["handoff-ledger"])

    def test_setup_opencode_matches_v2_and_does_not_touch_files(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-m", "handoff_ledger_mcp", "setup", "opencode"],
                cwd=directory, check=True, capture_output=True, text=True,
            )
            self.assertEqual(list(Path(directory).iterdir()), [])
        config = json.loads(result.stdout)
        self.assertIn("handoff-ledger", config["mcp"]["servers"])
        self.assertNotIn("handoff-ledger", config["mcp"])
        with redirect_stdout(io.StringIO()) as explicit:
            self.assertEqual(cli.main(["config", "--installed", "--format", "opencode-v1"]), 0)
        self.assertEqual(json.loads(explicit.getvalue())["mcp"]["handoff-ledger"],
                         dict(config["mcp"]["servers"]["handoff-ledger"], enabled=True))

    def test_setup_version_and_handshake_are_independent(self):
        def config(*args):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["setup", *args]), 0)
            return json.loads(out.getvalue())["mcp"]

        current = config("opencode")
        self.assertEqual(current, config("opencode-v2"))
        expected = current["servers"]["handoff-ledger"]
        self.assertEqual(config("opencode-v1"), {"handoff-ledger": dict(expected, enabled=True)})
        self.assertEqual(config("opencode", "--opencode-legacy")["servers"]["handoff-ledger"],
                         dict(expected, protocol="legacy"))
        for client in ("opencode-v1", "cursor"):
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
                self.assertNotEqual(cli.main(["setup", client, "--opencode-legacy"]), 0)
                self.assertEqual(out.getvalue(), "")

    def test_installed_command_is_stdio_ready(self):
        config = cli._config_snippet(
            Path(".").resolve(), "opencode", "opencode-v1", installed=True
        )
        entry = config["mcp"]["handoff-ledger"]
        self.assertEqual(entry["type"], "local")
        self.assertEqual(entry["command"][-3:], ["serve", "--agent", "opencode"])


if __name__ == "__main__":
    unittest.main()
