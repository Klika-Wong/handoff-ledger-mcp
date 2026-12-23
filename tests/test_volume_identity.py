import copy
import os
import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp.evidence import build_manifest, verify_manifest, EvidenceError


class VolumeIdentity(unittest.TestCase):
    def test_project_identity_remains_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_bytes(b"payload")
            original = build_manifest(root, ["a.py"])
            for part, change in ((0, 1), (0, 1 << 45), (1, 1)):
                manifest = copy.deepcopy(original)
                manifest["project"]["dev_ino"][part] ^= change
                with self.assertRaisesRegex(EvidenceError, "identity mismatch"):
                    verify_manifest(root, manifest)

    @unittest.skipUnless(os.name == "nt", "Windows volume serials")
    def test_legacy_windows_receipt_and_changed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "a.py"
            target.write_bytes(b"abc")
            legacy = build_manifest(root, ["a.py"])
            legacy["project"]["dev_ino"][0] &= 0xffffffff
            self.assertTrue(verify_manifest(root, legacy)["ok"])
            target.write_bytes(b"def")
            self.assertFalse(verify_manifest(root, legacy)["ok"])
