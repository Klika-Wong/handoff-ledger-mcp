"""Optional operator-set direction for Quick Mode, independent of checkpoint revisions."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import PureWindowsPath
import sqlite3

from .paths import is_link


def initialize(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS directions (
        topic TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY(topic, revision))""")
    for event in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS directions_no_{event}
            BEFORE {event} ON directions BEGIN
            SELECT RAISE(ABORT, 'direction history is append-only'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS directions_no_replace
        BEFORE INSERT ON directions WHEN EXISTS (
            SELECT 1 FROM directions WHERE topic=new.topic AND revision=new.revision)
        BEGIN SELECT RAISE(ABORT, 'direction revision already exists'); END""")


def read(db, topic, revision=None):
    if revision is None:
        row = db.execute("SELECT data FROM directions WHERE topic=? ORDER BY revision DESC LIMIT 1",
                         (topic,)).fetchone()
    else:
        row = db.execute("SELECT data FROM directions WHERE topic=? AND revision=?",
                         (topic, revision)).fetchone()
    return json.loads(row[0]) if row else None


def history(db, topic, before=None):
    rows = db.execute("""SELECT data FROM directions WHERE topic=?
        AND (? IS NULL OR revision < ?) ORDER BY revision DESC LIMIT 50""", (topic, before, before))
    return [json.loads(r[0]) for r in rows]


def topics(db):
    rows = db.execute("""SELECT d.topic, d.data FROM directions d JOIN
        (SELECT topic, MAX(revision) AS revision FROM directions GROUP BY topic)
        USING(topic,revision) ORDER BY d.topic""")
    return [dict(task_id=topic, revision=d["revision"], pending=bool(d["pending"]))
            for topic, raw in rows for d in [json.loads(raw)]]


def expect(current, revision):
    actual = current["revision"] if current else 0
    if type(revision) is not int or revision != actual:
        raise ValueError(f"direction conflict: read direction revision {actual} before saving")


def append(db, topic, current, event, scope, actor, reason, pending=None):
    revision = current["revision"] + 1 if current else 1
    basis = revision if event in ("set", "accepted") else current["basis"]
    data = dict(revision=revision, basis=basis, event=event, scope=scope,
                actor=actor, reason=reason, pending=pending,
                at=datetime.now(timezone.utc).isoformat())
    if current and current["pending"] and not pending:
        data["resolved_revision"] = current["revision"]
    encoded = json.dumps(data, ensure_ascii=False)
    if db.execute("SELECT 1 FROM tasks WHERE claim IS NOT NULL AND instr(?, claim)>0 LIMIT 1",
                  (encoded,)).fetchone():
        raise ValueError("remove claim credentials from direction data")
    db.execute("INSERT INTO directions VALUES (?,?,?)", (topic, revision, encoded))
    return data


def paths(exchange, values, validate):
    if not isinstance(values, list) or not 1 <= len(values) <= 30:
        raise ValueError("list 1..30 exact project-relative files")
    result = []
    reserved = (".git/", *(p.casefold() for p in exchange._storage_prefixes()))
    for value in values:
        name = validate(value, 500).replace("\\", "/")
        parts = name.split("/")
        if (PureWindowsPath(name).drive or ":" in name or any(x in name for x in "*?[]")
                or any(p in ("", ".", "..") or p.strip() != p or p.endswith(".")
                       or p.casefold() == ".git" for p in parts)
                or (name.casefold() + "/").startswith(reserved)):
            raise ValueError("use exact relative paths outside ledger storage")
        target = exchange.project
        for part in parts:
            target = target / part
            if is_link(target):
                raise ValueError("linked paths are outside direction scope")
        if not target.resolve().is_relative_to(exchange.project) or target.is_dir():
            raise ValueError("expected project-relative file")
        if name in result:
            raise ValueError("duplicate direction path")
        result.append(name)
    return sorted(result)


def field(exchange, key, value, validate):
    if key == "goal":
        return validate(value, 2000).strip()
    if key == "files":
        return paths(exchange, value, validate)
    if key == "acceptance" and isinstance(value, list) and 1 <= len(value) <= 20:
        return [validate(c, 500).strip() for c in value]
    raise ValueError("change goal, files or 1..20 acceptance conditions")


def propose(exchange, db, topic, current, proposal, author, validate):
    if current["pending"]:
        raise ValueError("one proposal is already pending; continue work inside the current scope")
    if not isinstance(proposal, dict) or set(proposal) != {"field", "proposed", "reason", "risk"}:
        raise ValueError("supply field, proposed, reason and risk")
    key = proposal["field"]
    value = field(exchange, key, proposal["proposed"], validate)
    if value == current["scope"][key]:
        raise ValueError("unchanged direction needs no proposal")
    reason = validate(proposal["reason"], 1000)
    pending = dict(field=key, current=current["scope"][key], proposed=value,
                   reason=reason, risk=validate(proposal["risk"], 1000))
    return append(db, topic, current, "proposed", current["scope"], author, reason, pending)


def advise(exchange, current, planned, validate):
    if not current:
        raise ValueError("no Quick Mode direction set for this topic")
    files = paths(exchange, planned, validate)
    inside = current["scope"]["files"]
    outside = [name for name in files if name not in inside]
    return dict(in_scope=[name for name in files if name in inside], outside=outside,
                action="ask_human" if outside else "within_scope",
                advisory_only=True)
