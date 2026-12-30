"""No native account or network. Exercise the actual launcher and configuration."""
import io
import json
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import cli, launcher


class LaunchTests(unittest.TestCase):
    def test_serve_only_parser_matches_full_cli(self):
        small, sub = launcher.base_parser()
        launcher.add_serve(sub)
        full = cli.build_parser()
        for argv in (["serve"], ["--project", "serve", "serve", "--agent", "a"],
                     ["--memory-dir=mem", "--home", "home", "serve", "--team-peer", "b"],
                     ["--exchange-dir", "db", "serve", "--agent", "codex", "--isolated-instance"]):
            self.assertTrue(launcher._is_serve(argv))
            self.assertEqual(vars(small.parse_args(argv)), vars(full.parse_args(argv)))
        for argv in (["init"], ["--home", "serve", "status"], ["code", "serve"], ["--project", "serve"]):
            self.assertFalse(launcher._is_serve(argv))

    def test_controller_imports_and_project_open_are_deferred(self):
        code = """
import sys
from handoff_ledger_mcp import launcher, idle
def check(project, **kw):
    assert kw['client'] == 'probe'
    assert not any(m in sys.modules for m in ('handoff_ledger_mcp.exchange',
        'handoff_ledger_mcp.server', 'handoff_ledger_mcp.cli', 'mcp'))
    assert not (project.project / '.handoff-ledger').exists()
    ex = project.for_watch()
    assert ex.project == project.project and ex.database.is_file()
idle.serve = check
raise SystemExit(launcher.main(['--project',sys.argv[1],'serve','--agent','probe']))
"""
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, "-c", code, tmp], check=True, timeout=30)

    def test_public_exports_survive_lazy_loading(self):
        import handoff_ledger_mcp as package
        for name in package.__all__:
            self.assertIn(name, dir(package))
            self.assertIs(getattr(package, name), getattr(package, name))
        with self.assertRaises(AttributeError):
            getattr(package, "not_an_export")

    def test_setup_is_paste_ready_and_does_not_edit_client_files(self):
        with tempfile.TemporaryDirectory(prefix="two words ") as tmp:
            for fmt in ("codex", "cursor", "claude-code", "gemini-cli", "opencode"):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(launcher.main(["--project", tmp, "setup", fmt]), 0)
                client = "opencode-v2" if fmt == "opencode" else fmt
                expected = cli._config_snippet(Path(tmp).resolve(), fmt, client, installed=True)
                self.assertEqual(out.getvalue() if fmt == "codex" else json.loads(out.getvalue()), expected)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_opencode_v2_schema_and_v1_compatibility(self):
        def config(*argv):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(launcher.main(list(argv)), 0)
            return json.loads(out.getvalue())["mcp"]

        expected = {"type": "local", "command": [
            sys.executable, "-m", "handoff_ledger_mcp", "serve", "--agent", "opencode"]}
        v2 = {"servers": {"handoff-ledger": expected}}
        self.assertEqual(config("setup", "opencode"), v2)
        self.assertEqual(config("config", "--installed", "--format", "opencode-v2"), v2)
        self.assertEqual(config("config", "--installed", "--format", "opencode"),
                         {"handoff-ledger": dict(expected, enabled=True)})

    def test_failed_preflight_has_no_partial_configuration(self):
        out = io.StringIO()
        with patch("handoff_ledger_mcp.doctor.diagnose", return_value={"ok": False}) as probe, \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(launcher.main(["setup", "opencode", "--check"]), 1)
        probe.assert_called_once()
        self.assertEqual(out.getvalue(), "")

    def test_explicit_identity_and_successful_preflight(self):
        out = io.StringIO()
        with patch("handoff_ledger_mcp.doctor.diagnose", return_value={"ok": True}), redirect_stdout(out):
            self.assertEqual(launcher.main(["setup", "cursor", "--agent", "review", "--check"]), 0)
        cfg = json.loads(out.getvalue())["mcpServers"]["handoff-ledger"]
        self.assertEqual(cfg["args"][-2:], ["--agent", "review"])
        self.assertEqual(cfg["command"], sys.executable)
