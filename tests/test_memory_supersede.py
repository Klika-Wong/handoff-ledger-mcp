from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import MemoryFlow, MemoryFlowError
from handoff_ledger_mcp.cli import main
from handoff_ledger_mcp.recall import recall


class SupersedeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        git = patch.object(MemoryFlow, "_run_git", side_effect=MemoryFlowError("offline"))
        git.start()
        self.addCleanup(git.stop)
        self.now = datetime.now(timezone.utc)
        self.m = MemoryFlow(self.root, clock=lambda: self.now)

    def add(self, body, title="Build target", kind="fact", scope="project", **kwargs):
        event = self.m.append_event("peer", "propose", kind, dict(title=title, body=body, scope=scope), **kwargs)
        eid = event["entry_id"]
        grant = self.m.issue_grant("confirm:" + eid)["token"] if kind in ("decision", "agreement") else None
        self.m.append_event("owner", "confirm", kind, {}, entry_id=eid, grant_token=grant)
        return self.m.get_entry(eid)

    def replace(self, old, new, **extra):
        data = dict(superseded_by=new["entry_id"], old_seq=old["seq"], new_seq=new["seq"])
        data.update(extra)
        return self.m.append_event("owner", "supersede", "fact", data, entry_id=old["entry_id"])

    def test_cli_history_and_no_revival(self):
        old = self.add("old", kind="decision")
        eid = old["entry_id"]
        self.m.append_event("owner", "pin", "decision", {}, entry_id=eid)
        old = self.m.get_entry(eid)
        new = self.add("new", title="  BUILD   target ", kind="decision")
        with self.assertRaisesRegex(MemoryFlowError, "grant"):
            self.replace(old, new)  # caller claimed it was an unprotected fact
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--project", str(self.root), "memory", "supersede", eid, new["entry_id"],
                                   "--old-seq", str(old["seq"]), "--new-seq", str(new["seq"])]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["superseded_by"], new["entry_id"])
        self.assertNotIn("_grant", result)
        for operation in ("pin", "restore", "confirm", "propose", "discard", "source"):
            with self.subTest(operation=operation), self.assertRaises(MemoryFlowError):
                self.m.append_event("peer", operation, "fact", {"body": "altered"}, entry_id=eid)
        self.m.append_event("importer", "source", "fact", {"agent_sources": []}, entry_id=eid)
        self.m.rebuild_index()
        saved = self.m.query(stage="superseded")["entries"][0]
        self.assertEqual((saved["id"], saved["body"], saved["superseded_by"], saved["pinned"]),
                         (eid, "old", new["entry_id"], False))
        self.assertEqual([d["id"] for d in recall(self.m, 500)["decisions"]], [new["entry_id"]])
        late = dict(self.m._load_events()[-1], type="restore", payload={"body": "late"})
        self.assertEqual(self.m._project_events(self.m._load_events() + [late])[eid]["stage"], "superseded")

    def test_scope_topic_sequence_and_payload(self):
        old = self.add("old", scope="task:one")
        new = self.add("new", scope="task:one")
        for wrong in [old, self.add("new"), self.add("new", scope="task:two"),
                      self.add("new", scope="task:one", kind="risk"),
                      self.add("new", scope="task:one", title="Other"),
                      self.add("old", scope="task:one")]:
            with self.assertRaises(MemoryFlowError):
                self.replace(old, wrong)
        for bad in (dict(old_seq=old["seq"]+1), dict(new_seq=False), dict(scope="project"),
                    dict(body="edited"), dict(superseded_by="unknown"), dict(_grant={})):
            with self.assertRaises(MemoryFlowError):
                self.replace(old, new, **bad)
        self.m.append_event("other", "pin", "fact", {}, entry_id=new["entry_id"])
        with self.assertRaisesRegex(MemoryFlowError, "version changed"):
            self.replace(old, new)
        event = self.replace(old, self.m.get_entry(new["entry_id"]))
        self.assertEqual(event["scope"], "task:one")
        self.assertEqual(self.m.events_after("task:one", event["seq"]-1)[0]["kind"], "supersede")

    def test_cli_stale_review_leaves_no_unused_grant(self):
        old = self.add("old", kind="agreement")
        new = self.add("new", kind="agreement")
        self.m.append_event("other", "pin", "agreement", {}, entry_id=old["entry_id"])
        before = len(self.m._load_grants())
        error = io.StringIO()
        with redirect_stderr(error):
            self.assertEqual(main(["--project", str(self.root), "memory", "supersede",
                                   old["entry_id"], new["entry_id"],
                                   "--old-seq", str(old["seq"]), "--new-seq", str(new["seq"])]), 1)
        self.assertIn("version changed", error.getvalue())
        self.assertEqual(len(self.m._load_grants()), before)
        self.assertEqual(self.m.query(stage="active")["total"], 2)

    def test_unconfirmed_stale_and_expired(self):
        old = self.add("old")
        pending = self.m.append_event("peer", "propose", "fact", dict(title="Build target", body="new"))
        with self.assertRaises(MemoryFlowError):
            self.replace(old, self.m.get_entry(pending["entry_id"]))
        path = self.root / "build.txt"
        path.write_bytes(b"one")
        new = self.add("new", evidence={"files": [{"path": path.name, "sha256": hashlib.sha256(b"one").hexdigest()}]})
        path.write_bytes(b"two")
        with self.assertRaisesRegex(MemoryFlowError, "current evidence"):
            self.replace(old, new)
        path.write_bytes(b"one")
        self.now += timedelta(days=31)
        with self.assertRaisesRegex(MemoryFlowError, "active"):
            self.replace(old, self.add("later"))

    def test_only_one_concurrent_winner(self):
        old = self.add("old")
        def apply(new):
            try:
                self.replace(old, new)
                return True
            except MemoryFlowError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(apply, [self.add("new"), self.add("another")])), 1)
        self.assertEqual(sum(e["type"] == "supersede" for e in self.m._load_events()), 1)
