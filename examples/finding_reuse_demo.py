"""Offline example: reuse two shared findings and re-read only what changed.

Run from the repository root:
    python -X utf8 examples/finding_reuse_demo.py

Two Exchange objects on one disposable ledger stand in for two agents. This is a
local API fixture, not two live agent sessions and not a token benchmark.
"""
from pathlib import Path
import tempfile

from handoff_ledger_mcp import Exchange
from handoff_ledger_mcp.resume import resume

# source: (sentence in the source, finding shared by the first agent)
SOURCES = {
    "docs/expiry.md": ("Login expires after 60 seconds", "Expiry is 60s"),
    "docs/retry.md": ("Retry a failed login twice", "Two retries"),
}


def write(root, source, sentence):
    (root / source).write_text(f"# Policy\n{sentence}.\n", encoding="utf-8")


def read(ledger, task_id, plan, source, reader, query="", size=600):
    digest = {s["path"]: s["sha256"] for s in plan["sources"]}[source]
    return ledger.context_read(task_id, source, digest, plan["brief_sha256"],
                               window_options=dict(query=query, size=size), reader=reader)


def inspect(ledger, task_id, reader):
    """Show live findings, then read only the planned sources without one."""
    findings = resume(ledger, task_id)["evidence"]
    for f in sorted(findings, key=lambda f: f["source"]):
        print(f"  claim by {f['author']}: {f['finding']!r} from {f['source']}:{f['line']} "
              f"@ {f['sha256'][:12]} (source unchanged, claim not verified)")
    plan = ledger.context_plan(task_id)
    covered = {f["source"] for f in findings}
    todo = [s["path"] for s in plan["sources"] if s["path"] not in covered]
    for source in todo:
        print(f"  read: {source}")
        read(ledger, task_id, plan, source, reader)
    return todo


def demo():
    with tempfile.TemporaryDirectory(prefix="ledger-findings-") as tmp:
        root = Path(tmp).resolve() / "repo"
        (root / "docs").mkdir(parents=True)
        (root / "login.py").write_text("ttl = 60\n", encoding="utf-8")
        for source, (sentence, _) in SOURCES.items():
            write(root, source, sentence)
        (root / "PROJECT_CONTEXT.md").write_text(
            "# Demo\n### match: login\n" + "".join(f"- {s}\n" for s in SOURCES), encoding="utf-8")
        writer, reader = Exchange(root), Exchange(root)
        task = writer.enqueue("Login", "Check login policy", ["login.py"], ["Policy confirmed"])
        task_id = task["id"]

        print("No findings shared yet:")
        without = inspect(reader, task_id, "agent-b")

        plan = writer.context_plan(task_id)
        for source, (sentence, finding) in SOURCES.items():
            passage = read(writer, task_id, plan, source, "agent-a", sentence, len(sentence))
            writer.context_share(task_id, passage["read_id"], finding, reader="agent-a")
        print("Agent A shared two findings:")
        unchanged = inspect(reader, task_id, "agent-b")

        write(root, "docs/expiry.md", "Login expires after 90 seconds")
        print("docs/expiry.md changed:")
        after_change = inspect(reader, task_id, "agent-b")

        assert sorted(without) == sorted(SOURCES)
        assert unchanged == []
        assert after_change == ["docs/expiry.md"]
        # Reuse leaves the task, its approved scope and its review untouched.
        assert reader.get(task_id) == task
        print(f"PASS. Excerpts agent B read after the change: {len(after_change)} with the shared "
              f"findings, {len(without)} without. The task is still {task['state']}.")


if __name__ == "__main__":
    demo()
