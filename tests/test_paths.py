import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from handoff_ledger_mcp.exchange import ConnectorError, Exchange
from handoff_ledger_mcp.memory_flow import MemoryFlow, MemoryFlowError
from handoff_ledger_mcp.paths import normalize_system_prefix
from handoff_ledger_mcp.pool_import import PoolImportError, _validated_pool_root


class TestSystemPaths(unittest.TestCase):
    @patch("handoff_ledger_mcp.paths.sys.platform", "darwin")
    def test_macos_system_prefix_only(self):
        class MacPath(PurePosixPath):
            def readlink(self):
                return MacPath("private/var" if self.name == "var" else "/private/tmp")

        with patch("handoff_ledger_mcp.paths.Path", MacPath):
            for name in ("var", "tmp"):
                self.assertEqual(normalize_system_prefix(MacPath(f"/{name}/repo")),
                                 MacPath(f"/private/{name}/repo"))
            for raw in ("/tmp", "/var", "/tmp/../repo", "/home/var/repo", "/other/repo"):
                self.assertEqual(normalize_system_prefix(MacPath(raw)), MacPath(raw))
            with patch.object(MacPath, "readlink", return_value=MacPath("/unexpected")):
                self.assertEqual(normalize_system_prefix(MacPath("/var/repo")), MacPath("/var/repo"))

    def test_temp_root_and_nested_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(Exchange(root).project, root.resolve())
            self.assertEqual(MemoryFlow(root).project, root.resolve())
            self.assertEqual(_validated_pool_root(root), root.resolve())
            target = root / "target"
            (target / "repo").mkdir(parents=True)
            link = root / "alias"
            try:
                link.symlink_to(target, target_is_directory=True)
            except OSError:
                # Windows installations without symlink privileges still exercise the checks.
                with patch("pathlib.Path.is_symlink", lambda path: path == link):
                    self.assert_link_refused(link / "repo")
            else:
                self.assert_link_refused(link / "repo")

    def assert_link_refused(self, path):
        with self.assertRaisesRegex(ConnectorError, "linked project"):
            Exchange(path)
        with self.assertRaisesRegex(MemoryFlowError, "symlinks"):
            MemoryFlow(path)
        with self.assertRaisesRegex(PoolImportError, "symlinks"):
            _validated_pool_root(path)
