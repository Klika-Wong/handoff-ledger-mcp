"""Offline tests for the fast CLI and local-only board."""
import contextlib
import http.client
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from handoff_ledger_mcp import Exchange, team
from handoff_ledger_mcp.board import create_server, snapshot
from handoff_ledger_mcp.cli import main


class QuickStart(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve()
        self.ex = Exchange(self.path)
        self.file = self.path / "demo.txt"
        self.file.write_text("sample", encoding="utf-8")

    def cli(self, *args, code=0):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            result = main(["--project", str(self.path), *args])
        self.assertEqual(result, code, buf.getvalue())
        return buf.getvalue()

    def test_fast_commands_do_not_load_server(self):
        script = (
            "import sys; from handoff_ledger_mcp.cli import main;"
            "main(['--project',sys.argv[1],'status']);"
            "main(['--project',sys.argv[1],'go']);"
            "assert 'handoff_ledger_mcp.server' not in sys.modules"
        )
        subprocess.run([sys.executable, "-c", script, str(self.path)],
                       stdout=subprocess.DEVNULL, check=True, timeout=30)

    def test_empty_and_invalid_go_never_start_a_team(self):
        self.assertIn("hl board --demo", self.cli("go"))
        self.cli("go", "   ", code=1)
        self.cli("go", "goal", "--topic", "other", code=1)
        self.assertEqual(team.recent(self.ex), [])

    def test_one_command_opens_the_same_run(self):
        with patch("handoff_ledger_mcp.board.launch", return_value=0) as show:
            output = self.cli("go", "Review the changes", "--board")
        opened = show.call_args.args[0]
        self.assertEqual(opened.database, self.ex.database)
        row, = team.recent(opened)
        self.assertIn(row["id"], output)
        self.assertEqual(show.call_args.kwargs, {"open_browser": True})

    def test_manual_goal_and_published_turn(self):
        with patch.object(team, "run", side_effect=AssertionError("automatic run")):
            text = self.cli("go", "核对报表")
        row, = snapshot(self.ex)["rows"]
        self.assertIn(row["prompt"], text)
        self.assertIn(row["pending"][0], text)
        self.assertTrue(row["manual"])
        self.assertEqual(row["budget"]["used"], 0)
        team.submit(self.ex, row["id"], row["pending"][0], 1, dict(
            contract="combine both",
            tasks=[dict(id=k, work="make " + k, accept="has output") for k in "ab"],
            claim=["a"], request="take b"))
        new, = snapshot(self.ex)["rows"]
        self.assertEqual(new["state"], "negotiate")
        self.assertNotEqual(new["pending"], row["pending"])
        self.assertIn(new["pending"][0], self.cli("go"))
        self.assertEqual(len(team.recent(self.ex)), 1)
        self.assertNotIn("combine both", json.dumps(new))

    def test_go_checks_files_before_suggesting_work(self):
        self.ex.task_handoff("report", summary="saved", files=["demo.txt"], author="one",
                             progress={"next": "rely on these results"})
        self.assertIn("rely on these results", self.cli("go"))
        self.file.write_text("modified", encoding="utf-8")
        result = self.cli("go", "--topic", "report")
        self.assertIn("handoff_files_changed", result)
        self.assertNotIn("rely on these results", result)
        self.assertIn('task_resume(task_id="report")', result)

    def test_board_scoped_fields_and_no_action(self):
        self.ex.task_handoff("topic", summary="private details", author="worker")
        self.ex.propose_task("draft", "excluded goal", ["demo.txt"], ["excluded check"])
        before = self.ex.list_tasks()
        view = snapshot(self.ex)
        self.assertEqual([row["kind"] for row in view["rows"]], ["handoff", "task"])
        for hidden in ["private details", "excluded goal", "excluded check", str(self.path)]:
            self.assertNotIn(hidden, json.dumps(view))
        self.assertEqual(before, self.ex.list_tasks())
        self.assertEqual(before[0]["state"], "draft")

    def test_demo_does_not_open_exchange(self):
        with patch("handoff_ledger_mcp.cli.Exchange", side_effect=AssertionError), \
                patch("handoff_ledger_mcp.board.launch", return_value=0) as show:
            self.cli("board", "--demo", "--no-open")
        show.assert_called_once_with(None, open_browser=False)

    def test_only_local_key_can_read_and_no_write_endpoint(self):
        server, address = create_server(self.ex)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        url = urlsplit(address)
        self.assertEqual(url.hostname, "127.0.0.1")

        def get(path="/state", method="GET", **headers):
            with contextlib.closing(http.client.HTTPConnection(url.hostname, url.port, timeout=4)) as conn:
                conn.request(method, path, headers=headers)
                response = conn.getresponse()
                self.assertEqual(response.headers.get("Cache-Control"), "no-store")
                return response.status, response.read()

        status, html = get("/")
        self.assertEqual(status, 200)
        self.assertNotIn(url.fragment.encode(), html)
        self.assertEqual(get()[0], 403)
        key = {"X-Board-Key": url.fragment}
        self.assertEqual(get(Host="unrelated.invalid", **key)[0], 403)
        self.assertEqual(get(Origin="https://unrelated.invalid", **key)[0], 403)
        self.assertEqual(get("/state?key=" + url.fragment)[0], 403)
        self.assertEqual(json.loads(get(**key)[1])["rows"], [])
        self.cli("go", "live")
        self.assertEqual(json.loads(get(**key)[1])["rows"][0]["title"], "live")
        self.assertEqual(len(team.recent(self.ex)), 1)

