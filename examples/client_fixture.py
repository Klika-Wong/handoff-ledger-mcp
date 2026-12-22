"""Create a disposable project for a manual two-client test. No account needed to set up."""

from pathlib import Path
import subprocess
import tempfile

from handoff_ledger_mcp import Exchange


def create():
    root = Path(tempfile.mkdtemp(prefix="ledger-client-")).resolve()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "sample.py").write_text("ttl = 60\n", encoding="utf-8")
    (root / "policy.md").write_text("Login policy: TTL is 60 seconds.\n", encoding="utf-8")
    (root / "PROJECT_CONTEXT.md").write_text(
        "# Demo\n### match: login\n- policy.md\n", encoding="utf-8"
    )
    task = Exchange(root).enqueue("Login", "Check login", ["sample.py"], ["Verify TTL"])
    print("Open this temporary project in both clients:", root)
    print("Use the same task_id in both clients:", task["id"])
    print("Close both clients and remove the temporary project when finished.")


if __name__ == "__main__":
    create()
