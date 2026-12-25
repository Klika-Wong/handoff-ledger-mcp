"""Version-bound task findings. Never store the document, search query or private agent context."""

import hashlib
import hmac
import json
import os
import re

from . import directions
from .context_routes import ContextRouteError, plan_context
from .pool_import import _sensitive_labels

DEFAULT_WINDOW = 600
MAX_WINDOW = 1200
MAX_SUPPORTING_READS = 3
MAX_LIVE_FINDINGS = 3
MAX_RECHECK_FINDINGS = 6
VERIFICATION_STATUS_CLAIM = "agent_claim"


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


def _meta_available(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_finding_meta'"
    ).fetchone()


def _ensure_meta(db):
    db.execute("""CREATE TABLE IF NOT EXISTS task_finding_meta(
        read_id TEXT PRIMARY KEY,
        task TEXT NOT NULL,
        applicable_revision TEXT NOT NULL,
        supporting_read_ids TEXT NOT NULL DEFAULT '[]'
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS finding_meta_by_task ON task_finding_meta(task)")


def _applicable_revision(item):
    if item.get("kind") == "directed":
        return f"direction:{item['direction_revision']}"
    return _key(item["body"])


def _verify_item_in_db(db, item):
    if item.get("kind") == "directed":
        direction = directions.read(db, item["id"])
        if not direction or {"kind": "directed", "scope": direction["scope"]} != item["body"]:
            raise ValueError("task changed; request a new plan")
        return
    current = db.execute("SELECT state,body FROM tasks WHERE id=?", (item["id"],)).fetchone()
    if (
        not current
        or current["state"] not in ("queued", "running", "review", "blocked")
        or json.loads(current["body"]) != item["body"]
    ):
        raise ValueError("task changed; request a new plan")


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
    if _meta_available(db):
        db.execute(
            "DELETE FROM task_finding_meta WHERE task=? AND read_id NOT IN "
            "(SELECT read_id FROM task_windows WHERE task=?)",
            (task["id"], task["id"]),
        )


def _live(db, item, plan, read_id=None):
    if not _available(db):
        return
    _verify_item_in_db(db, item)
    if not plan["available"]:
        return
    routed = {s["path"]: s["sha256"] for s in plan["sources"]}
    rows = db.execute(
        """SELECT w.*,r.source,r.sha256,r.brief_sha256 FROM task_windows w JOIN context_reads r
        ON w.read_id=r.id AND w.task=r.task_id WHERE w.task=? AND w.revision=?
        AND r.brief_sha256=? AND (? IS NULL OR w.read_id=?) ORDER BY w.rowid DESC""",
        (item["id"], _key(item["body"]), plan["brief_sha256"], read_id, read_id),
    )
    for row in rows:
        if routed.get(row["source"]) == row["sha256"]:
            yield row


def _source_ref(row):
    return {
        k: row[k]
        for k in ("read_id", "source", "sha256", "line", "last_line", "start", "end")
    }


def _check_source_absent(project, rel):
    try:
        return not os.path.lexists(project / rel)
    except OSError:
        return False


def inspect_findings(exchange, item, plan):
    """Return (valid_findings, recheck_findings) for the current task or directed topic.

    A matching file hash establishes source freshness only, never peer review,
    independent verification, or operator approval.
    """
    valid = []
    recheck = []
    current_rev_key = _key(item["body"])
    current_applicable = _applicable_revision(item)
    routed = {s["path"]: s["sha256"] for s in plan["sources"]} if plan["available"] else {}
    with exchange.connect() as db:
        db.execute("BEGIN")
        if not _available(db):
            return valid, recheck
        _verify_item_in_db(db, item)
        has_meta = bool(_meta_available(db))
        all_rows = list(
            db.execute(
                """SELECT w.*,r.source,r.sha256,r.brief_sha256 FROM task_windows w
                JOIN context_reads r ON w.read_id=r.id AND w.task=r.task_id
                WHERE w.task=? ORDER BY w.rowid DESC""",
                (item["id"],),
            )
        )
        by_read_id = {row["read_id"]: row for row in all_rows}
        meta_by_id = {}
        if has_meta:
            for mrow in db.execute(
                "SELECT read_id, applicable_revision, supporting_read_ids "
                "FROM task_finding_meta WHERE task=?",
                (item["id"],),
            ):
                meta_by_id[mrow["read_id"]] = (
                    mrow["applicable_revision"],
                    json.loads(mrow["supporting_read_ids"]),
                )
        for row in all_rows:
            if not row["finding"]:
                continue
            meta_applicable, extra_ids = meta_by_id.get(row["read_id"], (row["revision"], []))
            deps = [row]
            missing_receipt = False
            for sup_id in extra_ids:
                sup = by_read_id.get(sup_id)
                if sup is None:
                    missing_receipt = True
                else:
                    deps.append(sup)

            reason = None
            changed_sources = []
            missing_sources = []
            unavailable_sources = []

            if row["revision"] != current_rev_key:
                reason = (
                    "direction_changed"
                    if item.get("kind") == "directed"
                    else "task_scope_changed"
                )
            elif not plan["available"]:
                reason = "brief_unavailable"
            elif any(dep["brief_sha256"] != plan["brief_sha256"] for dep in deps):
                reason = "brief_changed"
            elif missing_receipt:
                reason = "supporting_receipt_missing"
            else:
                for dep in deps:
                    src = dep["source"]
                    if src in routed:
                        if routed[src] != dep["sha256"] and src not in changed_sources:
                            changed_sources.append(src)
                    else:
                        if _check_source_absent(exchange.project, src):
                            if src not in missing_sources:
                                missing_sources.append(src)
                        elif src not in unavailable_sources:
                            unavailable_sources.append(src)
                if missing_sources:
                    reason = "source_missing"
                elif changed_sources:
                    reason = "source_changed"
                elif unavailable_sources:
                    reason = "source_unavailable"

            is_valid = reason is None
            entry = {
                "read_id": row["read_id"],
                "author": row["author"],
                "source": row["source"],
                "sha256": row["sha256"],
                "line": row["line"],
                "last_line": row["last_line"],
                "start": row["start"],
                "end": row["end"],
                "finding": row["finding"],
                "sources": [_source_ref(dep) for dep in deps],
                "applicable_revision": meta_applicable,
                "status": "valid" if is_valid else "recheck",
                "freshness": "source_unchanged" if is_valid else "stale",
                "verification_status": VERIFICATION_STATUS_CLAIM,
            }
            if is_valid:
                if len(valid) < MAX_LIVE_FINDINGS:
                    valid.append(entry)
            else:
                entry["recheck_reason"] = reason
                if row["revision"] != current_rev_key:
                    entry["current_revision"] = current_applicable
                if row["source"] in routed and routed[row["source"]] != row["sha256"]:
                    entry["current_sha256"] = routed[row["source"]]
                if changed_sources:
                    entry["changed_sources"] = changed_sources
                if missing_sources:
                    entry["missing_sources"] = missing_sources
                if unavailable_sources:
                    entry["unavailable_sources"] = unavailable_sources
                if len(recheck) < MAX_RECHECK_FINDINGS:
                    recheck.append(entry)
    return valid, recheck


def current_findings(exchange, item, plan):
    """Reuse the existing planner's verification. Returns only currently valid findings."""
    valid, _ = inspect_findings(exchange, item, plan)
    return valid


def _check_supporting_ids(read_id, supporting_read_ids, finding):
    if supporting_read_ids is None:
        return []
    if not isinstance(supporting_read_ids, list):
        raise ValueError("supporting_read_ids must be a list of window receipt IDs")
    if not finding and supporting_read_ids:
        raise ValueError("cannot attach supporting receipts when retracting")
    if len(supporting_read_ids) > MAX_SUPPORTING_READS:
        raise ValueError(f"at most {MAX_SUPPORTING_READS} supporting receipts per finding")
    seen = {read_id}
    cleaned = []
    for sup_id in supporting_read_ids:
        if not isinstance(sup_id, str) or len(sup_id) != 32 or sup_id in seen:
            raise ValueError("supporting_read_ids must contain distinct valid receipt IDs")
        seen.add(sup_id)
        cleaned.append(sup_id)
    return cleaned


def publish(exchange, task_id, read_id, finding, reader, supporting_read_ids=None):
    if not isinstance(reader, str) or not reader.strip() or not isinstance(read_id, str) or len(read_id) != 32:
        raise ValueError("a bound agent and its own window receipt are required")
    if not isinstance(finding, str) or len(finding) > 240 or _sensitive_labels(finding):
        raise ValueError("use at most 240 non-sensitive characters")
    if finding and not finding.strip():
        raise ValueError("only an empty string retracts a finding")
    finding = finding.strip()
    extra_ids = _check_supporting_ids(read_id, supporting_read_ids, finding)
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
            for sup_id in extra_ids:
                sup = next(_live(db, item, plan, sup_id), None)
                if sup is None or sup["owner"] != _key(reader):
                    raise ValueError("supporting receipt owner or source version changed")
        if (
            not _available(db)
            or db.execute(
                "UPDATE task_windows SET finding=? WHERE task=? AND read_id=? AND owner=?",
                (finding or None, task_id, read_id, _key(reader)),
            ).rowcount
            != 1
        ):
            raise ValueError("cannot update this window receipt")
        if finding:
            _ensure_meta(db)
            db.execute(
                "INSERT OR REPLACE INTO task_finding_meta VALUES(?,?,?,?)",
                (read_id, task_id, _applicable_revision(item), json.dumps(extra_ids)),
            )
        elif _meta_available(db):
            db.execute(
                "DELETE FROM task_finding_meta WHERE task=? AND read_id=?",
                (task_id, read_id),
            )
    return dict(
        read_id=read_id,
        shared=bool(finding),
        supporting_read_ids=extra_ids,
        verification_status=VERIFICATION_STATUS_CLAIM,
    )
