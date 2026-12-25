"""Deterministic SQLite sidecar races without weakening core/link checks."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp.exchange import ConnectorError, Exchange
from handoff_ledger_mcp.memory_flow import MemoryFlow, MemoryFlowError, _writer_lock


class StorageRaces(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ex = Exchange(self.root)
        self.memory = MemoryFlow(self.root)
        self.stores = [
            (self.ex.database, self.ex.connect, ConnectorError, "is_file"),
            (self.memory.root / "writer.sqlite3", lambda: _writer_lock(self.memory),
             MemoryFlowError, "exists"),
        ]

    def test_disappearing_sidecars_allow_connection(self):
        for core, connect, _, probe in self.stores:
            for suffix in ("-journal", "-wal", "-shm"):
                target = Path(str(core) + suffix)
                target.write_bytes(b"synthetic sidecar")
                original = getattr(Path, probe)
                def disappears(path):
                    found = original(path)
                    if path == target and found:
                        path.unlink()  # A SQLite commit between the probe and final stat.
                    return found
                with self.subTest(core=core.name, suffix=suffix), patch.object(Path, probe, disappears):
                    with connect():
                        pass
                self.assertFalse(target.exists())
                self.assertTrue(core.exists())

    def test_pending_delete_sidecars_allow_zero_links(self):
        original = Path.stat
        for core, connect, _, _ in self.stores:
            for suffix in ("-journal", "-wal", "-shm"):
                target = Path(str(core) + suffix)
                # The name is already absent, but Windows can briefly return a
                # pending-delete file's metadata with no remaining links.
                values = list(original(core))
                values[3] = 0
                def pending_delete(path, *args, **kwargs):
                    return os.stat_result(values) if path == target else original(path, *args, **kwargs)
                with self.subTest(core=core.name, suffix=suffix), patch.object(Path, "stat", pending_delete):
                    with connect():
                        pass

    def test_disappearing_core_is_not_ignored_or_recreated(self):
        for core, connect, _, probe in self.stores:
            original = getattr(Path, probe)
            def disappears(path):
                found = original(path)
                if path == core and found:
                    path.unlink()
                return found
            with self.subTest(core=core.name), patch.object(Path, probe, disappears):
                with self.assertRaises(FileNotFoundError):
                    with connect():
                        self.fail("missing core storage was accepted")
            self.assertFalse(core.exists())

    def test_zero_link_core_is_rejected(self):
        original = Path.stat
        for core, connect, error, _ in self.stores:
            def zero_links(path, *args, **kwargs):
                info = original(path, *args, **kwargs)
                if path == core:
                    values = list(info)
                    values[3] = 0
                    return os.stat_result(values)
                return info
            with self.subTest(core=core.name), patch.object(Path, "stat", zero_links):
                with self.assertRaises(error):
                    with connect():
                        self.fail("zero-link core storage was accepted")

    def test_hardlinked_sidecars_are_still_rejected(self):
        other = self.root / "link-target"
        other.write_bytes(b"synthetic storage")
        for core, connect, error, _ in self.stores:
            for suffix in ("-journal", "-wal", "-shm"):
                target = Path(str(core) + suffix)
                os.link(other, target)
                try:
                    with self.subTest(core=core.name, suffix=suffix), self.assertRaises(error):
                        with connect():
                            self.fail("hardlinked sidecar was accepted")
                finally:
                    target.unlink()

    def test_hardlinked_core_is_still_rejected(self):
        alias = self.root / "second-link"
        for core, connect, error, _ in self.stores:
            os.link(core, alias)
            try:
                with self.subTest(core=core.name), self.assertRaises(error):
                    with connect():
                        self.fail("hardlinked core storage was accepted")
            finally:
                alias.unlink()

    def test_symlink_checks_precede_disappearance_tolerance(self):
        # Deterministic on Windows hosts without symlink creation privileges.
        for core, connect, error, _ in self.stores:
            for suffix in ("", "-journal", "-wal", "-shm"):
                target = Path(str(core) + suffix)
                with self.subTest(core=core.name, suffix=suffix):
                    with patch.object(Path, "is_symlink", lambda path: path == target):
                        with self.assertRaises(error):
                            with connect():
                                self.fail("linked storage was accepted")

    def test_other_stat_errors_are_not_ignored(self):
        original = Path.stat
        for core, connect, _, _ in self.stores:
            for suffix in ("", "-journal", "-wal", "-shm"):
                target = Path(str(core) + suffix)
                def denied(path, *args, **kwargs):
                    if path == target and kwargs.get("follow_symlinks", True):
                        raise PermissionError("synthetic access denial")
                    return original(path, *args, **kwargs)
                with self.subTest(core=core.name, suffix=suffix), patch.object(Path, "stat", denied):
                    with self.assertRaises(PermissionError):
                        with connect():
                            self.fail("storage permission failure was ignored")


if __name__ == "__main__":
    unittest.main()
