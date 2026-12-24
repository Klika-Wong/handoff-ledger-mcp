"""Bounded, opt-in shared context. Never open client stores, files or chat archives."""
from __future__ import annotations

import hashlib
import json
import re

from . import checkpoints
from .integrity import task_scope
from .memory_flow import MemoryFlow
from .memory_import import clip_entries
from .paths import safe_subdir


def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def digest(data):
    return hashlib.sha256(encoded(data).encode()).hexdigest()


def memory_block(rows, topic, mode):
    if mode == "head":
        return {}
    scope = task_scope(topic)
    active = [r for r in rows if r["stage"] == "active" and not r["needs_review_reason"]]
    pins = [r for r in active if mode == "shared" and r["scope"] == "project" and r["pinned"]]
    pins.sort(key=lambda r: -r["seq"])
    selected = [r for r in active if r["scope"] == scope]
    selected.sort(key=lambda r: (not r["pinned"], r["kind"] not in ("decision", "agreement", "risk"),
                                 -r["seq"]))
    items = []
    remaining = 80000
    for row in selected:
        item = {k: row[k] for k in ("id", "seq", "kind", "title", "body")}
        size = len(encoded(item))
        if remaining >= size and len(items) < 200:
            items.append(item)
            remaining -= size
    return dict(memory=items, omitted_memory=len(selected) - len(items),
                project=clip_entries(pins, 1200), project_sources=len(pins))


def context(ex, topic, revision, mode):
    if mode == "head":
        return {}
    root = safe_subdir(ex.project, ex.memory_dir_name)
    rows = []
    if (root / "events").is_dir():
        store = MemoryFlow(ex.project, memory_dir=ex.memory_dir_name)
        with store.locked_entries(include_pins=True) as rows:
            block = memory_block(rows, topic, mode)
    else:
        block = memory_block([], topic, mode)
    history = []
    remaining = 20000
    with ex.connect() as db:
        count = db.execute("SELECT count(*) FROM handoff_history WHERE task_id=? AND revision<?",
                           (topic, revision)).fetchone()[0]
        for row in db.execute("""SELECT revision,author,summary,receipt FROM handoff_history
                WHERE task_id=? AND revision<? ORDER BY revision DESC LIMIT 100""", (topic, revision)):
            meta = checkpoints.metadata(row["receipt"])
            item = dict(revision=row["revision"], author=row["author"], summary=row["summary"],
                        progress=meta.get("progress", {}))
            if len(encoded(item)) > remaining:
                item = compact_handoff(item, topic)
            size = len(encoded(item))
            if size <= remaining:
                history.append(item)
                remaining -= size
    return dict(history=list(reversed(history)), omitted_history=count-len(history), **block)


# Adapted from the workbench context_policy.py (MIT).
# Keep whole lines and their relative order. When salient lines cannot fit,
# prefer the original over a potentially misleading partial constraint.
IMPORTANT = re.compile(
    r"目标|决定|决策|证据|验收|风险|阻塞|待办|下一步|不得|不要|禁止|务必|必须|不能|请勿|仅限|失败|未完成|"
    r"\b(goal|decision|evidence|acceptance|risk|block|blocked|blocker|next|todo|must|never|not|failed)\b", re.I)


def compact_handoff(record, task, limit=600):
    text = record.get("summary", "")
    if len(text) <= limit:
        return record
    lines = text.strip().splitlines()
    if len(lines) == 1:
        lines = re.split(r"(?<=[。！？])|(?<=[.!?])\s+", text.strip())
    selected = {i for i, line in enumerate(lines) if IMPORTANT.search(line)}
    selected.update((0, len(lines)-1))
    # A section heading on its own needs its contents as well.
    for i in sorted(selected):
        if lines[i].rstrip().endswith((":", "：")):
            return record
    def excerpt(indices):
        parts = []
        last = -1
        for i in sorted(indices):
            if i > last + 1:
                parts.append("…")
            parts.append(lines[i])
            last = i
        return "\n".join(parts)
    # Keep neighboring qualifications where possible. For a long unstructured
    # passage, the beginning and end alone are insufficient evidence.
    if not any(IMPORTANT.search(lines[i]) for i in selected):
        return record
    nearby = selected | {i+d for i in selected for d in (-1,1) if 0 <= i+d < len(lines)}
    short = excerpt(nearby)
    if len(short) > limit:
        short = excerpt(selected)
    if len(short) > limit or len(short) + 140 >= len(text):
        return record
    return dict(record, summary=short, truncated=True, original_chars=len(text),
                full=f"task_handoff(task_id={json.dumps(task)})")
