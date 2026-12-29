"""Bounded local observations of already disclosed files, never an approval or a task write."""
import json
import sqlite3
import time

from . import git_state, receipts
from .sync import _digest


def match(exchange, ids, intent):
    # A literal task ID is stronger than an inference from modified files.
    explicit = [i for i in ids if ("task:" + i) in intent.split()]
    if explicit:
        return explicit[0] if len(explicit) == 1 else None
    if not (exchange.project / ".git").exists():
        return None
    try:
        changed = set(git_state.status(exchange.project, exchange._storage_prefixes()))
        if not changed or len(changed) > receipts.LIMIT:
            return None
        with exchange.connect() as db:
            if db.execute("SELECT 1 FROM tasks UNION ALL SELECT 1 FROM directions LIMIT 1").fetchone():
                return None
            rows = db.execute("SELECT task_id,receipt FROM task_handoffs LIMIT 33")
            matches = []
            seen = set()
            for topic, raw in rows:
                seen.add(topic)
                record = json.loads(raw or "{}")
                if record.get("coverage") != "complete":
                    return None
                paths = {f["path"] for f in record["manifest"]["files"]}
                if changed & paths:
                    if not changed <= paths:
                        return None
                    matches.append(topic)
            if seen == set(ids) and len(matches) == 1:
                return matches[0]
    except (git_state.GitUnavailable, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return None


def observe(exchange, topic, revision):
    """One replaceable draft per topic. No file contents, chat, commands or client identity."""
    with exchange.connect() as db:
        row = db.execute("SELECT receipt FROM task_handoffs WHERE task_id=? AND revision=?",
                         (topic, revision)).fetchone()
    if not row or not row[0]:
        return
    saved = json.loads(row[0])
    files = (saved.get("manifest") or {}).get("files", [])
    if not files or len(files) > receipts.LIMIT:
        return
    old = {f["path"]: f["sha256"] for f in files}
    current = receipts.capture(exchange.project, exchange._storage_prefixes(), list(old))
    new = {f["path"]: f["sha256"] for f in (current["manifest"] or {}).get("files", [])}
    count = sum(old[k] != new.get(k) for k in old)
    with exchange.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM task_handoffs WHERE task_id=? AND revision=?",
                          (topic, revision)).fetchone():
            return
        db.execute("""CREATE TABLE IF NOT EXISTS activity_drafts(
            topic TEXT PRIMARY KEY,revision INTEGER,digest TEXT,changed INTEGER,observed INTEGER)""")
        if not count:
            db.execute("DELETE FROM activity_drafts WHERE topic=?", (topic,))
            return
        db.execute("""INSERT INTO activity_drafts VALUES(?,?,?,?,?)
            ON CONFLICT(topic) DO UPDATE SET revision=excluded.revision,digest=excluded.digest,
            changed=excluded.changed,observed=excluded.observed
            WHERE digest!=excluded.digest OR revision!=excluded.revision""",
            (topic, revision, _digest(new), count, int(time.time())))
        db.execute("""DELETE FROM activity_drafts WHERE observed < ? OR rowid IN (
            SELECT rowid FROM activity_drafts ORDER BY observed DESC,rowid DESC LIMIT -1 OFFSET 128)""",
            (int(time.time()) - 604800,))


def previous_change(exchange, topic, revision):
    with exchange.connect() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='activity_drafts'").fetchone():
            return None
        row = db.execute("""SELECT changed,observed FROM activity_drafts
            WHERE topic=? AND revision=? AND observed>=?""", (topic, revision, int(time.time())-604800)).fetchone()
    if row:
        return dict(changed=row[0], observed=row[1])
