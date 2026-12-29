"""Read-only client balance checks. Never send project data to a status API."""
from __future__ import annotations

import json
import queue
import subprocess
import tempfile
import threading
import time

from . import hosts, instant


def _codex(path, directory):
    # Keep stdin open until the asynchronous response arrives. No thread/new or model calls.
    proc = subprocess.Popen([path, "app-server", "--listen", "stdio://"],
                            cwd=directory, env=hosts._env(), creationflags=hosts._FLAGS,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf8", errors="replace")
    inbox = queue.Queue()

    def read():
        try:
            for line in proc.stdout:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("id") in (1, 2):
                    inbox.put(obj)
        finally:
            inbox.put(None)

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20

    def send(method, params, ident=None):
        obj = dict(method=method, params=params)
        if ident:
            obj["id"] = ident
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()
        if ident:
            event = inbox.get(timeout=max(0, deadline - time.monotonic()))
            if not event or event.get("id") != ident or "error" in event:
                raise ValueError("no usage reply")
            return event["result"]

    try:
        send("initialize", dict(clientInfo=dict(name="handoff_ledger", version="1")), 1)
        send("initialized", {})
        return send("account/rateLimits/read", {}, 2)["rateLimits"]
    finally:
        try:
            proc.stdin.close()
        finally:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            thread.join(timeout=1)
            proc.stdout.close()


def _codex_available(data):
    if not isinstance(data, dict):
        return None
    if data.get("rateLimitReachedType"):
        return False
    windows = [data[k] for k in ("primary", "secondary") if data.get(k) is not None]
    values = [item.get("usedPercent") for item in windows if isinstance(item, dict)]
    if not values or len(values) != len(windows) or any(type(v) not in (float, int)
                                                     or not 0 <= v <= 100 for v in values):
        return None
    return max(values) < 100


def _agy_available(groups, model):
    if model.startswith(("claude-", "gpt-")):
        name = "Claude and GPT models"
    elif model.startswith("gemini-"):
        name = "Gemini Models"
    else:
        return None
    if not isinstance(groups, list):
        return None
    values = []
    for group in groups:
        if not isinstance(group, dict) or group.get("name") != name:
            continue
        if not isinstance(group.get("buckets"), list):
            return None
        for bucket in group["buckets"]:
            if not isinstance(bucket, dict):
                return None
            if bucket.get("disabled") is True:
                continue
            value = bucket.get("remaining_fraction")
            if type(value) not in (float, int) or not 0 <= value <= 1:
                return None
            values.append(value)
    return min(values) > 0 if values else None


def _read(project, host):
    path = hosts.executable(host, project)
    if not path:
        return None
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        if host == "codex":
            return _codex(path, directory)
        result = subprocess.run([path, "usage", "--json"], cwd=directory, env=hosts._env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                encoding="utf8", timeout=20, creationflags=hosts._FLAGS, check=True)
        return json.loads(result.stdout)["command"]["data"]["groups"]


def ready(project, specs, retry_unknown):
    """Read each provider once per pass. Only explicit quota failures enter this list."""
    snapshots = {}
    for spec in specs:
        host, model = instant._choice(spec)
        if host not in ("antigravity", "codex"):
            if retry_unknown and hosts.executable(host, project):
                yield spec
            continue
        if host not in snapshots:
            try:
                snapshots[host] = _read(project, host)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, queue.Empty):
                snapshots[host] = None
        data = snapshots[host]
        ok = _agy_available(data, model) if host == "antigravity" else _codex_available(data)
        if ok:
            yield spec

