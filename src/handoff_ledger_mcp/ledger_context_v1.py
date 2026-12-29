"""Shared context rules v1. MIT, 2026 Gambler134201 and Klika-Wong.

Canonical source in Handoff Ledger. No storage, host configuration or dependencies.
"""
import json
import re

VERSION = "1.0.0"


def selection(candidates):
    """Only a single eligible task permits implicit selection."""
    return "empty" if not candidates else "unique" if len(candidates) == 1 else "choose"


def memory_budget(body, question="", usage=None, remaining_chars=None):
    if remaining_chars is not None and (type(remaining_chars) is not int or remaining_chars < 0):
        raise ValueError("剩余可用字符须为非负整数")
    used, size = (usage or {}).get("used"), (usage or {}).get("size")
    pressure = type(used) is int and type(size) is int and size > 0 and used * 5 >= size * 4
    length = len(question) + len(body.get("goal") or "")
    count = len(body.get("files") or []) + len(body.get("acceptance") or [])
    if pressure or length > 4000:
        budget = 240
    elif count >= 6 or length >= 600:
        budget = 1200
    elif count >= 3 or length >= 100:
        budget = 600
    else:
        budget = 240
    return budget if remaining_chars is None else min(budget, remaining_chars // 4)


# Keep whole lines and their relative order. When salient lines cannot fit,
# prefer the original over a potentially misleading partial constraint.
IMPORTANT = re.compile(
    r"目标|决定|决策|证据|验收|风险|阻塞|待办|下一步|不得|不要|禁止|务必|必须|不能|请勿|仅限|失败|未完成|"
    r"\b(goal|decision|evidence|acceptance|risk|block|blocked|blocker|next|todo|must|never|not|failed)\b", re.I)


def compact_handoff(record, task, limit=600, *, reader="workbench_task_handoff", options=""):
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
                full=f"{reader}(task_id={json.dumps(task)}{options})")
