import tempfile
import unittest
from pathlib import Path

from handoff_ledger_mcp.evidence import EvidenceError, build_manifest, verify_manifest


class TestEvidence(unittest.TestCase):
    def test_build_and_verify_detects_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "app.py"
            target.write_text("print('v1')\n", encoding="utf-8")

            manifest = build_manifest(root, ["app.py"])
            self.assertEqual(len(manifest["files"]), 1)
            self.assertTrue(verify_manifest(root, manifest)["ok"])

            target.write_text("print('v2')\n", encoding="utf-8")
            check = verify_manifest(root, manifest)
            self.assertFalse(check["ok"])
            self.assertTrue(check["problems"])

    def test_rejects_sensitive_and_internal_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
            internal = root / ".handoff-ledger"
            internal.mkdir()
            (internal / "notes.txt").write_text("internal\n", encoding="utf-8")

            for bad in (".env", "../escape.txt", ".handoff-ledger/notes.txt"):
                with self.assertRaises(EvidenceError):
                    build_manifest(root, [bad])


if __name__ == "__main__":
    unittest.main()
