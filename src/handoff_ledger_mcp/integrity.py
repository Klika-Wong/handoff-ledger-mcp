"""Task-local memory references and conservative checkpoint reconciliation."""
from __future__ import annotations

from contextlib import contextmanager
import re

from . import checkpoints
from .memory_flow import MemoryFlow
from .paths import safe_subdir

_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,95}")


def task_scope(task_id):
    if not isinstance(task_id, str) or not task_id.strip() or task_id != task_id.strip() or len(task_id) > 64:
        raise ValueError("expected task_id of 1..64 characters")
    return "task:" + task_id


def identifiers(values, body):
    """Only explicitly declared identifiers, never infer facts from free prose."""
    if not isinstance(values, list) or len(values) > 32:
        raise ValueError("provide at most 32 identifiers")
    for value in values:
        if not isinstance(value, str) or not _CODE.fullmatch(value) or value not in body:
            raise ValueError("identifiers must be 8..96 character codes copied from the memory body")
    return sorted(set(values))


@contextmanager
def snapshot(exchange, writing, refs, *, include_pins=False):
    # Keep the memory writer lock until the checkpoint transaction commits.
    # A project without any memory does not need a new store for a plain handoff.
    if not writing:
        yield []
        return
    root = safe_subdir(exchange.project, exchange.memory_dir_name)
    if not refs and not (root / "events").is_dir():
        yield []
        return
    memory = MemoryFlow(str(exchange.project), memory_dir=exchange.memory_dir_name)
    with memory.locked_entries(include_pins=include_pins) as rows:
        yield rows


def validate_sources(task_id, rows, texts, refs):
    """Check declared quotations and detect foreign identifiers even without refs."""
    scope = task_scope(task_id)
    if refs is None:
        refs = []
    if not isinstance(refs, list) or len(refs) > 32:
        raise ValueError("provide at most 32 memory_refs")
    relevant = {}
    foreign = set()
    own = set()
    for row in rows:
        if not row["scope"].startswith("task:") or row["stage"] not in ("active", "candidate"):
            continue
        codes = identifiers(row["payload"].get("identifiers", []), row["body"])
        if row["scope"] == scope:
            relevant[row["id"]] = row
            own.update(codes)
        else:
            foreign.update(codes)
    text = "\n".join(texts)
    if any(code in text and re.search(r"(?<![a-zA-Z0-9])" + re.escape(code) + r"(?![a-zA-Z0-9])", text)
           for code in foreign - own):
        raise ValueError("foreign task identifier; re-read scoped memory for this task")
    for ref in refs:
        if not isinstance(ref, dict) or set(ref) != {"entry_id", "seq", "quote"}:
            raise ValueError("each memory reference requires entry_id, seq and quote")
        key, seq, quote = ref["entry_id"], ref["seq"], ref["quote"]
        source = relevant.get(key) if isinstance(key, str) else None
        if not source or type(seq) is not int or source["seq"] != seq:
            raise ValueError("unknown, stale or out-of-task memory source")
        if (not isinstance(quote, str) or not quote.strip() or len(quote) > 500
                or quote not in source["body"] or not any(quote in t for t in texts)):
            raise ValueError("memory quote must match both the source body and the handoff")
    return refs


def previous(db, task_id, revision):
    row = db.execute(
        "SELECT summary, receipt FROM handoff_history WHERE task_id=? AND revision=?",
        (task_id, revision),
    ).fetchone()
    if not row:
        raise ValueError("unknown handoff revision")
    return row["summary"], checkpoints.metadata(row["receipt"])


def append_delta(db, task_id, row, revision, summary, progress):
    """Rebase an explicit addition. Never treat a replacement as a delta."""
    if not row or not 0 < revision <= row["revision"]:
        raise ValueError("append requires an existing base revision")
    _, base = previous(db, task_id, revision)
    current = checkpoints.metadata(row["receipt"])
    merged = dict(current.get("progress", {}))
    if revision < row["revision"]:
        intervening = db.execute(
            "SELECT receipt FROM handoff_history WHERE task_id=? AND revision>? AND revision<=?",
            (task_id, revision, row["revision"]),
        )
        for change in intervening:
            if "restored_from" in checkpoints.metadata(change["receipt"]):
                raise ValueError("handoff restored; read the current checkpoint before appending")
        if current.get("direction_revision") != base.get("direction_revision"):
            raise ValueError("direction changed; read the current checkpoint before appending")
    for key, value in progress.items():
        existing = merged.get(key)
        if existing == value:
            continue
        if key in ("done", "attempts") and existing:
            merged[key] = existing + "\n" + value
        elif existing != base.get("progress", {}).get(key):
            raise ValueError("concurrent progress edit: " + key + "; reconcile explicitly")
        else:
            merged[key] = value
    if "\n" + summary + "\n" in "\n" + row["summary"] + "\n":
        raise ValueError("duplicate addition; read the current checkpoint")
    return row["summary"] + "\n" + summary, merged, current.get("memory_refs", [])


def provenance(meta):
    return {k: meta[k] for k in ("restored_from", "appended_from", "memory_refs") if k in meta}
