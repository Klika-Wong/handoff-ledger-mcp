"""Bounded, deterministic project recall. No private notes or archive blocks."""
from collections import Counter, defaultdict
import re

from .memory_flow import memory_topic as _topic
from .memory_import import clip_entries


def _terms(text):
    words = set(re.findall(r"[a-z0-9]{2,}", text.casefold()))
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(run[i:i+2] for i in range(len(run) - 1))
    return words


def _groups(rows, *, separate_scopes=False):
    topics = defaultdict(set)
    seen = set()
    unique = []
    for row in rows:
        topic = _topic(row["title"])
        if separate_scopes:
            topic = (row["scope"], topic)
        key = (topic, row["body"], row["kind"])
        topics[key[0]].add(key[1])
        if key not in seen:
            unique.append(row)
            seen.add(key)
    return unique, {topic for topic, variants in topics.items() if topic and len(variants) > 1}


def proposal_hints(memory, title, body, kind, scope="project"):
    """Advisory only. Never mutate or silently overwrite a co-worker's proposal."""
    _, rows = memory.indexed_entries()
    same = [r for r in rows if r["scope"] == scope and r["stage"] in ("candidate", "active")
            and not (r["stage"] == "candidate" and r["pool_source"])
            and _topic(r["title"]) == _topic(title)]
    return dict(duplicates=[r["id"] for r in same if r["body"] == body and r["kind"] == kind][:5],
                possible_conflicts=[r["id"] for r in same if r["body"] != body][:5])


def active_rows(memory, task_id=None, *, rows=None):
    scopes = {"project"} if task_id is None else {"project", "task:" + task_id}
    if rows is None:
        _, rows = memory.indexed_entries(scopes=scopes, active_only=True)
    return sorted((r for r in rows if r["scope"] in scopes and r["stage"] == "active"),
                  key=lambda r: (r["pinned"], r["seq"]), reverse=True)


def recall(memory, budget, question="", task_id=None, *, snapshot=None):
    """Use one consistent projection. Keep legacy pins and bound every extra section."""
    rows = (active_rows(memory, task_id, rows=snapshot)
            if snapshot is not None or any(memory.events_dir.glob("*.jsonl")) else [])
    # Board preferences marked local-only must not appear in automatic model context.
    rows = [r for r in rows if not r.get("payload", {}).get("operator_note")
            or r["payload"].get("use_for_code") is True]
    unique, conflicts = _groups(rows)
    terms = _terms(question[:4096])

    def score(row):
        title = _terms(row["title"])
        return 3 * len(title & terms) + len(_terms(row["body"][:4096]) & terms) if terms else 0

    rules = [r for r in unique if r["kind"] in ("decision", "agreement")]
    pins = [r for r in unique if r["pinned"]][:5] if budget else []
    pin_ids = {r["id"] for r in pins}
    relevant = [(score(r), r) for r in unique
                if r["id"] not in pin_ids and r["kind"] not in ("decision", "agreement")]
    related = [r for weight, r in sorted(relevant, key=lambda pair: -pair[0]) if weight]
    selected_rules = sorted(rules, key=score, reverse=True)[:5]
    # Allocate bodies in priority order. A pin that is also a decision is
    # represented in both sections but consumes its body budget just once.
    by_id = {}
    for group in (selected_rules, pins, related[:3] if budget else []):
        fresh = [r for r in group if r["id"] not in by_id]
        for row, item in zip(fresh, clip_entries(fresh, budget)):
            if row["scope"].startswith("task:"):
                item.update(task_id=task_id, seq=row["seq"])
            if _topic(row["title"]) in conflicts:
                item["possible_conflict"] = True
            by_id[row["id"]] = item
            budget -= len(item["body"])
    decisions = [dict(by_id[r["id"]], body="", see_pin=True) if r["id"] in pin_ids
                 else by_id[r["id"]] for r in selected_rules]
    return dict(
        pinned_memory=[by_id[p["id"]] for p in pins],
        decisions=decisions,
        decisions_omitted=max(0, len(rules) - len(decisions)),
        related_memory=[by_id[r["id"]] for r in related[:3] if r["id"] in by_id],
        conflict_topics=len(conflicts),
    )


def report(memory, exchange):
    stats, rows = memory.indexed_entries()
    active = [r for r in rows if r["stage"] == "active" and r["scope"] == "project"]
    unique, conflicts = _groups(active)
    return dict(stages=stats["counts"], active_by_kind=dict(Counter(r["kind"] for r in active)),
                duplicate_entries=len(active) - len(unique), possible_conflict_topics=len(conflicts),
                review_ids=[r["id"] for r in active if _topic(r["title"]) in conflicts][:20],
                pool_entries=sum(bool(r["pool_source"]) for r in active),
                reads=exchange.read_stats())
