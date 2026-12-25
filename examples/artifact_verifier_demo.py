"""Deterministic operator CLI + two-peer API fixture. No models or user project data."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from handoff_ledger_mcp import Exchange, team
from handoff_ledger_mcp.team_protocol import other


def demo():
    with tempfile.TemporaryDirectory(prefix="artifact-verifier-demo-") as tmp:
        root = Path(tmp).resolve()
        commands = 0

        def operator(*args, code=0):
            nonlocal commands
            commands += 1
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "handoff_ledger_mcp",
                 "--project", str(root), *args], capture_output=True, encoding="utf-8", timeout=15)
            assert result.returncode == code, result.stderr
            return json.loads(result.stdout)

        run = operator("team", "--manual", "--goal", "Produce two JSON objects", "--calls", "20")["run"]
        ex = Exchange(root)

        def board():
            return team.read(ex, run)["board"]

        def submit(actor, answer):
            return team.submit(ex, run, actor, board()["revision"], answer)

        def approve(task):
            item = board()["work"][task]
            return operator("team-verifier", "authorize", "--run", run, "--task", task,
                            "--verifier", "json-object", "--version", str(item["version"]),
                            "--digest", item["digest"])["id"]

        def review(challenge=False):
            current = board()
            for actor, required in current["required"].items():
                submit(actor, dict(reviews=[
                    dict(id=key, quote=current["work"][key]["artifact"],
                         decision="challenge" if challenge and key == "a" else "accept",
                         reason="Synthetic peer judgment; not execution evidence") for key in required]))

        first = board()["proposer"]
        submit(first, dict(contract="two JSON objects",
                           tasks=[dict(id=k, work="produce " + k, accept="JSON object") for k in "ab"],
                           claim=["a"], request="please produce b"))
        submit(other(first), dict(claim=["b"], request="please produce a", alternative=""))
        for actor, required in board()["required"].items():
            submit(actor, dict(items=[
                dict(id=k, artifact='{"value":1}' if k == "a" else "invalid JSON",
                     evidence="Synthetic fixture") for k in required]))
        assert all(item["status"] == "not_run"
                   for item in team.read(ex, run)["independent_verification"].values())
        original = approve("a")
        passed = operator("team-verifier", "run", "--receipt", original)
        failed = operator("team-verifier", "run", "--receipt", approve("b"), code=3)
        assert passed["status"] == "verified" and failed["status"] == "failed"
        review(challenge=True)
        submit(board()["ownership"]["a"],
               dict(items=[dict(id="a", artifact='{"value":2}', evidence="Replacement fixture")]))
        stale = operator("team-verifier", "receipt", "--receipt", original)
        assert stale["stale"] and stale["outcome"] == "verified" and stale["status"] == "not_run"
        replacement = approve("a")
        assert operator("team-verifier", "run", "--receipt", replacement)["status"] == "verified"
        review()
        assert operator("team-verifier", "revoke", "--receipt", replacement)["status"] == "not_run"
        final = operator("team-status", "--run", run)
        history = operator("team-verifier", "history", "--run", run)
        assert final["board"]["phase"] == "peer_reviewed"
        assert final["independent_verification"]["b"]["status"] == "failed"
        assert len(history) == 3
        assert all(item["operator_acceptance"] == "not_granted" for item in history)
        print(f"PASS. {commands} operator CLI calls, 3 trusted worker processes, 0 provider calls.")
        print("Verified / failed / stale / revoked receipts; peer_reviewed stays separate from acceptance.")


if __name__ == "__main__":
    demo()
