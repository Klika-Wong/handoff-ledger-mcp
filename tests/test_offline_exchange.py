"""Two independent replicas, replay/revocation boundaries and hostile bundle handling."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from handoff_ledger_mcp import Exchange
from handoff_ledger_mcp import offline_exchange as offline
from handoff_ledger_mcp.cli import main
from handoff_ledger_mcp.server import build_server


def encoded(value):
    return json.dumps(value).encode("utf-8")


def rechecksum(bundle):
    """Produce a well-formed untrusted input to exercise semantic checks, not just hashes."""
    header = {key: value for key, value in bundle.items() if key != "events"}
    previous = None
    for event in bundle["events"]:
        event["previous_digest"] = previous
        payload = {key: value for key, value in event.items() if key != "digest"}
        raw = json.dumps(dict(header, event=payload), sort_keys=True,
                         separators=(",", ":"), ensure_ascii=True)
        previous = hashlib.sha256(raw.encode("ascii")).hexdigest()
        event["digest"] = previous
    return encoded(bundle)


class OfflineExchangeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ("a", "b"):
            (self.root / name).mkdir()
        self.a, self.b = Exchange(self.root / "a"), Exchange(self.root / "b")
        self.ia = offline.initialize(self.a)
        self.ib = offline.initialize(self.b, self.ia["project_id"])
        self.epoch = str(uuid4())
        offline.pair(self.a, self.ib["device_id"], self.epoch)
        offline.pair(self.b, self.ia["device_id"], self.epoch)

    def note(self, ex, summary="baseline", revision=0, topic="work", **kwargs):
        return ex.task_handoff(topic, summary, revision, "synthetic-worker", [], **kwargs)

    def export(self, revision=None, **kwargs):
        return offline.export_bundle(self.a, self.ib["device_id"], "work", revision=revision, **kwargs)

    def inbox(self):
        return offline.inbox(self.b, self.ia["device_id"], "work")

    def snapshot(self, ex, *, incoming_only=False):
        with ex.connect() as db:
            names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {name: [tuple(r) for r in db.execute(f'SELECT * FROM "{name}" ORDER BY rowid')]
                    for name in names if (name == "offline_incoming" if incoming_only
                                          else not name.startswith("offline_"))}

    def assert_rejected(self, raw):
        before = self.snapshot(self.b, incoming_only=True)
        with self.assertRaises(ValueError):
            offline.import_bundle(self.b, raw)
        self.assertEqual(self.snapshot(self.b, incoming_only=True), before)

    def test_two_replicas_conflicts_restart_duplicates_and_current_local_comparison(self):
        for ex in (self.a, self.b):
            self.note(ex, progress={"next": "check behavior"})
        first = self.export(1)
        self.assertEqual(offline.import_bundle(self.b, first)["inbox"]["comparison"], "matches_local")
        self.note(self.a, "independent edit A", 1, progress={"done": "A tests"})
        self.note(self.b, "independent edit B", 1, progress={"done": "B tests"})
        current = self.export(2)
        reverse = offline.export_bundle(self.b, self.ia["device_id"], "work", revision=2)
        before_a, before_b = self.snapshot(self.a), self.snapshot(self.b)
        left = offline.import_bundle(Exchange(self.a.project), reverse)
        right = offline.import_bundle(Exchange(self.b.project), current)
        self.assertEqual(left["inbox"]["comparison"], "conflict")
        self.assertEqual(right["inbox"]["comparison"], "conflict")
        self.assertFalse(right["inbox"]["locally_verified"])
        self.assertEqual(right["inbox"]["evidence"], "not_transferred")
        self.assertEqual((right["imported"], right["duplicates"]), (1, 1))
        self.assertEqual(self.snapshot(self.a), before_a)
        self.assertEqual(self.snapshot(self.b), before_b)
        repeated = offline.import_bundle(self.b, current)
        self.assertEqual((repeated["imported"], repeated["duplicates"]), (0, 2))
        self.assertEqual(offline.import_bundle(self.b, first)["inbox"]["latest"]["seq"], 2)
        self.note(self.b, "independent edit A", 2, progress={"done": "A tests"})
        view = self.inbox()
        self.assertEqual(view["comparison"], "matches_local")
        self.assertEqual(view["current_local"]["revision"], 3)
        self.assertEqual(view["history"][-1]["local_revision_at_import"], 2)

    def test_exact_whitelist_excludes_receipts_private_data_and_unselected_topics(self):
        private = "SYNTHETIC_LOCAL_ONLY"
        receipt = dict(
            project="/synthetic/workspace", manifest={"files": [{"path": private}]},
            permissions=private, checkpoint=dict(
                progress={"next": "review public change"}, checks=[{"command": private}],
                memory_refs=[private], direction_revision=99, git={"oid": private},
                fingerprint=private, saved_at=private))
        with self.a.connect() as db:
            db.execute("INSERT INTO task_handoffs VALUES (?,?,?,?,?)",
                       ("work", 1, private, "public change", json.dumps(receipt)))
            db.execute("INSERT INTO tasks(id,state,body,claim,review) VALUES (?,?,?,?,?)",
                       ("work", "accepted", private, "SYNTHETIC_CLAIM_CREDENTIAL", private))
        self.note(self.a, private, topic="unselected")
        for name in ("private-notes.json", "host-settings.json", "approvals.json"):
            (self.a.directory / name).write_text(private, encoding="utf-8")
        view = offline.preview(self.a, "work", 1)
        raw = self.export(1)
        self.assertNotIn(private, raw.decode())
        self.assertNotIn("SYNTHETIC_CLAIM_CREDENTIAL", raw.decode())
        self.assertNotIn("/synthetic/workspace", raw.decode())
        self.assertNotIn(str(self.a.project), raw.decode())
        self.assertEqual(json.loads(raw)["events"][0]["content"], view["content"])
        before = self.snapshot(self.b)
        got = offline.import_bundle(self.b, raw)
        self.assertEqual(got["inbox"]["comparison"], "incoming")
        self.assertEqual(self.snapshot(self.b), before)
        self.assertEqual(self.b.list_handoffs(), [])
        self.assertEqual(self.b.list_tasks(), [])

    def test_current_revision_required_for_new_selection_and_history_can_be_resent(self):
        self.note(self.a)
        self.assertEqual(offline.preview(self.a, "work", 1)["content"]["summary"], "baseline")
        first = self.export(1)
        self.note(self.a, "unselected update", 1)
        with self.assertRaisesRegex(ValueError, "revision changed"):
            self.export(1)
        self.assertEqual(self.export(), first)
        self.assertEqual(len(json.loads(self.export(2))["events"]), 2)
        self.assertEqual(self.export(2), self.export())
        self.assertEqual(len(offline.status(self.a)["pairs"]), 1)

    def test_withdrawal_terminal_old_prefix_cannot_resurrect_and_local_note_survives(self):
        self.note(self.a)
        self.note(self.b, "keep local draft")
        first = self.export(1)
        tombstone = self.export(withdraw=True)
        # Receiver may miss all earlier packages; full history catches it up.
        got = offline.import_bundle(self.b, tombstone)
        self.assertEqual((got["imported"], got["inbox"]["comparison"]), (2, "withdrawn"))
        self.assertEqual(offline.import_bundle(self.b, first)["inbox"]["comparison"], "withdrawn")
        self.assertEqual(offline.import_bundle(self.b, tombstone)["imported"], 0)
        self.assertEqual(self.export(withdraw=True), tombstone)
        self.assertEqual(self.export(), tombstone)
        self.note(self.a, "new local work", 1)
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            self.export(2)
        self.assertEqual(self.b.task_handoff("work")["summary"], "keep local draft")
        self.assertEqual(len(self.inbox()["history"]), 2)
        forged = json.loads(tombstone)
        forged["events"].append(dict(forged["events"][0], seq=3, source_revision=2))
        self.assert_rejected(rechecksum(forged))

    def test_revoke_and_repair_fences_old_epochs_on_both_directions(self):
        self.note(self.a)
        raw = self.export(1)
        offline.import_bundle(self.b, raw)
        offline.revoke(self.b, self.ia["device_id"])
        offline.revoke(self.b, self.ia["device_id"])  # idempotent
        self.assert_rejected(raw)  # even a duplicate from a revoked peer is refused
        self.assertFalse(self.inbox()["pairing_active"])
        with self.assertRaises(ValueError):
            offline.export_bundle(self.b, self.ia["device_id"], "work")
        with self.assertRaisesRegex(ValueError, "already used"):
            offline.pair(self.b, self.ia["device_id"], self.epoch)
        fresh = str(uuid4())
        with self.assertRaisesRegex(ValueError, "revoke"):
            offline.pair(self.a, self.ib["device_id"], fresh)
        offline.revoke(self.a, self.ib["device_id"])
        offline.pair(self.a, self.ib["device_id"], fresh)
        offline.pair(self.b, self.ia["device_id"], fresh)
        self.assert_rejected(raw)
        got = offline.import_bundle(self.b, self.export(1))
        self.assertEqual((got["imported"], got["inbox"]["pairing_epoch"]), (1, fresh))
        old = offline.inbox(self.b, self.ia["device_id"], "work", self.epoch)
        self.assertEqual(len(old["history"]), 1)
        self.assertFalse(old["pairing_active"])

    def test_opt_in_and_immutable_identity_and_pairing(self):
        other = self.root / "uninitialized"
        other.mkdir()
        ex = Exchange(other)
        with ex.connect() as db:
            self.assertIsNone(db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='offline_identity'").fetchone())
        with self.assertRaisesRegex(ValueError, "not initialized"):
            offline.import_bundle(ex, self._first_bundle())
        self.assertEqual(offline.initialize(self.a), self.ia)
        with self.assertRaisesRegex(ValueError, "immutable"):
            offline.initialize(self.a, str(uuid4()))
        with self.assertRaisesRegex(ValueError, "itself"):
            offline.pair(self.a, self.ia["device_id"], str(uuid4()))
        for bad in (True, 1, {}, "", "1234", "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA", UUID_ZERO):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                offline.initialize(ex, bad)
        self.assertEqual(offline.pair(self.a, self.ib["device_id"], self.epoch)["active"], 1)

    def _first_bundle(self):
        self.note(self.a)
        return self.export(1)

    def test_foreign_project_wrong_target_unknown_peer_and_epoch_are_atomic(self):
        bundle = json.loads(self._first_bundle())
        for key in ("project_id", "target_device", "source_device", "pairing_epoch"):
            with self.subTest(key=key):
                modified = dict(bundle, **{key: str(uuid4())})
                self.assert_rejected(rechecksum(modified))

    def test_invalid_fields_types_and_order_rejected_before_any_insert(self):
        self.note(self.a)
        self.export(1)
        self.note(self.a, "second", 1)
        bundle = json.loads(self.export(2))
        cases = [
            ("version", True), ("version", 1.0), ("version", 2),
            ("format", []), ("events", {}), ("events", []),
            ("topic", "../private\n"), ("project_id", 1), ("receipt", {}),
        ]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                self.assert_rejected(encoded(dict(bundle, **{key: value})))
        for key, value in [
            ("seq", True), ("seq", 4), ("previous_digest", []), ("digest", "bad"),
            ("source_revision", True), ("source_revision", 1.5), ("source_revision", 2**63),
            ("kind", "approve"), ("content", []), ("content", {"summary": "only"}),
            ("content", {"summary": "safe", "progress": {"checks": "not allowed"}}),
            ("content", {"summary": "safe", "progress": {"done": True}}),
            ("content", {"summary": "safe", "progress": [], "receipt": {}}),
            ("content", {"summary": "\ud800", "progress": {}}),
            ("content", {"summary": "x\x00y", "progress": {}}),
            ("permissions", {"approved": True}),
        ]:
            with self.subTest(key=key, value=value):
                modified = copy.deepcopy(bundle)
                modified["events"][1][key] = value
                self.assert_rejected(encoded(modified))
        for events in (list(reversed(bundle["events"])), bundle["events"][1:],
                       [bundle["events"][0]] * (offline.MAX_EVENTS + 1)):
            self.assert_rejected(encoded(dict(bundle, events=events)))
        for field in ("source_revision", "seq"):
            modified = copy.deepcopy(bundle)
            modified["events"][1][field] = 1
            self.assert_rejected(rechecksum(modified))

    def test_checksum_mismatch_and_known_history_fork_leave_no_partial_updates(self):
        first = self._first_bundle()
        offline.import_bundle(self.b, first)
        self.note(self.a, "second", 1)
        self.export(2)
        self.note(self.a, "third", 2)
        bundle = json.loads(self.export(3))
        bundle["events"][-1]["content"]["summary"] = "changed during transfer"
        self.assert_rejected(encoded(bundle))
        bundle["events"][0]["content"]["summary"] = "different history"
        self.assert_rejected(rechecksum(bundle))
        self.assertEqual(len(self.inbox()["history"]), 1)

    def test_bad_json_encoding_duplicate_keys_nesting_and_size(self):
        for raw in (b"", b"\xff", b"{}", b"[]", b'{"version":1,"version":1}',
                    b'{"events":NaN}', b'{"events":Infinity}',
                    b"[" * 2000 + b"]" * 2000, b" " * (offline.MAX_BYTES + 1)):
            with self.subTest(prefix=raw[:30]):
                self.assert_rejected(raw)
        raw = self._first_bundle().replace(b'"summary":"baseline"',
                                          b'"summary":"baseline","summary":"baseline"')
        self.assert_rejected(raw)

    def test_mid_transaction_storage_failure_rolls_back_the_entire_import(self):
        self._first_bundle()
        self.note(self.a, "second", 1)
        raw = self.export(2)
        with self.b.connect() as db:
            db.execute("""CREATE TRIGGER simulated_storage_failure BEFORE INSERT ON offline_incoming
                WHEN new.seq=2 BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            offline.import_bundle(self.b, raw)
        self.assertEqual(self.inbox()["history"], [])

    def test_suspected_credentials_paths_and_known_claims_never_export(self):
        for index, summary in enumerate(("password=abcdefghi", "C:\\synthetic\\file",
                                         "/home/synthetic/file", "user@example.invalid",
                                         "SYNTHETIC_CLAIM_CREDENTIAL")):
            topic = f"unsafe-{index}"
            # Simulate legacy rows that predate the handoff validation rules.
            with self.a.connect() as db:
                db.execute("INSERT INTO task_handoffs VALUES (?,?,?,?,?)",
                           (topic, 1, "", summary, None))
                if index == 4:
                    db.execute("INSERT INTO tasks(id,state,body,claim) VALUES (?,?,?,?)",
                               ("claimed", "running", "{}", summary))
            with self.subTest(summary=summary), self.assertRaises(ValueError):
                offline.export_bundle(self.a, self.ib["device_id"], topic, revision=1)
        with self.a.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM offline_outgoing").fetchone()[0], 0)

    def test_record_and_byte_limits_roll_back_and_reserve_withdrawal_capacity(self):
        self.note(self.a)
        first = self.export(1)
        self.note(self.a, "second", 1)
        with patch.object(offline, "MAX_EVENTS", 2):
            with self.assertRaisesRegex(ValueError, "limit"):
                self.export(2)
            self.assertEqual(self.export(), first)
            tombstone = self.export(withdraw=True)
        self.assertEqual(len(json.loads(tombstone)["events"]), 2)
        self.note(self.a, "x" * 100, topic="bytes")
        with patch.object(offline, "MAX_BYTES", 100):
            with self.assertRaisesRegex(ValueError, "limit"):
                offline.export_bundle(self.a, self.ib["device_id"], "bytes", revision=1)
        with self.a.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM offline_outgoing WHERE topic='bytes'").fetchone())

    def test_incoming_and_outgoing_audit_rows_are_append_only(self):
        offline.import_bundle(self.b, self._first_bundle())
        for ex, table in ((self.a, "offline_outgoing"), (self.b, "offline_incoming"),
                          (self.a, "offline_identity"), (self.a, "offline_pairs")):
            for sql in (f"DELETE FROM {table}", f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}"):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError), ex.connect() as db:
                    db.execute(sql)
            if table != "offline_pairs":
                with self.assertRaises(sqlite3.IntegrityError), ex.connect() as db:
                    db.execute(f"UPDATE {table} SET rowid=rowid")

    def test_parallel_repeated_import_and_export_are_idempotent(self):
        self.note(self.a)
        with ThreadPoolExecutor(max_workers=2) as pool:
            exports = list(pool.map(lambda _: self.export(1), range(2)))
            self.assertEqual(exports[0], exports[1])
            imports = list(pool.map(lambda _: offline.import_bundle(self.b, exports[0]), range(2)))
        self.assertCountEqual([r["imported"] for r in imports], [1, 0])
        self.assertEqual(len(self.inbox()["history"]), 1)

    def test_no_scans_commands_network_models_or_mcp_tools(self):
        raw = self._first_bundle()
        with ExitStack() as stack:
            for target in ("subprocess.Popen", "socket.socket.connect", "socket.socket.bind",
                           "pathlib.Path.rglob", "handoff_ledger_mcp.hosts.responder",
                           "handoff_ledger_mcp.hosts.team_responder",
                           "handoff_ledger_mcp.receipts.capture", "handoff_ledger_mcp.receipts.read"):
                stack.enter_context(patch(target, side_effect=AssertionError("unexpected external access")))
            offline.preview(self.a, "work", 1)
            self.export()
            offline.import_bundle(self.b, raw)
            self.inbox()
            self.export(withdraw=True)
            offline.revoke(self.b, self.ia["device_id"])
        server = build_server(self.a, client="synthetic", home=str(self.root / "home"))
        tools = {tool.name for tool in asyncio.run(server.list_tools())}
        self.assertFalse(any("offline" in name for name in tools))
        self.assertFalse(any("approve" in name for name in tools))

    def test_operator_cli_roundtrip_and_invalid_input_exit_code(self):
        def cli(ex, *args, data="", expected=0):
            out, err = io.StringIO(), io.StringIO()
            with patch("sys.stdin", io.StringIO(data)), redirect_stdout(out), redirect_stderr(err):
                code = main(["--project", str(ex.project), "offline", *args])
            self.assertEqual(code, expected, err.getvalue())
            return out.getvalue()
        self.note(self.a)
        self.assertEqual(json.loads(cli(self.a, "init")), self.ia)
        args = ("--peer", self.ib["device_id"], "--topic", "work")
        cli(self.a, "preview", "--topic", "work", "--revision", "1")
        raw = cli(self.a, "export", *args, "--revision", "1")
        self.assertEqual(json.loads(cli(self.b, "import", data=raw))["imported"], 1)
        self.assertEqual(json.loads(cli(self.b, "import", data=raw))["duplicates"], 1)
        cli(self.b, "import", data="[]", expected=1)
        view = json.loads(cli(self.b, "inbox", "--peer", self.ia["device_id"], "--topic", "work"))
        self.assertEqual(view["comparison"], "incoming")
        tombstone = cli(self.a, "withdraw", *args)
        self.assertEqual(json.loads(cli(self.b, "import", data=tombstone))["inbox"]["comparison"], "withdrawn")
        cli(self.b, "revoke", "--peer", self.ia["device_id"])
        cli(self.b, "import", data=raw, expected=1)


UUID_ZERO = "00000000-0000-0000-0000-000000000000"
