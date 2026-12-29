"""Offline providers, real Git index and test processes."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, coding, discovery, expansion, hosts, providers, quota
from handoff_ledger_mcp.cli import main


def packet(*names):
    edits = [dict(file=name + ".py", old="return 0", new="return 1") for name in names]
    return json.dumps(dict(summary="complete helpers", edits=edits)), None


@unittest.skipUnless(shutil.which("git"), "Git needed")
class Automatic(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        for part in ("left", "right"):
            (self.root / (part + ".py")).write_bytes(
                f"def {part}():\r\n    return 0\r\n".encode())
            (self.root / f"test_{part}.py").write_text(
                f"import unittest\nfrom {part} import {part}\nclass Tests(unittest.TestCase):\n"
                f"    def test_{part}(self): self.assertEqual({part}(), 1)\n", encoding="utf8")
        (self.root / "unrelated.py").write_bytes(b"flag = False\n")
        for args in (["init", "-q"], ["add", "--", "."]):
            subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)
        (self.root / "left_local.py").write_bytes(b"left = right = 0\n")
        self.calls = []
        self.answers = [packet("left", "right")]
        for context in (patch.object(hosts, "executable", side_effect=lambda name, root:
                                     "/client" if name in ("claude", "gemini", "opencode") else None),
                        patch.object(hosts, "_invoke", side_effect=self.invoke)):
            context.start()
            self.addCleanup(context.stop)

    def invoke(self, path, host, model, prompt, **kwargs):
        self.calls.append((host, json.loads(prompt.split("\nData:\n", 1)[1])))
        answer = self.answers.pop(0)
        if answer == "exhausted":
            quota.inspect_failure('{"type":"error","error":{"code":"insufficient_quota"}}')
        if isinstance(answer, Exception):
            raise answer
        return answer() if callable(answer) else answer

    def run_task(self, *args, code=0, review=False):
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(buf):
            actual = main(["--project", str(self.root), "code", "finish left and right",
                           *args, *([] if review else ["--yes"])])
        self.assertEqual(actual, code, buf.getvalue())
        return buf.getvalue()

    def topic(self):
        return Exchange(self.root).list_handoffs()[0]["task_id"]

    def test_auto_and_dry_run(self):
        output = self.run_task("--dry-run")
        self.assertIn("left.py", output)
        self.assertNotIn("unrelated", output)
        self.assertNotIn("left_local", output)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.root / ".handoff-ledger").exists())
        self.assertIn("PASS", self.run_task())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(set(self.calls[0][1]["sources"]), {"left.py", "right.py"})
        note = Exchange(self.root).task_handoff(self.topic())
        self.assertTrue(note["receipt"]["verified"])
        self.assertEqual([c["exit_code"] for c in note["checks"]], [0, 0])
        self.assertIn(b"1\r\n", (self.root / "right.py").read_bytes())

    def test_quota_after_partial_edit(self):
        self.answers = [packet("left"), "exhausted", packet("right")]
        self.assertIn("quota exhausted", self.run_task("--from", "claude", "--to", "gemini"))
        self.assertEqual([host for host, _ in self.calls], ["claude", "claude", "gemini"])
        resumed = self.calls[-1][1]
        self.assertIn("return 1", resumed["sources"]["left.py"])
        self.assertIn("test_right", str(resumed["results"]))
        self.assertIn("quota exhausted", resumed["previous"]["progress"]["attempts"])
        self.assertEqual(len(Exchange(self.root).list_handoffs()), 1)

    def test_resume_after_all_exhausted(self):
        self.answers = ["exhausted"] * 3 + self.answers
        self.run_task("--from", "claude", "--to", "gemini", "--fallback", "opencode", code=1)
        self.assertEqual([host for host, _ in self.calls], ["claude", "gemini", "opencode"])
        topic = self.topic()
        self.assertIn("PASS", self.run_task("--take-over", topic, "--only", "gemini"))
        self.assertEqual(self.topic(), topic)

    def test_stop_unknown_and_detect_external_change(self):
        self.answers = [ValueError("403"), *self.answers]
        self.run_task(code=1)
        (self.root / "left.py").write_bytes(b"# amended\n")
        self.run_task("--take-over", self.topic(), code=1)
        self.assertEqual(len(self.calls), 1)

    def test_atomic_write_rollback(self):
        left, right = self.root / "left.py", self.root / "right.py"
        old = left.read_bytes(), right.read_bytes()
        replace = os.replace
        failed = []

        def fail_second(src, target):
            if Path(target) == right:
                failed.append(left.read_bytes())
                raise OSError("second file locked")
            return replace(src, target)

        with patch.object(os, "replace", side_effect=fail_second):
            self.run_task("--file", "left.py", "--file", "right.py",
                          "--test", "test_right.py", code=1)
        self.assertIn(b"return 1", failed[0])
        self.assertEqual(old, (left.read_bytes(), right.read_bytes()))

    def test_never_change_tests_or_overwrite_concurrent_edit(self):
        left = self.root / "left.py"
        self.answers = [packet("left", "test_right")]
        self.run_task(code=1)
        self.assertIn(b"return 0", left.read_bytes())

        def concurrent():
            left.write_bytes(b"# external work\n")
            return packet("left")

        self.answers = [concurrent]
        self.run_task(code=1)
        self.assertEqual(left.read_bytes(), b"# external work\n")

    def test_refuse_unapproved_sources_and_ambiguous_route(self):
        with patch("builtins.input", return_value="n"):
            self.run_task(code=1, review=True)
        self.run_task("--file", "left.py", code=1)
        self.run_task("--only", "claude", "--fallback", "gemini", code=1)
        self.assertEqual(self.calls, [])

    def seed(self, left, right="def right():\n    return 0\n"):
        for name, data in (("left.py", left), ("right.py", right)):
            (self.root / name).write_text(data, encoding="utf8")
        subprocess.run(["git", "add", "left.py", "right.py"], cwd=self.root, check=True, capture_output=True)
        selection = patch.object(discovery, "select", return_value=(["left.py"], ["test_left.py"]))
        selection.start()
        self.addCleanup(selection.stop)

    @staticmethod
    def request(*names):
        return json.dumps(dict(summary="read dependency", edits=[], need=names)), None

    def test_failed_stack_expands_before_live_relay(self):
        self.seed("from right import right\ndef left():\n    return 0\n",
                  "def right():\n    raise NotImplementedError()\n")
        def change(name, old, new):
            edit = dict(file=name, old=old, new=new)
            return json.dumps(dict(summary="one layer", edits=[edit])), None
        self.answers = [change("left.py", "return 0", "return right()"),
                        change("right.py", "raise NotImplementedError()", "return 1")]
        output = self.run_task("--relay", "--from", "claude", "--to", "gemini")
        self.assertIn("Expanded", output)
        self.assertEqual([h for h, _ in self.calls], ["claude", "gemini"])
        self.assertNotIn("right.py", self.calls[0][1]["sources"])
        data = self.calls[1][1]
        self.assertIn("right.py", data["sources"])
        self.assertIn("return right()", data["sources"]["left.py"])
        self.assertEqual(data["previous"]["author"], "claude")
        self.assertIn("test_left", str(data["results"]))

    def test_expand_consecutive_imports_and_match_tests(self):
        self.seed("from right import right\ndef left():\n    return right()\n")
        self.answers = [self.request("right.py"), self.request("test_right.py"),
                        "exhausted", packet("right")]
        self.run_task("--only", "claude", code=1)
        topic = self.topic()
        self.assertIn("PASS", self.run_task("--take-over", topic, "--only", "gemini"))
        self.assertEqual(set(self.calls[-1][1]["tests"]), {"test_left.py", "test_right.py"})
        self.assertEqual(len(Exchange(self.root).task_handoff(topic)["checks"]), 2)

    def test_no_model_widening_pins_and_no_path_traversal(self):
        self.seed("from right import right\ndef left():\n    return right()\n")
        for name in ("../other.py", "unrelated.py", "left_local.py", "left.py"):
            self.answers = [self.request(name)]
            self.run_task(code=1)
        self.answers = [self.request("right.py")]
        self.run_task("--file", "left.py", "--test", "test_left.py", "--test", "test_right.py", code=1)
        self.assertFalse(self.calls[-1][1]["available_dependencies"])

    def test_index_prevents_self_granted_dependency(self):
        current = {"left.py": b"import unrelated\n"}
        self.assertNotIn("unrelated.py", expansion.candidates(self.root, current))

    def test_suite_blocks_green_subset_and_survives_resume(self):
        folder = self.root / "tests"
        folder.mkdir()
        (folder / "test_more.py").write_text(
            "import unittest\nfrom right import right\nclass TestMore(unittest.TestCase):\n"
            "    def test_other(self): self.assertEqual(right(), 1)\n", encoding="utf8")
        self.seed("from right import right\ndef left():\n    return 0\n")
        self.answers = [packet("left"), "exhausted", self.request("right.py"), packet("right")]
        self.run_task("--suite", "unittest", "--only", "claude", code=1)
        topic = self.topic()
        self.assertEqual([c["exit_code"] for c in Exchange(self.root).task_handoff(topic)["checks"]], [0, 1])
        self.run_task("--take-over", topic, "--only", "gemini")
        self.assertEqual(self.calls[-1][1]["results"][-1]["test"], "full suite")

    def test_license_header_local_and_immutable(self):
        prefix = b"# Copyright Secret Labs AB\r\n# Author <author@example.org>\r\n"
        data = prefix + b"def left():\r\n    return 0\r\n"
        (self.root / "left.py").write_bytes(data)
        self.run_task()
        self.assertNotIn("Copyright", self.calls[0][1]["sources"]["left.py"])
        self.assertEqual((self.root / "left.py").read_bytes(), data.replace(b"return 0", b"return 1"))
        for body in (b"# Copyright\n# password = placeholder\nx=1", b"# Copyright\nx = 'secret'"):
            (self.root / "left.py").write_bytes(body)
            with self.assertRaises(ValueError):
                coding._snapshot(self.root, ["left.py"])

    def test_import_resolution(self):
        paths = set(expansion._python("lib/part/thing.py", "from ..one import two\nfrom . import three"))
        self.assertIn("lib/one/two.py", paths)
        self.assertIn("lib/part/three.py", paths)
        paths = set(expansion._javascript("lib/part.js", "export {a} from './one'; require('../two');"
                                          "import './three'; require('../../outside')"))
        self.assertTrue({"lib/one.js", "two/index.cjs", "lib/three.mjs"} <= paths)
        self.assertFalse(any('outside' in n for n in paths))

    def test_scope_limits(self):
        with self.assertRaises(ValueError):
            discovery.validate(["left.py"], ["test_left.py"], {"left.py": b"a" * 1048577})
        discovery.validate(["left.py"], ["test_left.py"], {"left.py": b"a" * 262144})
        with self.assertRaises(ValueError):
            discovery.validate(["test_left.py"], ["test_right.py"], {})

    @unittest.skipUnless(shutil.which("node"), "Node needed")
    def test_node_dependency_and_fallback(self):
        for name, text in {
            "entry.cjs": "const engine = require('./engine.cjs'); module.exports = () => { return 0 }",
            "engine.cjs": "module.exports = () => { return 0 }",
            "entry.test.cjs": "const test = require('node:test'); const check = require('node:assert');"
                              "test('entry', () => check.equal(require('./entry.cjs')(), 1));",
        }.items():
            (self.root / name).write_text(text, encoding="utf8")
        subprocess.run(["git", "add", "--", "entry.cjs", "engine.cjs", "entry.test.cjs"],
                       cwd=self.root, capture_output=True, check=True)
        sources, tests = discovery.select(self.root, "implement entry")
        self.assertEqual(set(sources), {"entry.cjs", "engine.cjs"})
        self.assertEqual(tests, ["entry.test.cjs"])
        self.answers = ["exhausted", (json.dumps(dict(summary="entry and engine", edits=[
            dict(file="entry.cjs", old="return 0", new="return engine()"),
            dict(file="engine.cjs", old="return 0", new="return 1")])), None)]
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(buf):
            rc = main(["--project", str(self.root), "code", "implement entry", "--yes",
                       "--from", "claude", "--fallback", "opencode"])
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertEqual([host for host, _ in self.calls], ["claude", "opencode"])


class QuotaTests(unittest.TestCase):
    def test_no_false_switch(self):
        for raw in ('{"response":"quota exhausted"}', '{"type":"error","message":"429 rate limit"}',
                    'quota exhausted', '{"type":"assistant","text":"usage limit reached"}',
                    '{"type":"assistant","error":"out of credits"}',
                    '{"is_error":false,"result":"out of credits"}'):
            quota.inspect_failure(raw)

    def test_explicit_events(self):
        for raw in ('{"type":"turn.failed","error":{"message":"You have hit your usage limit"}}',
                    '{"is_error":true,"result":"Credit balance is too low"}',
                    '{"error":{"code":"usage_limit_reached"}}'):
            with self.assertRaises(quota.Exhausted):
                quota.inspect_failure(raw)

    def test_provider_errors_survive_transport(self):
        proc = subprocess.CompletedProcess([], 1, '{"type":"error","error":{"code":"quota_exceeded"}}', "")
        with patch.object(subprocess, "run", return_value=proc):
            with self.assertRaises(quota.Exhausted):
                hosts._codex_with_usage("codex", "default", ".", "request")
            with self.assertRaises(quota.Exhausted):
                providers.invoke("opencode", "opencode", "default", ".", "request")
