"""Two temporary replicas; operator CLI only, trusted in-memory offline transfer."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
from uuid import uuid4

from handoff_ledger_mcp.cli import main


def demo():
    with tempfile.TemporaryDirectory(prefix="offline-demo-") as tmp, ExitStack() as guard:
        # Fail rather than silently contacting a service or launching a model.
        for target in ("subprocess.Popen", "socket.socket.connect", "socket.socket.bind",
                       "handoff_ledger_mcp.hosts.responder",
                       "handoff_ledger_mcp.hosts.team_responder"):
            guard.enter_context(patch(target, side_effect=AssertionError("offline demo boundary")))
        root = Path(tmp).resolve()
        a, b = root / "replica-a", root / "replica-b"
        for path in (a, b):
            path.mkdir()
            (path / "sample.py").write_text("value = 1\n", encoding="utf-8")

        def operator(path, *args, data=None, expected=0):
            out, err = io.StringIO(), io.StringIO()
            raw = json.dumps(data) if data is not None else ""
            with patch("sys.stdin", io.StringIO(raw)), redirect_stdout(out), redirect_stderr(err):
                code = main(["--project", str(path), *args])
            assert code == expected, err.getvalue()
            return json.loads(out.getvalue()) if out.getvalue() else None

        ia = operator(a, "offline", "init")
        ib = operator(b, "offline", "init", "--project-id", ia["project_id"])
        epoch = str(uuid4())
        operator(a, "offline", "pair", "--peer", ib["device_id"], "--epoch", epoch)
        operator(b, "offline", "pair", "--peer", ia["device_id"], "--epoch", epoch)

        for path in (a, b):
            operator(path, "checkpoint", "work",
                     data=dict(summary="Initial implementation", files=["sample.py"]))
        first = operator(a, "offline", "export", "--peer", ib["device_id"],
                         "--topic", "work", "--revision", "1")
        assert operator(b, "offline", "import", data=first)["inbox"]["comparison"] == "matches_local"

        # Independent local edits while disconnected.
        for path, value, summary in ((a, 2, "Replica A changed behavior"),
                                     (b, 3, "Replica B added a different change")):
            (path / "sample.py").write_text(f"value = {value}\n", encoding="utf-8")
            operator(path, "checkpoint", "work", "--revision", "1", data=dict(
                summary=summary, files=["sample.py"], progress={"next": "independent review"}))
        operator(a, "offline", "preview", "--topic", "work", "--revision", "2")
        ab = operator(a, "offline", "export", "--peer", ib["device_id"],
                      "--topic", "work", "--revision", "2")
        ba = operator(b, "offline", "export", "--peer", ia["device_id"],
                      "--topic", "work", "--revision", "2")
        for path, bundle in ((a, ba), (b, ab)):
            report = operator(path, "offline", "import", data=bundle)
            assert report["inbox"]["comparison"] == "conflict"
            assert report["inbox"]["locally_verified"] is False
            assert report["inbox"]["current_local"]["revision"] == 2
            assert operator(path, "offline", "import", data=bundle)["imported"] == 0
        assert operator(b, "resume", "work")["summary"] == "Replica B added a different change"

        withdrawn = operator(a, "offline", "withdraw", "--peer", ib["device_id"], "--topic", "work")
        assert operator(b, "offline", "import", data=withdrawn)["inbox"]["comparison"] == "withdrawn"
        assert operator(b, "offline", "import", data=first)["inbox"]["comparison"] == "withdrawn"
        operator(b, "offline", "revoke", "--peer", ia["device_id"])
        operator(b, "offline", "import", data=ab, expected=1)
        operator(a, "offline", "revoke", "--peer", ib["device_id"])
        fresh = str(uuid4())
        operator(a, "offline", "pair", "--peer", ib["device_id"], "--epoch", fresh)
        operator(b, "offline", "pair", "--peer", ia["device_id"], "--epoch", fresh)
        operator(b, "offline", "import", data=ab, expected=1)
        new = operator(a, "offline", "export", "--peer", ib["device_id"],
                       "--topic", "work", "--revision", "2")
        assert operator(b, "offline", "import", data=new)["imported"] == 1
        print("PASS. Two independent replicas; conflicts reported; duplicate imports are no-ops.")
        print("Withdrawal survives old replay; revocation/re-pair fences old epochs.")
        print("Local notes preserved. Network calls: 0. Model calls: 0.")


if __name__ == "__main__":
    demo()
