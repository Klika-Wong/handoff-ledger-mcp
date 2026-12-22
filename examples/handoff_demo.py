"""Run with Python 3.10+ in an environment containing handoff-ledger-mcp and with Git on PATH.
Starts two local MCP servers in a disposable Git repo. No AI account or API calls.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


def session(cwd, agent, calls):
    # Send a finite stdio transcript, keeping client and server processes separate.
    requests = [
        ("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "local-demo", "version": "1"}}),
        ("notifications/initialized", {}),
    ]
    requests.extend(("tools/call", {"name": name, "arguments": args}) for name, args in calls)
    lines = []
    for i, (method, params) in enumerate(requests):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if i != 1:
            msg["id"] = i + 1
        lines.append(json.dumps(msg) + "\n")
    env = dict(os.environ, PYTHONUTF8="1", HANDOFF_LEDGER_EXCHANGE_DIR=".handoff-ledger",
               HANDOFF_LEDGER_MEMORY_DIR=".handoff-ledger/memory")
    proc = subprocess.Popen([sys.executable, "-m", "handoff_ledger_mcp", "--home",
                             str(cwd.parent.parent / "home"), "serve", "--agent", agent],
                            cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            encoding="utf-8")
    timer = threading.Timer(45, proc.kill)
    timer.start()
    try:
        results = []
        for i, line in enumerate(lines):
            proc.stdin.write(line)
            proc.stdin.flush()
            if i == 1:
                continue
            while True:
                raw = proc.stdout.readline()
                if not raw:
                    raise RuntimeError("No MCP response. Check server installation and stderr.")
                response = json.loads(raw)
                if response.get("id") == i + 1:
                    break
            if "error" in response:
                raise RuntimeError(response["error"]["message"])
            if i > 1:
                result = response["result"]
                if result.get("isError"):
                    raise RuntimeError(result["content"][0]["text"])
                results.append(result.get("structuredContent") or json.loads(result["content"][0]["text"]))
        return results
    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=10)
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()


def demo():
    with tempfile.TemporaryDirectory(prefix="ledger-demo-") as tmp:
        root = Path(tmp).resolve() / "repo"
        src = root / "src"
        src.mkdir(parents=True)
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
            if os.environ.get(key):
                raise RuntimeError(f"Run outside a Git hook with {key} unset.")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        file = src / "auth.py"
        file.write_text("ttl = 60\n", encoding="utf-8")
        (src / "test_auth.py").write_text("assert True\n", encoding="utf-8")
        topic = {"task_id": "auth-fix"}
        first, sent = session(src, "demo-a", [
            ("handoff_status", {}),
            ("task_handoff", dict(topic, summary="TTL is 60. Check the tests before continuing.",
                                  progress={"next": "Recheck the TTL"},
                                  checks=[{"command": "demo-only", "exit_code": 0,
                                           "result": "Illustrative self-report"}])),
        ])
        print("A wrote revision", sent["revision"], json.dumps(sent["receipt"]))
        print("Edited src/auth.py between sessions: ttl = 60 -> ttl = 90")
        file.write_text("ttl = 90\n", encoding="utf-8")
        second, received, history = session(src, "demo-b", [
            ("handoff_status", {}), ("task_handoff", topic), ("task_handoff", dict(topic, history=True)),
        ])
        print("B read revision", received["revision"], json.dumps(received["receipt"]))
        receipt = received["receipt"]
        if not (Path(first["project"]) == Path(second["project"]) == root
                and history["revisions"][0]["revision"] == 1
                and received["check_freshness"] == "needs_recheck"
                and received["recommended_action"] == "recheck"
                and sent["revision"] == received["revision"] == 1
                and set(sent["receipt"]["unchanged"]) == {"src/auth.py", "src/test_auth.py"}
                and sent["receipt"]["verified"] and receipt["coverage"] == "complete"
                and receipt["changed"] == ["src/auth.py"]
                and receipt["unchanged"] == ["src/test_auth.py"] and not receipt["ok"]):
            raise RuntimeError("Unexpected receipt")
        print("PASS. Same handoff, different bytes. Re-read src/auth.py before continuing.")


if __name__ == "__main__":
    demo()
