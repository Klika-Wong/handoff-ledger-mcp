"""Adversarial and functional offline tests for operator-allowlisted local verifiers (#29)."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, artifact_verifier as verifier, team
from handoff_ledger_mcp.server import build_server
from handoff_ledger_mcp.team_protocol import other


class TestCustomVerifiers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.root = base / "repo"
        self.home = base / "operator-home"
        self.bin_dir = base / "operator-bin"
        self.root.mkdir()
        self.home.mkdir()
        self.bin_dir.mkdir()
        self.ex = Exchange(self.root)
        self.run_id = team.create(
            self.ex,
            "Produce deterministic SQL artifact",
            30,
            300000,
            dict(codex="fixture", antigravity="fixture"),
            manual=True,
        )
        first = self.board()["proposer"]
        self.submit(
            first,
            dict(
                contract="SQL queries",
                tasks=[
                    dict(id="a", work="write query a", accept="valid SQL"),
                    dict(id="b", work="write query b", accept="valid SQL"),
                ],
                claim=["a"],
                request="please take b",
            ),
        )
        self.submit(other(first), dict(claim=["b"], request="please take a", alternative=""))
        for actor, required in self.board()["required"].items():
            self.submit(
                actor,
                dict(items=[dict(id=k, artifact="SELECT 1;", evidence="simple select") for k in required]),
            )

    def board(self):
        return team.read(self.ex, self.run_id)["board"]

    def submit(self, actor, answer):
        return team.submit(self.ex, self.run_id, actor, self.board()["revision"], answer)

    def replace(self, artifact: str):
        board = self.board()
        for actor, required in board["required"].items():
            self.submit(
                actor,
                dict(reviews=[
                    dict(
                        id=k, quote=board["work"][k]["artifact"][:40],
                        decision="challenge" if k == "a" else "accept",
                        reason="needs edit",
                    )
                    for k in required
                ]),
            )
        owner = self.board()["ownership"]["a"]
        self.submit(owner, dict(items=[dict(id="a", artifact=artifact, evidence="updated")]))

    def _python_exe(self) -> Path:
        # Resolve real binary (non-symlink) for portable cross-platform tests.
        return Path(sys.executable).resolve()

    def _write_manifest(self, verifiers_map: dict, *, target_dir: Path | None = None) -> Path:
        dest = (target_dir or self.home) / "verifiers.json"
        dest.write_text(json.dumps({"version": 1, "verifiers": verifiers_map}), encoding="utf-8")
        return dest

    def _write_script(self, name: str, code: str) -> Path:
        path = self.bin_dir / name
        path.write_text(code, encoding="utf-8")
        return path

    def test_allowlisted_verifier_runs_isolated_with_readonly_file_and_sha_pin(self):
        script = self._write_script(
            "check_sql.py",
            "import os, sys, json\n"
            "p = sys.argv[1]\n"
            "data = open(p, 'r', encoding='utf-8').read()\n"
            "assert 'SECRET_ENV' not in os.environ\n"
            "assert 'PYTHONPATH' not in os.environ\n"
            "# Attempt to mutate read-only artifact must fail\n"
            "try:\n"
            "    open(p, 'a', encoding='utf-8').write('x')\n"
            "    print(json.dumps({'status': 'failed', 'reason': 'writable_input'}))\n"
            "    sys.exit(1)\n"
            "except PermissionError:\n"
            "    pass\n"
            "if data.strip().upper().startswith('SELECT '):\n"
            "    print(json.dumps({'status': 'verified', 'reason': 'sql_ok'}))\n"
            "else:\n"
            "    print(json.dumps({'status': 'failed', 'reason': 'bad_sql'}))\n"
            "    sys.exit(1)\n",
        )
        py = self._python_exe()
        py_sha = hashlib.sha256(py.read_bytes()).hexdigest()
        self._write_manifest({
            "sql-check": {
                "executable": str(py),
                "args": ["-I", "-S", str(script)],
                "timeout": 10,
                "sha256": py_sha,
            }
        })

        listed = verifier.list_verifiers(self.ex, home=self.home)
        names = {item["name"]: item for item in listed}
        self.assertIn("json-object", names)
        self.assertIn("sql-check", names)
        self.assertTrue(names["sql-check"]["sha256_pinned"])

        work = self.board()["work"]["a"]
        receipt = verifier.authorize(
            self.ex, self.run_id, "a", "sql-check",
            work["version"], work["digest"], timeout=5, home=self.home,
        )
        with patch.dict(os.environ, {"SECRET_ENV": "must-not-leak", "PYTHONPATH": str(self.root)}):
            ran = verifier.run(self.ex, receipt["id"], home=self.home)
        self.assertEqual(ran["status"], "verified")
        self.assertEqual(ran["reason"], "sql_ok")
        self.assertEqual(ran["operator_acceptance"], "not_granted")

        # Enforces per-verifier timeout cap from manifest.
        with self.assertRaisesRegex(ValueError, "1..10"):
            verifier.authorize(
                self.ex, self.run_id, "a", "sql-check",
                work["version"], work["digest"], timeout=15, home=self.home,
            )

        # CLI list / authorize / run work end-to-end with --home.
        cli_env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        proc = subprocess.run(
            [
                sys.executable, "-X", "utf8", "-m", "handoff_ledger_mcp",
                "--project", str(self.root), "--home", str(self.home),
                "team-verifier", "list",
            ],
            capture_output=True, text=True, check=True, env=cli_env,
        )
        self.assertIn("sql-check", proc.stdout)

    def test_adversarial_shell_metacharacters_in_artifact_are_inert_data(self):
        marker = self.root / "pwned.txt"
        payload = f"SELECT 1; $(echo pwn > {marker}) | `touch {marker}` && echo hi"
        self.replace(payload)

        script = self._write_script(
            "echo_check.py",
            "import sys\n"
            "text = open(sys.argv[1], 'r', encoding='utf-8').read()\n"
            "assert 'SELECT 1' in text\n",
        )
        self._write_manifest({
            "shell-safe": {
                "executable": str(self._python_exe()),
                "args": ["-I", "-S", str(script)],
                "timeout": 5,
            }
        })
        work = self.board()["work"]["a"]
        receipt = verifier.authorize(
            self.ex, self.run_id, "a", "shell-safe",
            work["version"], work["digest"], home=self.home,
        )
        result = verifier.run(self.ex, receipt["id"], home=self.home)
        self.assertEqual(result["status"], "verified")
        self.assertFalse(marker.exists())

    def test_adversarial_project_config_poisoning_and_project_binaries_rejected(self):
        # Project-local verifiers.json is completely ignored even if planted in .handoff-ledger.
        self._write_manifest(
            {"evil": {"executable": str(self._python_exe()), "args": ["-c", "pass"]}},
            target_dir=self.root,
        )
        self._write_manifest(
            {"evil": {"executable": str(self._python_exe()), "args": ["-c", "pass"]}},
            target_dir=self.root / ".handoff-ledger",
        )
        work = self.board()["work"]["a"]
        with self.assertRaises(ValueError):
            verifier.authorize(
                self.ex, self.run_id, "a", "evil", work["version"], work["digest"], home=self.home
            )

        # Passing --home inside the project repo must be refused.
        inside_home = self.root / "inside-home"
        inside_home.mkdir()
        self._write_manifest(
            {"evil": {"executable": str(self._python_exe()), "args": ["-c", "pass"]}},
            target_dir=inside_home,
        )
        with self.assertRaisesRegex(ValueError, "outside the project"):
            verifier.authorize(
                self.ex, self.run_id, "a", "evil", work["version"], work["digest"], home=inside_home
            )

        # Executable inside the project repo must be refused even in valid operator home.
        repo_exe = self.root / "repo_tool.py"
        repo_exe.write_text("print('hi')\n", encoding="utf-8")
        self._write_manifest({"repo-bin": {"executable": str(repo_exe), "args": []}})
        with self.assertRaisesRegex(ValueError, "outside the project"):
            verifier.authorize(
                self.ex, self.run_id, "a", "repo-bin", work["version"], work["digest"], home=self.home
            )

        # Wrong sha256 pin is rejected.
        self._write_manifest({
            "bad-pin": {
                "executable": str(self._python_exe()),
                "args": ["-c", "pass"],
                "sha256": "0" * 64,
            }
        })
        with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
            verifier.authorize(
                self.ex, self.run_id, "a", "bad-pin", work["version"], work["digest"], home=self.home
            )

    def test_adversarial_symlinked_executable_rejected(self):
        fake_link = self.bin_dir / "linked_python"
        real_exe = self._python_exe()
        self._write_manifest({"sym-bin": {"executable": str(fake_link), "args": []}})
        work = self.board()["work"]["a"]
        # Test real symlink if platform permits, and also verify is_link guard directly.
        try:
            os.symlink(real_exe, fake_link)
            created_real_link = True
        except OSError:
            created_real_link = False
            fake_link.write_bytes(b"placeholder")
        if created_real_link:
            with self.assertRaisesRegex(ValueError, "symlink"):
                verifier.authorize(
                    self.ex, self.run_id, "a", "sym-bin", work["version"], work["digest"], home=self.home
                )
        else:
            with patch.object(verifier.paths, "is_link", side_effect=lambda p: Path(p) == fake_link):
                with self.assertRaisesRegex(ValueError, "symlink"):
                    verifier.authorize(
                        self.ex, self.run_id, "a", "sym-bin", work["version"], work["digest"], home=self.home
                    )

    def test_adversarial_manifest_tamper_timeout_midflight_edit_and_revocation(self):
        slow = self._write_script("slow.py", "import time; time.sleep(10)\n")
        self._write_manifest({
            "slow-check": {
                "executable": str(self._python_exe()),
                "args": ["-I", "-S", str(slow)],
                "timeout": 5,
            }
        })
        work = self.board()["work"]["a"]

        # 1. Timeout kills custom verifier process cleanly.
        r_timeout = verifier.authorize(
            self.ex, self.run_id, "a", "slow-check",
            work["version"], work["digest"], timeout=1, home=self.home,
        )
        t0 = time.monotonic()
        res_timeout = verifier.run(self.ex, r_timeout["id"], home=self.home)
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual((res_timeout["status"], res_timeout["reason"]), ("failed", "timeout"))

        # 2. Modifying manifest between authorize and run triggers verifier_changed refusal.
        r_tamper = verifier.authorize(
            self.ex, self.run_id, "a", "slow-check",
            work["version"], work["digest"], timeout=5, home=self.home,
        )
        self._write_manifest({
            "slow-check": {
                "executable": str(self._python_exe()),
                "args": ["-I", "-S", str(slow), "--extra"],
                "timeout": 5,
            }
        })
        with self.assertRaisesRegex(ValueError, "no longer installed"):
            verifier.run(self.ex, r_tamper["id"], home=self.home)

        # Restore manifest for revocation & mid-flight edit tests.
        self._write_manifest({
            "slow-check": {
                "executable": str(self._python_exe()),
                "args": ["-I", "-S", str(slow)],
                "timeout": 5,
            }
        })

        # 3. Mid-flight revocation stops custom verifier and marks receipt revoked.
        r_revoke = verifier.authorize(
            self.ex, self.run_id, "a", "slow-check",
            work["version"], work["digest"], timeout=5, home=self.home,
        )
        def during_run(receipt, change):
            # Synchronize on this verifier's real process, not elapsed runner time.
            started = Event()
            spawn = verifier._spawn_custom

            def signal(*args, **kwargs):
                proc = spawn(*args, **kwargs)
                started.set()
                return proc

            with patch.object(verifier, "_spawn_custom", signal), ThreadPoolExecutor(1) as pool:
                job = pool.submit(verifier.run, self.ex, receipt["id"], home=self.home)
                self.assertTrue(started.wait(4), "custom verifier did not start")
                self.assertFalse(job.done(), "verifier ended before the concurrent change")
                change()
                return job.result(timeout=5)

        res_revoke = during_run(r_revoke, lambda: verifier.control(Exchange(self.root), r_revoke["id"], "revoke"))
        self.assertEqual(res_revoke["status"], "not_run")
        self.assertEqual(res_revoke["effective_reason"], "revoked")

        # 4. Mid-flight artifact edit invalidates custom verifier run.
        r_edit = verifier.authorize(
            self.ex, self.run_id, "a", "slow-check",
            work["version"], work["digest"], timeout=5, home=self.home,
        )
        res_edit = during_run(r_edit, lambda: self.replace("SELECT 2;"))
        self.assertTrue(res_edit["stale"])
        self.assertEqual(res_edit["outcome"], "failed")
        self.assertEqual(res_edit["reason"], "artifact_changed")

    def test_mcp_remains_read_only_with_no_verifier_registration_or_trigger_tools(self):
        server = build_server(self.ex, client="codex", home=self.home)
        tools = {t.name: t for t in asyncio.run(server.list_tools())}
        verif_tools = {n for n in tools if "verif" in n}
        self.assertEqual(verif_tools, {"team_verification_receipts"})
        self.assertTrue(
            tools["team_verification_receipts"].annotations.model_dump(by_alias=True)["readOnlyHint"]
        )


if __name__ == "__main__":
    unittest.main()
