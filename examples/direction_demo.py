"""Local stdio and operator CLI demonstration. No external agent or account."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from handoff_demo import session


def demo():
    with tempfile.TemporaryDirectory(prefix="direction-demo-") as tmp:
        root = Path(tmp).resolve() / "repo"
        root.mkdir()
        (root / "ttl.py").write_text("ttl = 60\n", encoding="utf-8")

        def operator(*args):
            proc = subprocess.run([sys.executable, "-X", "utf8", "-m", "handoff_ledger_mcp",
                                   "--project", str(root), *args], cwd=root,
                                  capture_output=True, encoding="utf-8", check=True)
            return json.loads(proc.stdout)

        operator("direct", "ttl", "--goal", "Set TTL to 90", "--file", "ttl.py",
                 "--accept", "Keep public API")
        topic = dict(task_id="ttl")
        read, sent, retry, waiting = session(root, "worker-a", [
            ("task_handoff", dict(topic, planned_files=["ttl.py", "test.py"])),
            ("task_handoff", dict(topic, summary="Need additional coverage", files=["ttl.py"],
                                  direction_revision=1, proposal=dict(
                                      field="files", proposed=["ttl.py", "test.py"],
                                      reason="Missing regression case", risk="Adds one file"))),
            ("task_handoff", dict(topic, summary="Continued local checks", revision=1,
                                  direction_revision=2, files=["ttl.py"])),
            ("task_resume", dict(topic, remaining_chars=0)),
        ])
        assert read["plan"]["outside"] == ["test.py"]
        assert sent["direction"]["pending"] == retry["direction"]["pending"]
        assert retry["recommended_action"] == "continue"
        assert waiting["direction"] == retry["direction"]
        assert waiting["recommended_action"] == "continue"
        assert waiting["memory_body_budget"] == 0
        pending = operator("direction", "ttl")
        assert pending["pending"]["proposed"] == ["test.py", "ttl.py"]
        operator("decide", "ttl", "accepted", "--revision", str(pending["revision"]),
                 "--reason", "Allow regression test")
        resumed, got, saved = session(root, "worker-b", [
            ("task_resume", topic),
            ("task_handoff", dict(topic, planned_files=["test.py"])),
            ("task_handoff", dict(topic, summary="Checked scope", revision=2,
                                  direction_revision=3, files=["ttl.py"])),
        ])
        assert got["plan"]["outside"] == [] and got["recommended_action"] == "recheck"
        assert got["direction"]["reason"] == "Allow regression test"
        assert resumed["direction"] == got["direction"]
        assert resumed["recommended_action"] == "recheck"
        assert "direction_changed" in resumed["recheck_reasons"]
        assert saved["recommended_action"] == "continue"
        print("PASS. Two MCP workers, three checkpoints, one scoped decision, no repeated approval.")


if __name__ == "__main__":
    demo()
