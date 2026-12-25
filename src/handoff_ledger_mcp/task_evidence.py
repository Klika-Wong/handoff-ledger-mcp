"""Version-bound task findings. Never store the document, search query or private agent context."""

import hashlib
import hmac
import json
import re

from .context_routes import ContextRouteError, plan_context
from .pool_import import _sensitive_labels

DEFAULT_WINDOW = 600
MAX_WINDOW = 1200


def check_excerpt_sha256(value):
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise ContextRouteError("excerpt digest must be 64 lowercase hex characters")
    return value


def excerpt_digest(
    *,
    task_id,
    task_body,
    source,
    source_sha256,
    brief_sha256,
    mode,
    start,
    end,
    query,
    size,
    text,
):
    """Bind an excerpt digest to task scope, source/brief versions, exact range, and content."""
    payload = [
        "handoff-ledger-excerpt-v1",
        task_id,
        _key(task_body),
        source,
        source_sha256,
        brief_sha256,
        mode,
        start,
        end,
        query,
        size,
        text,
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def matches_excerpt(held_sha256, current_sha256):
    return bool(held_sha256 and current_sha256 and hmac.compare_digest(held_sha256, current_sha256))


def serialized_bytes(payload):
    """Exact UTF-8 byte length of compact JSON output including its own returned_bytes field."""
    measured = dict(payload, returned_bytes=0)
    for _ in range(3):
        size = len(
            json.dumps(measured, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        if measured["returned_bytes"] == size:
            return size
        measured["returned_bytes"] = size
    return measured["returned_bytes"]


def window(text, cursor=0, query="", size=DEFAULT_WINDOW):
    if type(size) is not int or type(cursor) is not int:
        raise ValueError("size and cursor must be integers")
    if not 1 <= size <= MAX_WINDOW or not 0 <= cursor <= len(text):
        raise ValueError("cursor outside source or size outside 1..1200")
    if not isinstance(query, str) or len(query) > min(size, 160):
        raise ValueError("query must be at most 160 characters and fit the window")
    match = re.compile(re.escape(query), re.IGNORECASE).search(text, cursor) if query else None
    if query and not match:
        return dict(found=False, text="", next=None)
    start = max(0, match.start() - (size - min(size, len(query))) // 2) if match else cursor
    end = min(len(text), start + size)
    # Cursor counts Unicode code points, lines are one-based.
    return dict(
        found=True,
        text=text[start:end],
        start=start,
        end=end,
        line=1 + text.count("\n", 0, start),
        last_line=1 + text.count("\n", 0, max(start, end - 1)),
        previous=max(0, start - size) if start else None,
        next=end if end < len(text) else None,
        next_match=match.end() if match and match.end() < len(text) else None,
    )


def _key(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def _available(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_windows'"
    ).fetchone()


def remember_window(db, task, read_id, reader, result):
    db.execute("""CREATE TABLE IF NOT EXISTS task_windows(
        read_id TEXT PRIMARY KEY, task TEXT, revision TEXT, owner TEXT, author TEXT,
        start INTEGER, end INTEGER, line INTEGER, last_line INTEGER, finding TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS windows_by_task ON task_windows(task)")
    db.execute(
        "INSERT INTO task_windows VALUES(?,?,?,?,?,?,?,?,?,NULL)",
        (
            read_id,
            task["id"],
            _key(task["body"]),
            _key(reader),
            reader,
            result["start"],
            result["end"],
            result["line"],
            result["last_line"],
        ),
    )
    db.execute(
        "DELETE FROM task_windows WHERE task=? AND rowid <= "
        "(SELECT rowid FROM task_windows WHERE task=? ORDER BY rowid DESC LIMIT 1 OFFSET 32)",
        (task["id"], task["id"]),
    )


def _live(db, item, plan, read_id=None):
    if not _available(db):
        return
    current = db.execute("SELECT state,body FROM tasks WHERE id=?", (item["id"],)).fetchone()
    if (
        not current
        or current["state"] not in ("queued", "running", "review", "blocked")
        or json.loads(current["body"]) != item["body"]
    ):
        raise ValueError("task changed; request a new plan")
    routed = {s["path"]: s["sha256"] for s in plan["sources"]}
    rows = db.execute(
        """SELECT w.*,r.source,r.sha256 FROM task_windows w JOIN context_reads r
        ON w.read_id=r.id AND w.task=r.task_id WHERE w.task=? AND w.revision=?
        AND r.brief_sha256=? AND (? IS NULL OR w.read_id=?) ORDER BY w.rowid DESC""",
        (item["id"], _key(item["body"]), plan["brief_sha256"], read_id, read_id),
    )
    for row in rows:
        if routed.get(row["source"]) == row["sha256"]:
            yield row


def current_findings(exchange, item, plan):
    """Reuse the existing planner's verification. It has just checked every routed hash."""
    notes = []
    with exchange.connect() as db:
        db.execute("BEGIN")
        for row in _live(db, item, plan):
            if row["finding"]:
                notes.append(
                    {
                        k: row[k]
                        for k in (
                            "read_id",
                            "author",
                            "source",
                            "sha256",
                            "line",
                            "last_line",
                            "start",
                            "end",
                            "finding",
                        )
                    }
                )
                if len(notes) == 3:
                    break
    return notes


def publish(exchange, task_id, read_id, finding, reader):
    if not isinstance(reader, str) or not reader.strip() or not isinstance(read_id, str) or len(read_id) != 32:
        raise ValueError("a bound agent and its own window receipt are required")
    if not isinstance(finding, str) or len(finding) > 240 or _sensitive_labels(finding):
        raise ValueError("use at most 240 non-sensitive characters")
    if finding and not finding.strip():
        raise ValueError("only an empty string retracts a finding")
    finding = finding.strip()
    item, task_text = exchange._context_task(task_id)
    plan = plan_context(str(exchange.project), task_text) if finding else None
    with exchange.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if finding:
            if db.execute(
                "SELECT 1 FROM tasks WHERE claim IS NOT NULL AND instr(?, claim) > 0 LIMIT 1",
                (finding,),
            ).fetchone():
                raise ValueError("remove the claim credential from the finding")
            row = next(_live(db, item, plan, read_id), None)
            if row is None or row["owner"] != _key(reader):
                raise ValueError("receipt owner or source version changed")
        if (
            not _available(db)
            or db.execute(
                "UPDATE task_windows SET finding=? WHERE task=? AND read_id=? AND owner=?",
                (finding or None, task_id, read_id, _key(reader)),
            ).rowcount
            != 1
        ):
            raise ValueError("cannot update this window receipt")
    return dict(read_id=read_id, shared=bool(finding))
