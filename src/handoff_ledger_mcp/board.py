"""Local project board with an opt-in operator memory editor."""
from __future__ import annotations

import json
import secrets
import socket
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import metrics, team
from .quick import read_prompt, short, team_card


def snapshot(ex):
    rows = [team_card(ex, item["id"]) for item in team.recent(ex)[:8]]
    # Never ship handoff summaries, file contents, private notes, claims or raw turns.
    with ex.connect() as db:
        usage = metrics.snapshot(db)
        recent = db.execute(
            "SELECT task_id, revision, author FROM task_handoffs ORDER BY rowid DESC LIMIT 12"
        ).fetchall()
    for note in recent:
        key = note["task_id"]
        rows.append(dict(kind="handoff", id=key, title=short(key), author=short(note["author"]),
                         state="handoff", revision=note["revision"], prompt=read_prompt("task", key)))
    for task in ex.list_tasks(limit=12):
        key = task["id"]
        rows.append(dict(kind="task", id=key, title=short(task["title"]), state=task["state"],
                         prompt=read_prompt("task", key)))
    return dict(project=ex.project.name, rows=rows, demo=False, usage=usage)


def create_server(ex, *, memory=False):
    from . import layers
    memory = bool(memory and ex is not None)
    token = secrets.token_urlsafe(32)
    page = Path(__file__).with_name("board.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle(self):
            self.connection.settimeout(5)
            try:
                super().handle()
            except (ConnectionError, TimeoutError):
                pass

        def reply(self, data, mime, code=200):
            self.send_response(code)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            return (self.headers.get("Host") == host and self.headers.get("Origin", origin) == origin
                    and secrets.compare_digest(self.headers.get("X-Board-Key", "").encode(), token.encode()))

        def do_POST(self):
            if (not memory or self.path != "/memory" or not self.authorized()
                    or self.headers.get("Origin") != origin or self.headers.get("Transfer-Encoding")
                    or self.headers.get_content_type() != "application/json"):
                self.reply(b"", "text/plain", 403)
                # A client can send headers and body separately. Closing with
                # unread bytes can reset the connection before Windows delivers
                # the 403. Finish the response first, then discard a bounded
                # amount without decoding or processing the rejected request.
                self.close_connection = True
                self.wfile.flush()
                try:
                    self.connection.shutdown(socket.SHUT_WR)
                    self.connection.settimeout(0.1)
                    self.rfile.read1(16384)
                except OSError:
                    pass
                return
            try:
                length = int(self.headers["Content-Length"])
                if not 0 < length <= 16384:
                    raise ValueError("invalid length")
                obj = json.loads(self.rfile.read(length))
                result = (layers.configure(ex, obj) if isinstance(obj, dict) and "enabled" in obj
                          else layers.save(ex, obj))
                return self.reply(json.dumps(result).encode(), "application/json")
            except ConnectionError:
                return
            except (ValueError, OSError, KeyError, TypeError, AttributeError, sqlite3.Error):
                return self.reply(b"{}", "application/json", 409)

        def do_GET(self):
            if self.headers.get("Host") != host or self.headers.get("Origin", origin) != origin:
                return self.reply(b"", "text/plain", 403)
            if self.path == "/":
                return self.reply(page, "text/html")
            if not self.authorized():
                return self.reply(b"", "text/plain", 403)
            try:
                if memory and self.path.startswith("/memory?"):
                    query = parse_qs(urlsplit(self.path).query)
                    result = layers.view(ex, query["layer"][0], int(query.get("offset", ["0"])[0]))
                    return self.reply(json.dumps(result).encode(), "application/json")
                if self.path != "/state":
                    return self.reply(b"", "text/plain", 403)
                state = snapshot(ex) if ex is not None else {"demo": True}
                if memory:
                    state["memory"] = True
                return self.reply(json.dumps(state).encode(), "application/json")
            except ConnectionError:
                return
            except (OSError, ValueError, KeyError, sqlite3.Error):
                return self.reply(b"{}", "application/json", 503)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    host = f"127.0.0.1:{server.server_port}"
    origin = "http://" + host
    return server, origin + "/#" + token


def launch(ex, *, open_browser, memory=False):
    httpd, url = create_server(ex, memory=memory)
    with httpd:
        if open_browser:
            print("Local board · Ctrl+C to stop", flush=True)
        else:
            print("Local board (private link, Ctrl+C to stop)\n" + url, flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
