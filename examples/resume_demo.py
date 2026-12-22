"""Exercise all three new MCP tools with two identities and disposable data."""

import subprocess
import tempfile
from pathlib import Path

from handoff_demo import session

from handoff_ledger_mcp import Exchange


def demo():
    with tempfile.TemporaryDirectory(prefix="ledger-resume-") as tmp:
        root = Path(tmp).resolve() / "repo"
        src = root / "src"
        src.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        (src / "sample.py").write_text("ttl = 60\n", encoding="utf-8")
        (root / "PROJECT_CONTEXT.md").write_text(
            "# Demo\n### match: login\n- policy.md\n", encoding="utf-8"
        )
        source = root / "policy.md"
        source.write_text("Intro\nLogin expires after 60 seconds.\n", encoding="utf-8")
        ledger = Exchange(root)
        task = ledger.enqueue("Login", "Check login", ["src/sample.py"], ["Check TTL"])
        topic = {"task_id": task["id"]}
        (plan,) = session(src, "writer", [("context_plan", topic)])
        args = dict(
            topic,
            source="policy.md",
            brief_sha256=plan["brief_sha256"],
            source_sha256=plan["sources"][0]["sha256"],
            query="expires",
            size=17,
        )
        (passage,) = session(src, "writer", [("context_window", args)])
        assert passage["line"] == 2 and "expires" in passage["text"]
        note = dict(topic, read_id=passage["read_id"], finding="TTL is 60s")
        shared, _ = session(
            src,
            "writer",
            [
                ("context_share", note),
                ("task_handoff", dict(topic, summary="Recheck TTL.", files=["src/sample.py"])),
            ],
        )
        assert shared["shared"]
        brief, progress = session(
            src,
            "reader",
            [
                ("project_brief", {"question": "TTL?", "remaining_chars": 400}),
                ("task_resume", topic),
            ],
        )
        assert brief["memory_body_budget"] == 100
        assert progress["state"] == "queued" and progress["receipt"]["verified"]
        assert progress["evidence"][0]["finding"] == "TTL is 60s"
        assert progress["evidence"][0]["author"] == "writer"
        source.write_text("Login expires after 90 seconds.\n", encoding="utf-8")
        (changed,) = session(src, "reader", [("task_resume", topic)])
        assert changed["evidence"] == [] and changed["receipt"]["verified"]
        print(
            "PASS. The source changed: the peer finding expired, the separate file receipt stayed valid."
        )


if __name__ == "__main__":
    demo()
