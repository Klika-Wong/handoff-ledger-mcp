"""Opt-in, operator-only note exchange. No transport, evidence verification or merge.

Only this module's explicit initialization creates its local tables. Bundles carry
selected prose, never the SQLite database or the checkpoint receipt. SHA-256 here
is a content checksum, not authentication; transfer over a trusted offline channel.
"""
from __future__ import annotations

import hashlib
import json
import re
from uuid import UUID, uuid4

from . import checkpoints
from .exchange import validated
from .pool_import import _sensitive_labels

MAX_BYTES = 1_048_576
MAX_EVENTS = 64
_FORMAT = "handoff-ledger-offline"
_HEADER = {"format", "version", "project_id", "source_device", "target_device",
           "pairing_epoch", "topic"}
_EVENT = {"seq", "previous_digest", "kind", "source_revision", "content", "digest"}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PROGRESS = {"goal", "done", "decisions", "attempts", "pending", "next", "question"}


def _json(value):
    # Fixed v1 serialization, including ASCII escapes, for portable checksums.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode("ascii")).hexdigest()


def _uuid(value):
    if not isinstance(value, str):
        raise ValueError("expected a canonical UUID")
    try:
        parsed = UUID(value)
    except ValueError:
        raise ValueError("expected a canonical UUID") from None
    if str(parsed) != value or parsed.int == 0:
        raise ValueError("expected a canonical nonzero UUID")
    return value


def _text(value, limit):
    validated(value, limit)
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError("invalid Unicode in shared text") from None
    if any(ord(c) < 32 and c not in "\n\r\t" for c in value):
        raise ValueError("control character in shared text")
    if _sensitive_labels(value):
        raise ValueError("shared text contains a suspected credential, private path or email")
    return value


def _topic(value):
    _text(value, 64)
    if value != value.strip() or any(c in value for c in "\n\r\t"):
        raise ValueError("topic must be a single trimmed line")
    return value


def _content(value):
    if not isinstance(value, dict) or set(value) != {"summary", "progress"}:
        raise ValueError("content requires only summary and progress")
    _text(value["summary"], 4000)
    progress = value["progress"]
    if not isinstance(progress, dict) or set(progress) - _PROGRESS:
        raise ValueError("invalid shared progress fields")
    for text in progress.values():
        _text(text, 2000)
    return value


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS offline_identity (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
        project_id TEXT NOT NULL, device_id TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS offline_pairs (
        epoch TEXT PRIMARY KEY, peer TEXT NOT NULL,
        active INTEGER NOT NULL CHECK(active IN (0,1)))""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS offline_active_peer
        ON offline_pairs(peer) WHERE active=1""")
    for table in ("offline_outgoing", "offline_incoming"):
        extra = ", local_revision INTEGER NOT NULL, local_digest TEXT" if table.endswith("incoming") else ""
        db.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
            peer TEXT NOT NULL, epoch TEXT NOT NULL, topic TEXT NOT NULL,
            seq INTEGER NOT NULL, event TEXT NOT NULL{extra},
            PRIMARY KEY(peer, epoch, topic, seq))""")
    for table, keys in (
        ("offline_identity", ("singleton",)),
        ("offline_outgoing", ("peer", "epoch", "topic", "seq")),
        ("offline_incoming", ("peer", "epoch", "topic", "seq")),
    ):
        for action in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_{action}
                BEFORE {action} ON {table} BEGIN
                SELECT RAISE(ABORT, 'offline history is append-only'); END""")
        match = " AND ".join(f"{key}=new.{key}" for key in keys)
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_replace
            BEFORE INSERT ON {table} WHEN EXISTS (SELECT 1 FROM {table} WHERE {match})
            BEGIN SELECT RAISE(ABORT, 'offline history already exists'); END""")
    # Keep retired epochs forever: deleting/reusing an epoch would admit old packages.
    db.execute("""CREATE TRIGGER IF NOT EXISTS offline_pairs_delete
        BEFORE DELETE ON offline_pairs BEGIN
        SELECT RAISE(ABORT, 'pairing history is permanent'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS offline_pairs_update
        BEFORE UPDATE ON offline_pairs WHEN new.epoch != old.epoch OR new.peer != old.peer
        OR new.active != 0 OR old.active != 1 BEGIN
        SELECT RAISE(ABORT, 'only revocation is allowed'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS offline_pairs_replace
        BEFORE INSERT ON offline_pairs WHEN EXISTS (
        SELECT 1 FROM offline_pairs WHERE epoch=new.epoch) BEGIN
        SELECT RAISE(ABORT, 'pairing epoch already exists'); END""")


