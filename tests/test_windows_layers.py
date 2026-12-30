"""On-demand source windows and local operator memory. No remote clients."""
from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
import http.client
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from handoff_ledger_mcp import Exchange, board, coding, layers, windows, hosts
from handoff_ledger_mcp.cli import main


class Project(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.ex = Exchange(self.root)
        (self.root / "src").mkdir()
        self.ex.task_handoff("code-demo", "Continue tests", author="operator")

    def note(self, layer, target, **extra):
        return dict(layer=layer, target=target, title="Parser policy", body="Keep public options",
                    share=True, **extra)

    def test_layers_local_only_and_settings(self):
        self.assertEqual(layers.context(self.ex, "code-demo", "Parser", []), [])
        for kind, target in (("long", ""), ("short", "code-demo"), ("folder", "src")):
            layers.save(self.ex, self.note(kind, target))
        def recall(topic, names):
            return {r["layer"] for r in layers.context(self.ex, topic, "parser", names)}
        self.assertEqual(recall("code-demo", ["src/child/parser.py"]), set(layers.LAYERS))
        self.assertEqual(recall("other", ["src2/parser.py"]), {"long"})
        self.assertEqual(layers.context(self.ex, "other", "orthogonal", []), [])
        layers.configure(self.ex, dict(layer="folder", enabled=False))
        self.assertEqual(recall("code-demo", ["src/parser.py"]), {"short", "long"})
        self.assertEqual(layers.context(self.ex, "code-demo", "parser", [], True), [])
        self.assertEqual(layers.view(self.ex, "short")["tasks"][0]["progress"], "Continue tests")

    def test_revisions_and_invalid_scopes(self):
        note = self.note("long", "")
        first = layers.save(self.ex, note)
        layers.save(self.ex, dict(note, **first, body="Revised", share=False))
        with self.assertRaises(ValueError):
            layers.save(self.ex, dict(note, **first))
        self.assertEqual(layers.context(self.ex, "code-demo", "parser", []), [])
        self.assertEqual(layers.view(self.ex, "long")["rows"][0]["body"], "Revised")
        for folder in ("../outside", ".git", "", "missing", "/absolute"):
            with self.assertRaises(ValueError):
                layers.save(self.ex, self.note("folder", folder))
        with self.assertRaises(ValueError):
            layers.save(self.ex, self.note("short", "absent"))

    def test_loopback_editor_requires_explicit_launch_key_and_origin(self):
        for enabled in (False, True):
            server, address = board.create_server(self.ex, memory=enabled)
            url = urlsplit(address)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def send(key, origin):
                    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=20)
                    try:
                        conn.request("POST", "/memory", body=json.dumps(self.note("long", "")),
                                     headers={"Origin": origin, "X-Board-Key": key,
                                              "Content-Type": "application/json"})
                        response = conn.getresponse()
                        response.read()
                        return response.status
                    finally:
                        conn.close()
                origin = "http://" + url.netloc
                self.assertEqual(send("", origin), 403)
                self.assertEqual(send(url.fragment, "https://unrelated.invalid"), 403)
                self.assertEqual(send(url.fragment, origin), 200 if enabled else 403)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_rejected_post_replies_before_waiting_for_the_body(self):
        server, address = board.create_server(self.ex, memory=True)
        url = urlsplit(address)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
        try:
            # Send only the headers. The server must finish the rejection
            # without waiting for a delayed upload or invoking the editor.
            with patch.object(layers, "save") as save:
                conn.putrequest("POST", "/memory")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", "128")
                conn.endheaders()
                response = conn.getresponse()
                self.assertEqual(response.status, 403)
                self.assertEqual(response.read(), b"")
                save.assert_not_called()
        finally:
            conn.close()
            server.shutdown()
            thread.join()
            server.server_close()

    def test_large_scope_hashes_only_and_window_budget(self):
        files = [f"unit_{i:03d}.py" for i in range(64)]
        for name in files:
            (self.root / name).write_bytes(b"pass\n" * 30000)
        refs = windows.snapshot(self.root, files)
        self.assertGreater(sum(map(len, refs.values())), 9000000)
        self.assertTrue(all(isinstance(v, windows.File) for v in refs.values()))
        pages = windows.select(refs, files[:-1], files[-1:], "parser", {files[22]: 27000}, 16)
        self.assertLessEqual(len(pages), 8)
        self.assertLessEqual(sum(len(p.raw) for p in pages.values()), 16384)
        self.assertLessEqual(pages[files[22]].line, 27000)
        self.assertNotIn(files[17], pages)
        with self.assertRaises(ValueError):
            windows.request([{"file": "../bad.py", "line": 1}], refs)

    def test_page_change_only_and_preserve_bom(self):
        path = self.root / "large.py"
        before = b"\xef\xbb\xbf" + b"# other\r\n" * 20000
        path.write_bytes(before + b"answer = 0\r\n")
        test = self.root / "test_large.py"
        test.write_text("import unittest\nfrom large import answer\nclass Test(unittest.TestCase):\n"
                        "    def test_value(self): self.assertEqual(answer, 1)\n", encoding="utf8")
        replies = []
        def respond(path, host, model, prompt, **kwargs):
            data = json.loads(prompt.split("\nData:\n", 1)[1])
            replies.append(data)
            if len(replies) == 1:
                return json.dumps(dict(summary="read tail", edits=[],
                                       read=[dict(file="large.py", line=20001)])), None
            return json.dumps(dict(summary="fix value", edits=[
                dict(file="large.py", old="answer = 0", new="answer = 1")])), None
        with patch.object(hosts, "executable", return_value="/client"), \
             patch.object(hosts, "_invoke", side_effect=respond), \
             redirect_stdout(io.StringIO()) as out, redirect_stderr(out):
            rc = main(["--project", str(self.root), "code", "finish", "--only", "gemini",
                       "--file", path.name, "--test", test.name, "--yes", "--window-kib", "8"])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertNotIn("answer", replies[0]["sources"]["large.py"])
        self.assertIn("answer", replies[1]["sources"]["large.py"])
        self.assertEqual(path.read_bytes(), before + b"answer = 1\r\n")
