"""Offline project registration, recovery and incremental candidate imports."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from handoff_ledger_mcp import cli
from handoff_ledger_mcp.collect import Collector, sync, selections
from handoff_ledger_mcp.connect_project import TARGETS
from handoff_ledger_mcp.idle import Link
from handoff_ledger_mcp.memory_flow import MemoryFlow
from handoff_ledger_mcp.memory_import import import_selected
from handoff_ledger_mcp.runner_lock import _exclusive_runner_lock


class Projects(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "project with spaces"
        self.root.mkdir()

    def invoke(self, *args, success=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["--project", str(self.root), *args])
        self.assertEqual(code, 0 if success else 1, err.getvalue())
        return out.getvalue()

    def write(self, name, body):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(body, encoding="utf8")
        return path

    @patch("handoff_ledger_mcp.connect_project.verify")
    def test_deepseek_project_overlay_only(self, verify):
        flags = ("setup", "deepseek", "--install", "--sync-memory", ".dsh/memory")
        self.assertTrue(json.loads(self.invoke(*flags))["changed"])
        path = self.root / TARGETS["deepseek"]
        config = json.loads(path.read_bytes())[0]["insert"][0]["config"]
        self.assertEqual(config["transport"], "stdio")
        self.assertEqual(config["args"][-2:], ["--sync-memory", ".dsh/memory"])
        self.assertIn(str(self.root), config["args"])
        self.assertFalse(json.loads(self.invoke(*flags))["changed"])
        path.write_bytes(b"- insert: []")
        self.invoke(*flags, success=False)
        self.assertEqual(path.read_bytes(), b"- insert: []")

    def test_stateless_start_requires_a_matching_success_and_runs_once(self):
        link = Link(Mock(), {}, io.BytesIO())
        ready = Mock()
        link.on_ready = ready
        def reply(frame):
            link._responses(Mock(stdout=[json.dumps(dict(frame, jsonrpc="2.0")).encode() + b"\n"]))
        link.inflight.add(1)
        reply(dict(id=2, result={}))
        reply(dict(id=1, error={"code": -32601}))
        ready.assert_not_called()
        for key in ("first", 3):
            link.inflight.add(key)
            reply(dict(id=key, result={"tools": []}))
        ready.assert_called_once_with()
        self.assertTrue(link.stateless)

    def test_classic_start_accepts_pipelining_without_an_extra_frame(self):
        for pipelined in (True, False):
            link = Link(Mock(), {}, io.BytesIO())
            link.process = Mock(stdin=io.BytesIO())
            ready = Mock()
            link.on_ready = ready
            link.forward(b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n')
            def notify():
                link.forward(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            if pipelined:
                notify()
            ready.assert_not_called()
            link._responses(Mock(stdout=[b'{"jsonrpc":"2.0","id":1,"result":{}}\n']))
            if not pipelined:
                ready.assert_not_called()
                notify()
            ready.assert_called_once_with()

    def test_default_setup_is_print_only(self):
        self.assertIn("mcp_servers", self.invoke("setup", "codex"))
        self.assertEqual(list(self.root.iterdir()), [])

    @patch("handoff_ledger_mcp.connect_project.verify")
    def test_merge_preserves_other_entries_and_is_idempotent(self, verify):
        for fmt, loc in TARGETS.items():
            if fmt in ("opencode-v1", "deepseek"):
                continue
            with self.subTest(fmt=fmt):
                original = '# keep\n[ui]\ncolor="dark"\n' if fmt == "codex" else '{"ui":{"color":"dark"}}'
                file = self.write(loc, original)
                args = ("setup", fmt, "--install", "--sync-memory", "AGENTS.md")
                self.assertTrue(json.loads(self.invoke(*args))["changed"])
                installed = file.read_text(encoding="utf8")
                self.assertIn("dark", installed)
                self.assertIn("--sync-memory", installed)
                self.assertIn("-I", installed)
                self.assertFalse(json.loads(self.invoke(*args))["changed"])
                self.assertEqual(file.read_text(encoding="utf8"), installed)
                self.invoke("setup", fmt, "--install", "--agent", "other", success=False)
                self.assertEqual(file.read_text(encoding="utf8"), installed)

    @patch("handoff_ledger_mcp.connect_project.verify")
    def test_refuse_ambiguous_or_malformed_config(self, verify):
        file = self.write("opencode.jsonc", "// keep")
        self.invoke("setup", "opencode", "--install", success=False)
        self.assertFalse((self.root / "opencode.json").exists())
        self.assertEqual(file.read_bytes(), b"// keep")
        for value in ('{"mcpServers":{}, "mcpServers":{}}', '[]', '{', '{"mcpServers":2}'):
            path = self.write(".mcp.json", value)
            self.invoke("setup", "claude-code", "--install", success=False)
            self.assertEqual(path.read_bytes(), value.encode())
        verify.assert_not_called()

    def test_failed_probe_or_concurrent_edit_preserves_file(self):
        path = self.write(".mcp.json", "{}")
        with patch("handoff_ledger_mcp.connect_project.verify", side_effect=ValueError("offline")):
            self.invoke("setup", "claude-code", "--install", success=False)
        self.assertEqual(path.read_bytes(), b"{}")
        with patch("handoff_ledger_mcp.connect_project.verify",
                   side_effect=lambda *_: path.write_bytes(b'{"other":1}')):
            self.invoke("setup", "claude-code", "--install", success=False)
        self.assertEqual(path.read_bytes(), b'{"other":1}')

    def test_import_update_duplicate_and_approval_boundary(self):
        m = MemoryFlow(self.root)
        paths = [".codex/memories", ".workbuddy/memory", ".dsh/memory"]
        self.assertEqual(sync(m, paths)["scanned"], 0)
        for folder in paths:
            self.write(folder + "/a.md", "# Topic\nFirst")
        result = sync(m, paths)
        self.assertEqual((result["added"], result["duplicate"]), (1, 2))
        with patch.object(m, "_load_events", side_effect=AssertionError("no replay")):
            self.assertEqual(sync(m, paths)["unchanged"], 3)
        self.assertEqual(m.query(stage="active")["total"], 0)
        candidate = m.query(stage="candidate")["entries"][0]
        m.append_event("owner", "confirm", "fact", {}, entry_id=candidate["id"])
        self.write(paths[0] + "/a.md", "# Topic\nOther")
        result = sync(m, paths)
        self.assertEqual((result["updated"], result["review"], result["unchanged"]), (1, 1, 2))
        self.assertEqual(m.query(stage="active")["entries"][0]["id"], candidate["id"])
        self.write(paths[1] + "/more.md", "New arrival")
        self.assertEqual(sync(m, paths)["added"], 1)
        (self.root / paths[1] / "more.md").unlink()
        self.assertEqual(sync(m, paths)["changed"], 0)
        self.assertEqual(m.query(stage="candidate")["total"], 2)

    def test_never_discover_homes_or_read_unselected_files(self):
        self.write("AGENTS.md", "OK")
        self.write("CLAUDE.md", "Excluded")
        with patch("handoff_ledger_mcp.memory_import.discover", side_effect=AssertionError):
            result = json.loads(self.invoke("memory", "sync", "AGENTS.md"))
        self.assertEqual(result["scanned"], 1)
        for path in ("../AGENTS.md", "@codex/a.md", "notes.md", ".codex/memories/../test.md",
                     ".codex/memories/x.md:alt.md", "/AGENTS.md", ".codex/memories/a/b.md"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                selections([path])

    def test_failed_sources_retry_hardlink_rejected(self):
        m = MemoryFlow(self.root)
        file = self.write("AGENTS.md", "password=" + "REDACTED_EXAMPLE")
        self.assertTrue(sync(m, ["AGENTS.md"])["errors"])
        file.write_bytes(b"Safe")
        os.link(file, self.root / "CLAUDE.md")
        self.assertTrue(sync(m, ["AGENTS.md"])["errors"])
        (self.root / "CLAUDE.md").unlink()
        self.assertEqual(sync(m, ["AGENTS.md"])["added"], 1)

    def test_crash_before_receipt_does_not_duplicate(self):
        m = MemoryFlow(self.root)
        self.write("AGENTS.md", "one")
        save = m._write_json

        def crash(path, data):
            if path.name == "source-digests.json":
                raise OSError("simulated")
            return save(path, data)

        with patch.object(m, "_write_json", side_effect=crash), self.assertRaises(OSError):
            sync(m, ["AGENTS.md"])
        self.assertEqual(sync(m, ["AGENTS.md"])["duplicate"], 1)
        self.assertEqual(m.query(stage="candidate")["total"], 1)

    def test_changed_budget_drains_and_unsafe_directory_does_not_starve_files(self):
        m = MemoryFlow(self.root)
        self.write("AGENTS.md", "first")
        self.write("CLAUDE.md", "second")
        self.write(".workbuddy/memory", "not a directory")
        paths = ["AGENTS.md", "CLAUDE.md", ".workbuddy/memory"]
        with patch("handoff_ledger_mcp.collect.MAX_CHANGED_BYTES", 6):
            first = sync(m, paths)
            self.assertEqual((first["added"], len(first["errors"])), (1, 2))
            second = sync(m, paths)
            self.assertEqual((second["added"], second["unchanged"], len(second["errors"])), (1, 1, 1))
        self.assertEqual(m.query(stage="candidate")["total"], 2)

    def test_disconnect_finishes_current_entry_and_resumes_remaining_sections(self):
        from threading import Event
        stop = Event()
        self.write("AGENTS.md", "# A\nfirst\n# B\nsecond")
        m = MemoryFlow(self.root)
        append = m._append_event_line

        def close_after_first(*args, **kwargs):
            append(*args, **kwargs)
            stop.set()

        with patch.object(m, "_append_event_line", side_effect=close_after_first), self.assertRaises(InterruptedError):
            sync(m, ["AGENTS.md"], stop=stop)
        self.assertEqual(m.query(stage="candidate")["total"], 1)
        self.assertFalse((m.root / "source-digests.json").exists())
        result = sync(MemoryFlow(self.root), ["AGENTS.md"])
        self.assertEqual((result["added"], result["duplicate"]), (1, 1))
        self.assertEqual(m.query(stage="candidate")["total"], 2)

    def test_batch_preserves_durability_order_and_manual_commits(self):
        m = MemoryFlow(self.root)
        self.write("AGENTS.md", "# A\none\n# B\ntwo")
        self.write("CLAUDE.md", "third")
        with patch.object(m, "_version_control_commit") as commit, \
                patch.object(m, "_append_event_line", wraps=m._append_event_line) as write:
            self.assertEqual(sync(m, ["AGENTS.md", "CLAUDE.md"])["added"], 3)
            self.assertEqual((write.call_count, commit.call_count), (3, 1))
            self.assertEqual(sync(m, ["AGENTS.md", "CLAUDE.md"])["unchanged"], 2)
            self.assertEqual(commit.call_count, 1)
            m.append_event("owner", "propose", "fact", dict(title="Manual", body="hello"))
            self.assertEqual(commit.call_count, 2)
            self.write("CLAUDE.md", "fourth")
            self.assertEqual(sync(m, ["CLAUDE.md"])["updated"], 1)
            self.assertEqual(commit.call_count, 3)
        self.assertEqual([e["seq"] for e in MemoryFlow(self.root)._load_events()], list(range(1, 6)))

    def test_timer_rescans_then_stops(self):
        from threading import Event
        seen = Event()
        path = self.write("AGENTS.md", "first")

        def observe(memory, paths, **kwargs):
            result = sync(memory, paths, **kwargs)
            if memory.query(stage="candidate")["total"] == 1:
                path.write_bytes(b"second")
            else:
                seen.set()
            return result

        collector = Collector(self.root, None, ["AGENTS.md"], interval=.04)
        with patch("handoff_ledger_mcp.collect.sync", side_effect=observe):
            collector.thread.start()
            try:
                self.assertTrue(seen.wait(8))
            finally:
                collector.close()
        self.assertFalse(collector.thread.is_alive())
        self.assertEqual(MemoryFlow(self.root).query(stage="candidate")["total"], 2)

    @patch("handoff_ledger_mcp.connect_project.verify")
    def test_legacy_layout_and_client_version_conflict(self, verify):
        self.invoke("setup", "opencode-v1", "--install")
        path = self.root / "opencode.json"
        old = path.read_bytes()
        self.assertTrue(json.loads(old)["mcp"]["handoff-ledger"]["enabled"])
        self.invoke("setup", "opencode", "--install", success=False)
        self.assertEqual(path.read_bytes(), old)

    def test_disallow_implicit_project_or_nonstandard_agent(self):
        for flags in ([], ["--agent", "codex", "--instance", "two"],
                      ["--agent", "codex", "--profile", "full"]):
            self.invoke("serve", "--sync-memory", "AGENTS.md", *flags, success=False)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["serve", "--agent", "codex", "--sync-memory", "AGENTS.md"]), 1)

    def test_shared_import_lock(self):
        m = MemoryFlow(self.root)
        self.write("AGENTS.md", "one")
        with _exclusive_runner_lock(m.root / "import.lock"):
            with self.assertRaises(ValueError):
                sync(m, ["AGENTS.md"])
            with self.assertRaises(ValueError):
                import_selected(m, ["AGENTS.md"])
        self.assertEqual(sync(m, ["AGENTS.md"])["added"], 1)

    @patch("handoff_ledger_mcp.runtime.connect", return_value=None)
    def test_bootstrap_retry_never_replays_frames(self, _):
        link = Link(Mock(), {}, io.BytesIO())
        proc = Mock()
        proc.stdout.readline.return_value = b"LEDGER/1\n"
        with patch.object(link, "_dedicated", side_effect=[OSError(), proc]) as start, \
                patch.object(link, "_attach", side_effect=RuntimeError("handshake lost")) as attach:
            with self.assertRaisesRegex(RuntimeError, "handshake lost"):
                link.start()
            self.assertEqual(start.call_count, 2)
            attach.assert_called_once_with(proc)
        with patch.object(link, "_dedicated", side_effect=OSError()) as start:
            with self.assertRaisesRegex(RuntimeError, "failed twice"):
                link.start()
            self.assertEqual(start.call_count, 2)