def _identity(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='offline_identity'").fetchone():
        raise ValueError("offline exchange is not initialized; run offline init")
    row = db.execute("SELECT project_id, device_id FROM offline_identity").fetchone()
    if row is None:
        raise ValueError("offline exchange is not initialized; run offline init")
    return dict(row)


def initialize(exchange, project_id=None, device_id=None):
    """Bind this local directory once. Other replicas share the logical project ID."""
    if project_id is not None:
        _uuid(project_id)
    if device_id is not None:
        _uuid(device_id)
    with exchange.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        _schema(db)
        row = db.execute("SELECT project_id, device_id FROM offline_identity").fetchone()
        if row:
            if ((project_id is not None and project_id != row["project_id"])
                    or (device_id is not None and device_id != row["device_id"])):
                raise ValueError("offline identity is immutable")
        else:
            db.execute("INSERT INTO offline_identity VALUES (1,?,?)",
                       (project_id or str(uuid4()), device_id or str(uuid4())))
        return _identity(db)


def status(exchange):
    with exchange.connect() as db:
        db.execute("BEGIN")
        return dict(_identity(db), pairs=[dict(r) for r in db.execute(
            "SELECT peer, epoch, active FROM offline_pairs ORDER BY rowid")])


def pair(exchange, peer, epoch):
    _uuid(peer)
    _uuid(epoch)
    with exchange.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        identity = _identity(db)
        if identity["device_id"] == peer:
            raise ValueError("cannot pair a device with itself")
        used = db.execute("SELECT * FROM offline_pairs WHERE epoch=?", (epoch,)).fetchone()
        if used:
            if used["peer"] == peer and used["active"]:
                return dict(used)
            raise ValueError("pairing epoch was already used; choose a new UUID on both devices")
        if db.execute("SELECT 1 FROM offline_pairs WHERE peer=? AND active=1", (peer,)).fetchone():
            raise ValueError("revoke the active pairing before re-pairing")
        db.execute("INSERT INTO offline_pairs VALUES (?,?,1)", (epoch, peer))
        return dict(peer=peer, epoch=epoch, active=1)


def _pair(db, peer, epoch=None, *, active=True):
    _uuid(peer)
    if epoch is not None:
        _uuid(epoch)
    row = db.execute(
        "SELECT * FROM offline_pairs WHERE peer=? AND (? IS NULL OR epoch=?) "
        "ORDER BY rowid DESC LIMIT 1", (peer, epoch, epoch),
    ).fetchone()
    if row is None or (active and not row["active"]):
        raise ValueError("unknown or revoked pairing")
    return dict(row)


def revoke(exchange, peer):
    with exchange.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        _identity(db)
        paired = _pair(db, peer, active=False)
        if paired["active"]:
            db.execute("UPDATE offline_pairs SET active=0 WHERE epoch=?", (paired["epoch"],))
        return dict(paired, active=0)


def _local(db, topic):
    row = db.execute("SELECT revision, summary, receipt FROM task_handoffs WHERE task_id=?",
                     (topic,)).fetchone()
    if row is None:
        return dict(revision=0, content=None)
    # Never use task_handoff(): that would read/verify evidence files. Project only
    # prose from the receipt, and never author, checks, manifests or approvals.
    return dict(revision=row["revision"], content=dict(
        summary=row["summary"], progress=checkpoints.metadata(row["receipt"]).get("progress", {})))


def _selection(db, topic, revision):
    if type(revision) is not int or revision < 1:
        raise ValueError("select a positive current handoff revision")
    local = _local(db, topic)
    if local["revision"] != revision:
        raise ValueError("handoff revision changed or missing; preview the current revision")
    _content(local["content"])
    payload = _json(dict(topic=topic, **local["content"]))
    if db.execute("SELECT 1 FROM tasks WHERE claim IS NOT NULL AND claim != '' "
                  "AND instr(?,claim)>0 LIMIT 1", (payload,)).fetchone():
        raise ValueError("remove the claim credential from shared text")
    return local["content"]


def preview(exchange, topic, revision):
    _topic(topic)
    with exchange.connect() as db:
        db.execute("BEGIN")
        return dict(_identity(db), topic=topic, source_revision=revision,
                    content=_selection(db, topic, revision))


def _header(identity, peer, epoch, topic):
    return dict(format=_FORMAT, version=1, project_id=identity["project_id"],
                source_device=identity["device_id"], target_device=peer,
                pairing_epoch=epoch, topic=topic)


def _event(header, events, kind, revision=None, content=None):
    event = dict(seq=len(events) + 1, previous_digest=events[-1]["digest"] if events else None,
                 kind=kind, source_revision=revision, content=content)
    return dict(event, digest=_digest(dict(header, event=event)))


def _encoded(header, events):
    raw = _json(dict(header, events=events)).encode("ascii")
    # Reserve room for the CLI newline, including CRLF on Windows.
    if len(events) > MAX_EVENTS or len(raw) + 2 > MAX_BYTES:
        raise ValueError("offline history limit exceeded; no event was saved")
    return raw


def _events(db, table, peer, epoch, topic):
    # table is an internal constant, never supplied in a package.
    return [dict(row) for row in db.execute(
        f"SELECT * FROM {table} WHERE peer=? AND epoch=? AND topic=? ORDER BY seq",
        (peer, epoch, topic))]


def export_bundle(exchange, peer, topic, *, revision=None, withdraw=False):
    """Export selected current prose, resend history, or append a terminal withdrawal."""
    _topic(topic)
    if type(withdraw) is not bool or (withdraw and revision is not None):
        raise ValueError("withdrawal cannot include a handoff revision")
    with exchange.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        identity = _identity(db)
        paired = _pair(db, peer)
        epoch = paired["epoch"]
        header = _header(identity, peer, epoch, topic)
        events = [json.loads(row["event"]) for row in _events(
            db, "offline_outgoing", peer, epoch, topic)]
        addition = None
        if withdraw:
            if not events:
                raise ValueError("cannot withdraw a topic that was never exported")
            if events[-1]["kind"] != "withdraw":
                addition = _event(header, events, "withdraw")
        elif revision is not None:
            if events and events[-1]["kind"] == "withdraw":
                raise ValueError("topic was withdrawn in this pairing epoch")
            content = _selection(db, topic, revision)
            if not events or events[-1]["source_revision"] != revision:
                if events and revision < events[-1]["source_revision"]:
                    raise ValueError("source revision cannot move backwards")
                addition = _event(header, events, "note", revision, content)
            elif events[-1]["content"] != content:
                raise ValueError("content changed without a new handoff revision")
        if addition:
            events.append(addition)
        if not events:
            raise ValueError("no shared history; select a handoff revision first")
        raw = _encoded(header, events)
        if events[-1]["kind"] != "withdraw":
            # Always retain enough count/byte capacity to withdraw the stream.
            _encoded(header, events + [_event(header, events, "withdraw")])
        if addition:
            db.execute("INSERT INTO offline_outgoing VALUES (?,?,?,?,?)",
                       (peer, epoch, topic, addition["seq"], _json(addition)))
        return raw


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("non-finite JSON number")


def _decode(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("expected a bounded UTF-8 JSON bundle")
    try:
        bundle = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
    except (UnicodeError, RecursionError, json.JSONDecodeError):
        raise ValueError("invalid UTF-8 JSON bundle") from None
    if not isinstance(bundle, dict) or set(bundle) != _HEADER | {"events"}:
        raise ValueError("invalid bundle fields")
    if bundle["format"] != _FORMAT or type(bundle["version"]) is not int or bundle["version"] != 1:
        raise ValueError("unsupported offline bundle format/version")
    for key in ("project_id", "source_device", "target_device", "pairing_epoch"):
        _uuid(bundle[key])
    if bundle["source_device"] == bundle["target_device"]:
        raise ValueError("source and target devices must differ")
    _topic(bundle["topic"])
    events = bundle["events"]
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_EVENTS:
        raise ValueError("invalid event count")
    header = {key: bundle[key] for key in _HEADER}
    previous, revision, withdrawn = None, 0, False
    for index, event in enumerate(events, 1):
        if not isinstance(event, dict) or set(event) != _EVENT:
            raise ValueError("invalid event fields")
        if type(event["seq"]) is not int or event["seq"] != index or event["previous_digest"] != previous:
            raise ValueError("expected complete ordered history from sequence 1")
        if withdrawn:
            raise ValueError("withdrawal is terminal for this pairing epoch")
        if event["kind"] == "note":
            current = event["source_revision"]
            if type(current) is not int or not revision < current <= 2**63 - 1:
                raise ValueError("source revisions must be increasing positive integers")
            revision = current
            _content(event["content"])
        elif event["kind"] == "withdraw":
            if index == 1 or event["source_revision"] is not None or event["content"] is not None:
                raise ValueError("withdrawal requires earlier notes and no content")
            withdrawn = True
        else:
            raise ValueError("unknown offline event kind")
        digest = event["digest"]
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise ValueError("invalid event digest")
        payload = {key: value for key, value in event.items() if key != "digest"}
        if digest != _digest(dict(header, event=payload)):
            raise ValueError("event digest mismatch")
        previous = digest
    # Match the export bound even if an input uses more compact Unicode escapes.
    _encoded(header, events)
    if not withdrawn:
        _encoded(header, events + [_event(header, events, "withdraw")])
    return bundle


def _comparison(event, local):
    if event["kind"] == "withdraw":
        return "withdrawn"
    if local["content"] is None:
        return "incoming"
    if event["content"] == local["content"]:
        return "matches_local"
    # No common ancestor is implied by matching topic names. Be conservative even
    # on first contact; this is divergence, not a proven three-way merge conflict.
    return "conflict"


def _inbox(db, identity, paired, topic):
    rows = _events(db, "offline_incoming", paired["peer"], paired["epoch"], topic)
    local = _local(db, topic)
    history = []
    for row in rows:
        event = json.loads(row["event"])
        history.append(dict(event=event, local_revision_at_import=row["local_revision"],
                            local_digest_at_import=row["local_digest"]))
    latest = history[-1]["event"] if history else None
    return dict(project_id=identity["project_id"], source_device=paired["peer"],
                target_device=identity["device_id"], pairing_epoch=paired["epoch"],
                pairing_active=bool(paired["active"]), topic=topic, history=history,
                latest=latest, comparison=_comparison(latest, local) if latest else "empty",
                current_local=local, locally_verified=False, evidence="not_transferred")


def import_bundle(exchange, raw):
    """Validate the whole bundle before appending anything; never overwrite local notes."""
    bundle = _decode(raw)
    peer, epoch, topic = bundle["source_device"], bundle["pairing_epoch"], bundle["topic"]
    with exchange.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        identity = _identity(db)
        if bundle["project_id"] != identity["project_id"]:
            raise ValueError("foreign logical project")
        if bundle["target_device"] != identity["device_id"]:
            raise ValueError("bundle targets another device")
        paired = _pair(db, peer, epoch)
        rows = _events(db, "offline_incoming", peer, epoch, topic)
        known = {row["seq"]: json.loads(row["event"]) for row in rows}
        additions = []
        for event in bundle["events"]:
            old = known.get(event["seq"])
            if old is not None:
                if old != event:
                    raise ValueError("incoming history fork; reconcile with the sender")
            else:
                additions.append(event)
        # A valid full history can only extend our prefix or be its old prefix.
        if additions and rows and known[len(rows)]["kind"] == "withdraw":
            raise ValueError("withdrawn history cannot be extended")
        local = _local(db, topic)
        local_digest = _digest(local["content"]) if local["content"] is not None else None
        for event in additions:
            db.execute("INSERT INTO offline_incoming VALUES (?,?,?,?,?,?,?)",
                       (peer, epoch, topic, event["seq"], _json(event), local["revision"], local_digest))
        return dict(imported=len(additions), duplicates=len(bundle["events"]) - len(additions),
                    inbox=_inbox(db, identity, paired, topic))


def inbox(exchange, peer, topic, epoch=None):
    """Read an exact bounded stream, including retired pairing epochs for audit."""
    _topic(topic)
    with exchange.connect() as db:
        db.execute("BEGIN")
        return _inbox(db, _identity(db), _pair(db, peer, epoch, active=False), topic)


def add_parser(subparsers):
    group = subparsers.add_parser("offline", help="Operator-only, opt-in offline note exchange")
    commands = group.add_subparsers(dest="offline_command", required=True)
    init = commands.add_parser("init", help="Create immutable logical project/device UUIDs locally")
    init.add_argument("--project-id", help="Share this logical project UUID across replicas")
    init.add_argument("--device-id", help="Distinct UUID for this replica (default: generated)")
    commands.add_parser("status", help="Inspect local identity and pairing history")
    pairing = commands.add_parser("pair", help="Pair explicitly on both devices using the same new epoch")
    pairing.add_argument("--peer", required=True)
    pairing.add_argument("--epoch", required=True)
    revocation = commands.add_parser("revoke", help="Immediately reject local imports/exports for a peer")
    revocation.add_argument("--peer", required=True)
    view = commands.add_parser("preview", help="Review the exact current prose eligible for selection")
    view.add_argument("--topic", required=True)
    view.add_argument("--revision", type=int, required=True)
    for action in ("export", "withdraw"):
        command = commands.add_parser(action, help="Print the selected stream's full JSON history")
        command.add_argument("--peer", required=True)
        command.add_argument("--topic", required=True)
        if action == "export":
            command.add_argument("--revision", type=int, help="Select current revision; omit to resend history")
    commands.add_parser("import", help="Read one bounded JSON bundle from stdin into the local inbox")
    view = commands.add_parser("inbox", help="Compare incoming history with the current local note")
    view.add_argument("--peer", required=True)
    view.add_argument("--topic", required=True)
    view.add_argument("--epoch", help="Inspect an old pairing epoch (default: latest)")


def run(exchange, args, stdin, stdout):
    action = args.offline_command
    if action == "init":
        result = initialize(exchange, args.project_id, args.device_id)
    elif action == "status":
        result = status(exchange)
    elif action == "pair":
        result = pair(exchange, args.peer, args.epoch)
    elif action == "revoke":
        result = revoke(exchange, args.peer)
    elif action == "preview":
        result = preview(exchange, args.topic, args.revision)
    elif action in ("export", "withdraw"):
        raw = export_bundle(exchange, args.peer, args.topic,
                            revision=getattr(args, "revision", None), withdraw=action == "withdraw")
        stdout.write(raw.decode("ascii") + "\n")
        return
    elif action == "import":
        stream = getattr(stdin, "buffer", stdin)
        raw = stream.read(MAX_BYTES + 1)
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        result = import_bundle(exchange, raw)
    else:
        result = inbox(exchange, args.peer, args.topic, args.epoch)
    stdout.write(json.dumps(result, ensure_ascii=True, indent=2) + "\n")
