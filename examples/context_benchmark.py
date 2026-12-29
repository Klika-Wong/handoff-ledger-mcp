"""Measure matched MCP replies using disposable copies of this repository's files.

Run from a checkout. --tokens uses the optional tiktoken package and its public
o200k_base vocabulary. Only the vocabulary may be downloaded. Inputs stay local.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from handoff_demo import session
from handoff_ledger_mcp import Exchange

# The answer string is checked separately from the search term. This measures
# targeted lookups, not a model's ability to select a search term or reason.
CASES = [
    ("README.zh-CN.md", "remaining_chars", "四分之一"),
    ("docs/guide.en.md", "remaining_chars", "quarter"),
    ("CONTRIBUTING.md", "receipt diagnostics", "incomplete coverage"),
    ("src/handoff_ledger_mcp/task_evidence.py", "MAX_WINDOW", "1200"),
    ("src/handoff_ledger_mcp/context_routes.py", "MAX_SOURCE_BYTES =", "32768"),
    ("src/handoff_ledger_mcp/ledger_context_v1.py", "length > 4000", "budget = 240"),
]


def measure(encoding=None):
    repo = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="ledger-bench-") as directory:
        root = Path(directory).resolve() / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        for path, _, _ in CASES:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / path, root / path)
        (root / "PROJECT_CONTEXT.md").write_text(
            "# Ledger\n### match: handoff\n" + "".join(f"- {path}\n" for path, _, _ in CASES),
            encoding="utf-8",
        )
        ex = Exchange(root)
        task = ex.enqueue("handoff", "Check documented limits", ["CONTRIBUTING.md"], ["Verify limits"])
        topic = dict(task_id=task["id"])
        plan = ex.context_plan(task["id"])
        sources = {item["path"]: item["sha256"] for item in plan["sources"]}
        calls = []
        for path, query, _ in CASES:
            args = dict(topic, source=path, source_sha256=sources[path], brief_sha256=plan["brief_sha256"])
            calls.extend([("context_read", args), ("context_window", dict(args, query=query, size=600))])
        replies = session(root, "benchmark", calls)
        rows = []
        for index, (path, query, answer) in enumerate(CASES):
            full, part = replies[2 * index:2 * index + 2]
            if (not part["found"] or answer not in part["text"] or query not in part["text"]
                    or answer not in full["text"] or part["sha256"] != full["sha256"]):
                raise RuntimeError(f"Lookup failed for {path}")
            stats = {"file": path}
            for label, reply in (("full", full), ("window", part)):
                # Keep the wire-shaped metadata, fixing just the random identifiers.
                data = dict(reply, task_id="a" * 32, read_id="b" * 32)
                raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                stats[label + "_chars"] = len(raw)
                if encoding:
                    stats[label + "_tokens"] = len(encoding.encode_ordinary(raw))
            rows.append(stats)
        totals = {key: sum(row[key] for row in rows) for key in rows[0] if key != "file"}
        return dict(encoding=encoding.name if encoding else None, cases=rows, totals=totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tokens", action="store_true")
    args = parser.parse_args()
    encoding = None
    if args.tokens:
        import tiktoken
        encoding = tiktoken.get_encoding("o200k_base")
    print(json.dumps(measure(encoding), indent=2))
