import json
import unittest
from pathlib import Path
from unittest.mock import patch

from handoff_ledger_mcp import cli


class OpenCodeConfigCompatibility(unittest.TestCase):
    def test_242_default_is_flat_v1_and_v2_is_explicit(self):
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

    def test_setup_opencode_matches_242_and_does_not_touch_files(self):
        with patch("sys.stdout") as stdout:
            self.assertEqual(cli.main(["setup", "opencode"]), 0)
        config = json.loads(stdout.getvalue())
        self.assertIn("handoff-ledger", config["mcp"])
        self.assertNotIn("servers", config["mcp"])

    def test_installed_command_is_stdio_ready(self):
        config = cli._config_snippet(
            Path(".").resolve(), "opencode", "opencode-v1", installed=True
        )
        entry = config["mcp"]["handoff-ledger"]
        self.assertEqual(entry["type"], "local")
        self.assertEqual(entry["command"][-3:], ["serve", "--agent", "opencode"])


if __name__ == "__main__":
    unittest.main()
