"""Independent catch-up for clients with different reading positions."""
from __future__ import annotations

from . import checkpoints
from .integrity import provenance, task_scope


def changes(exchange, task_id, revision, since_revision):
    if type(since_revision) is not int or not 0 <= since_revision <= revision:
        raise ValueError("since_revision must be between zero and the current task revision")
    with exchange.connect() as db:
        rows = db.execute(
            "SELECT revision, author, summary, receipt FROM handoff_history "
            "WHERE task_id=? AND revision>? AND revision<=? ORDER BY revision LIMIT 4",
            (task_id, since_revision, revision),
        ).fetchall()
    items = []
    position = since_revision
    gaps = []
    for row in rows[:3]:
        meta = checkpoints.metadata(row["receipt"])
        if row["revision"] > position + 1:
            gaps.append([position + 1, row["revision"] - 1])
        position = row["revision"]
        items.append(dict(revision=position, author=row["author"], saved_at=meta.get("saved_at"),
                          summary=row["summary"], progress=meta.get("progress", {}),
                          **provenance(meta)))
    return dict(items=items, next_revision=position, has_more=len(rows) > 3, unavailable=gaps)


def memory_changes(memory, task_id, after_seq, *, snapshot=None):
    """Latest entry per ID, including discarded items. Not an approval feed."""
    if type(after_seq) is not int or after_seq < 0:
        raise ValueError("after_seq must be non-negative")
    scope = task_scope(task_id)
    rows = memory.indexed_entries(scopes=(scope,))[1] if snapshot is None else snapshot
    rows = sorted((r for r in rows if r["scope"] == scope and r["seq"] > after_seq
                   and (not r.get("payload", {}).get("operator_note") or r["payload"].get("use_for_code") is True)),
                  key=lambda r: r["seq"])
    items = []
    remaining = 12000
    for row in rows[:20]:
        if not remaining:
            break
        body = row["body"][:remaining]
        items.append(dict(entry_id=row["id"], seq=row["seq"], stage=row["stage"],
                          actor=row["actor"], kind=row["kind"], title=row["title"][:200],
                          body=body, truncated=body != row["body"] or len(row["title"]) > 200))
        remaining -= len(body)
    return dict(items=items, next_seq=items[-1]["seq"] if items else after_seq,
                has_more=len(rows) > len(items), full_record_tool="memory_search")
