"""Bounded, opt-in shared context with traceable on-demand retrieval for omitted items.

Never open client private stores, files or chat archives. Every read enforces
the active task scope, operator context mode, revision freshness and total
input character limit.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
import hashlib
import json
import re
from threading import Lock

from . import checkpoints
from .integrity import task_scope
from .memory_flow import MemoryFlow
from .memory_import import clip_entries
from .paths import safe_subdir

TASK_MEMORY_CHAR_LIMIT = 80000
TASK_MEMORY_ITEM_LIMIT = 200
PROJECT_PIN_CHAR_LIMIT = 1200
PROJECT_PIN_ITEM_LIMIT = 5
HISTORY_CHAR_LIMIT = 20000
HISTORY_ITEM_LIMIT = 100
MAX_OMITTED_REFS = 100
DEFAULT_READ_SIZE = 1200
MAX_READ_SIZE = 4000
MAX_TOTAL_INPUT_CHARS = 150000
HISTORY_KEYS = frozenset({
    "history", "omitted_history", "omitted_history_refs", "omitted_history_refs_truncated",
})
_VALID_MODES = frozenset({"head", "task", "shared"})
_HISTORY_REF_RE = re.compile(r"\Ahistory:([1-9][0-9]*)\Z")


def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def digest(data):
    return hashlib.sha256(encoded(data).encode()).hexdigest()


def _memory_ref(row, scope: str, reason: str, *, source_type: str = "task_memory", prefix: str = "memory") -> dict:
    return {
        "ref": f"{prefix}:{row['id']}",
        "source_type": source_type,
        "scope": scope,
        "entry_id": row["id"],
        "seq": row["seq"],
        "kind": row["kind"],
        "title": row["title"][:100],
        "chars": len(row["body"]),
        "reason": reason,
    }


def _history_record(row) -> dict:
    """The same public historical fields used in automatic packets and reads."""
    return dict(revision=row["revision"], author=row["author"], summary=row["summary"],
                progress=checkpoints.metadata(row["receipt"]).get("progress", {}))


def _history_ref(row, scope: str, reason: str) -> dict:
    return {
        "ref": f"history:{row['revision']}",
        "source_type": "history",
        "scope": scope,
        "revision": row["revision"],
        "author": row["author"],
        "chars": len(encoded(_history_record(row))),
        "text_format": "handoff_json",
        "reason": reason,
    }


def memory_block(rows, topic, mode):
    if mode not in _VALID_MODES:
        raise ValueError("context mode must be head, task or shared")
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
    omitted_memory_refs = []
    remaining = TASK_MEMORY_CHAR_LIMIT
    for row in selected:
        item = {k: row[k] for k in ("id", "seq", "kind", "title", "body")}
        size = len(encoded(item))
        if remaining >= size and len(items) < TASK_MEMORY_ITEM_LIMIT:
            items.append(item)
            remaining -= size
        elif len(omitted_memory_refs) < MAX_OMITTED_REFS:
            if len(items) >= TASK_MEMORY_ITEM_LIMIT:
                reason = "exceeds_memory_item_limit"
            elif size > TASK_MEMORY_CHAR_LIMIT:
                reason = "oversized_single_entry"
            else:
                reason = "exceeds_memory_budget"
            omitted_memory_refs.append(_memory_ref(row, scope, reason))

    clipped_pins = clip_entries(pins, PROJECT_PIN_CHAR_LIMIT, limit=PROJECT_PIN_ITEM_LIMIT)
    omitted_project_refs = []
    omitted_project_count = 0
    if mode == "shared" and pins:
        by_id = {item["id"]: item for item in clipped_pins}
        alias_ids = {aid for item in clipped_pins for aid in item.get("also_ids", ())}
        for row in pins:
            kept = by_id.get(row["id"])
            if kept is not None and kept.get("truncated"):
                reason = "truncated_project_pin"
            elif kept is None and row["id"] not in alias_ids:
                reason = "exceeds_project_pin_limit"
            else:
                continue
            omitted_project_count += 1
            if len(omitted_project_refs) < MAX_OMITTED_REFS:
                omitted_project_refs.append(
                    _memory_ref(row, "project", reason,
                                source_type="project_pin", prefix="pin")
                )

    return dict(
        memory=items,
        omitted_memory=len(selected) - len(items),
        omitted_memory_refs=omitted_memory_refs,
        omitted_memory_refs_truncated=len(selected) - len(items) - len(omitted_memory_refs),
        project=clipped_pins,
        project_sources=len(pins),
        omitted_project_refs=omitted_project_refs,
        omitted_project_refs_truncated=omitted_project_count - len(omitted_project_refs),
    )


def _load_memory_rows(ex, *, all_entries: bool = False, topic=None, shared=True) -> list[dict]:
    root = safe_subdir(ex.project, ex.memory_dir_name)
    if not (root / "events").is_dir():
        return []
    store = MemoryFlow(ex.project, memory_dir=ex.memory_dir_name)
    if all_entries:
        _, rows = store.indexed_entries()
        return list(rows)
    with store.locked_entries(include_pins=shared, scope=task_scope(topic)) as rows:
        return rows


def context(ex, topic, revision, mode):
    if mode not in _VALID_MODES:
        raise ValueError("context mode must be head, task or shared")
    if mode == "head":
        return {}
    scope = task_scope(topic)
    rows = _load_memory_rows(ex, topic=topic, shared=mode == "shared")
    block = memory_block(rows, topic, mode)
    history = []
    omitted_history_refs = []
    remaining = HISTORY_CHAR_LIMIT
    with ex.connect() as db:
        count = db.execute("SELECT count(*) FROM handoff_history WHERE task_id=? AND revision<?",
                           (topic, revision)).fetchone()[0]
        recent_rows = list(db.execute("""SELECT revision,author,summary,receipt FROM handoff_history
                WHERE task_id=? AND revision<? ORDER BY revision DESC LIMIT ?""",
                (topic, revision, HISTORY_ITEM_LIMIT)))
        for row in recent_rows:
            original = _history_record(row)
            original_size = len(encoded(original))
            item = compact_handoff(original, topic) if original_size > remaining else original
            size = len(encoded(item))
            if size <= remaining:
                history.append(item)
                remaining -= size
                if item.get("truncated") and len(omitted_history_refs) < MAX_OMITTED_REFS:
                    omitted_history_refs.append(_history_ref(row, scope, "compacted_history"))
            elif len(omitted_history_refs) < MAX_OMITTED_REFS:
                reason = "oversized_single_entry" if original_size > HISTORY_CHAR_LIMIT else "exceeds_history_budget"
                omitted_history_refs.append(_history_ref(row, scope, reason))
        if count > HISTORY_ITEM_LIMIT and len(omitted_history_refs) < MAX_OMITTED_REFS:
            overflow_limit = MAX_OMITTED_REFS - len(omitted_history_refs)
            oldest_seen = recent_rows[-1]["revision"] if recent_rows else revision
            for row in db.execute("""SELECT revision,author,summary,receipt FROM handoff_history
                    WHERE task_id=? AND revision<? ORDER BY revision DESC LIMIT ?""",
                    (topic, oldest_seen, overflow_limit)):
                omitted_history_refs.append(_history_ref(row, scope, "exceeds_history_item_limit"))
    return dict(
        history=list(reversed(history)),
        omitted_history=count - len(history),
        omitted_history_refs=omitted_history_refs,
        omitted_history_refs_truncated=(count - len(history)
                                       + sum(bool(item.get("truncated")) for item in history)
                                       - len(omitted_history_refs)),
        **block,
    )


def _current_revision(ex, topic: str) -> int:
    with ex.connect() as db:
        row = db.execute("SELECT revision FROM task_handoffs WHERE task_id=?", (topic,)).fetchone()
        return int(row["revision"]) if row else 0


def _slice_text(full_text: str, *, cursor: int, size: int, query: str) -> dict:
    total = len(full_text)
    if cursor > total:
        raise ValueError("cursor exceeds source length")
    if query:
        haystack = full_text.casefold()
        needle = query.casefold()
        # Case folding can expand characters (ß -> ss). Public cursors always
        # address the original text, including next_match and subsequent pages.
        offsets = None
        if len(haystack) != total:
            offsets = [0]
            for char in full_text:
                offsets.append(offsets[-1] + len(char.casefold()))
        folded_pos = haystack.find(needle, offsets[cursor] if offsets else cursor)
        if folded_pos == -1:
            return {
                "text": "",
                "start": cursor,
                "end": cursor,
                "total_chars": total,
                "matched": False,
                "has_more": False,
                "next_cursor": None,
                "next_match": None,
            }
        pos = bisect_right(offsets, folded_pos) - 1 if offsets else folded_pos
        match_end = bisect_left(offsets, folded_pos + len(needle)) if offsets else pos + len(needle)
        # Center the bounded slice around the match so middle markers require one small read.
        half = max(0, (size - (match_end - pos)) // 2)
        start = max(cursor, pos - half)
        if start + size > total:
            start = max(cursor, total - size)
        end = min(total, start + size)
        if end < match_end:
            start = pos
            end = min(total, start + size)
        chunk = full_text[start:end]
        next_match = haystack.find(needle, offsets[match_end] if offsets else match_end)
        if next_match != -1 and offsets:
            next_match = bisect_right(offsets, next_match) - 1
        return {
            "text": chunk,
            "start": start,
            "end": end,
            "total_chars": total,
            "matched": True,
            "has_more": end < total,
            "next_cursor": end if end < total else None,
            "next_match": next_match if next_match != -1 else None,
        }
    end = min(total, cursor + size)
    chunk = full_text[cursor:end]
    return {
        "text": chunk,
        "start": cursor,
        "end": end,
        "total_chars": total,
        "matched": None,
        "has_more": end < total,
        "next_cursor": end if end < total else None,
        "next_match": None,
    }


def read_omitted(
    ex,
    topic: str,
    *,
    mode: str,
    expected_revision: int,
    ref: str,
    cursor: int = 0,
    size: int = DEFAULT_READ_SIZE,
    query: str = "",
    expected_seq: int | None = None,
    expected_context_hash: str | None = None,
    remaining_input_chars: int | None = None,
) -> dict:
    """Retrieve one bounded slice of an omitted task memory, project pin, or history item.

    Low-level, single-page primitive for trusted callers. For cumulative accounting
    use OmittedContextReader; model requests go through Listener's bound reader.
    Enforces operator context mode, exact topic scope (no sibling or private-note
    leakage), active/unwithdrawn status, revision and optional context-hash freshness,
    and a strict serialized total-input character ceiling.
    """
    scope = task_scope(topic)
    if mode not in _VALID_MODES:
        raise ValueError("context mode must be head, task or shared")
    if mode == "head":
        raise ValueError("context mode 'head' does not allow omitted context reads")
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("expected_revision must be a non-negative integer")
    if not isinstance(ref, str) or not ref or len(ref) > 200:
        raise ValueError("invalid omitted context reference")
    if type(cursor) is not int or cursor < 0:
        raise ValueError("cursor must be a non-negative integer")
    if type(size) is not int or not 1 <= size <= MAX_READ_SIZE:
        raise ValueError(f"size must be 1..{MAX_READ_SIZE}")
    if not isinstance(query, str) or len(query) > 200:
        raise ValueError("query must be a string up to 200 characters")
    if expected_seq is not None and (type(expected_seq) is not int or expected_seq < 0):
        raise ValueError("expected_seq must be a non-negative integer")
    if remaining_input_chars is None:
        budget = MAX_TOTAL_INPUT_CHARS
    else:
        if type(remaining_input_chars) is not int or not 0 <= remaining_input_chars <= MAX_TOTAL_INPUT_CHARS:
            raise ValueError(f"remaining_input_chars must be 0..{MAX_TOTAL_INPUT_CHARS}")
        budget = remaining_input_chars
    if budget == 0:
        raise ValueError("total input limit exhausted")

    current_rev = _current_revision(ex, topic)
    if current_rev != expected_revision:
        raise ValueError(f"stale task revision: expected {expected_revision}, current is {current_rev}")

    rows: list[dict] | None = None
    if expected_context_hash is not None or ref.startswith(("memory:", "pin:")):
        rows = _load_memory_rows(ex, all_entries=True)
        if expected_context_hash is not None:
            if digest(memory_block(rows, topic, mode)) != expected_context_hash:
                raise ValueError("shared context changed (stale context hash)")

    if ref.startswith("memory:") or ref.startswith("pin:"):
        is_pin = ref.startswith("pin:")
        entry_id = ref.split(":", 1)[1]
        if not entry_id:
            raise ValueError("invalid omitted context reference")
        if is_pin and mode != "shared":
            raise ValueError("project pins require context mode 'shared'")
        matches = [r for r in (rows or []) if r["id"] == entry_id]
        if not matches:
            raise ValueError("omitted entry not found")
        row = matches[0]
        if row["scope"] == "private":
            raise ValueError("private notes cannot be read through shared context")
        if is_pin:
            if row["scope"] != "project":
                raise ValueError("entry outside approved scope")
            if row["stage"] != "active" or row["needs_review_reason"] or not row["pinned"]:
                raise ValueError("project pin withdrawn, unpinned or no longer active")
            source_type = "project_pin"
        else:
            if row["scope"] != scope:
                raise ValueError("entry outside approved scope")
            if row["stage"] != "active" or row["needs_review_reason"]:
                raise ValueError("entry withdrawn or no longer active")
            source_type = "task_memory"
        if expected_seq is not None and row["seq"] != expected_seq:
            raise ValueError(f"stale entry sequence: expected {expected_seq}, current is {row['seq']}")
        full_text = row["body"]
        envelope = {
            "ref": ref,
            "source_type": source_type,
            "topic": topic,
            "scope": row["scope"],
            "mode": mode,
            "task_revision": current_rev,
            "entry_id": row["id"],
            "seq": row["seq"],
            "kind": row["kind"],
            "title": row["title"][:100],
        }
    else:
        match = _HISTORY_REF_RE.fullmatch(ref)
        if not match:
            raise ValueError("unsupported omitted context reference")
        hist_rev = int(match.group(1))
        if hist_rev >= expected_revision:
            raise ValueError("history reference must be older than expected_revision")
        with ex.connect() as db:
            row = db.execute(
                "SELECT revision, author, summary, receipt FROM handoff_history WHERE task_id=? AND revision=?",
                (topic, hist_rev),
            ).fetchone()
        if not row:
            raise ValueError("history revision not found for topic")
        full_text = encoded(_history_record(row))
        envelope = {
            "ref": ref,
            "source_type": "history",
            "text_format": "handoff_json",
            "topic": topic,
            "scope": scope,
            "mode": mode,
            "task_revision": current_rev,
            "revision": row["revision"],
            "author": row["author"],
        }

    # Bound the slice so the complete serialized JSON response strictly respects remaining_input_chars.
    probe = dict(envelope, **_slice_text(full_text, cursor=cursor, size=1, query=query), returned_chars=0, remaining_input_chars=0)
    overhead = len(encoded(dict(probe, text=""))) + 32
    max_text_chars = min(size, budget - overhead)
    if max_text_chars < 1:
        raise ValueError("total input limit exceeded")

    chunk_size = max_text_chars
    while chunk_size >= 1:
        sliced = _slice_text(full_text, cursor=cursor, size=chunk_size, query=query)
        result = dict(envelope, **sliced)
        result["returned_chars"] = 0
        result["remaining_input_chars"] = 0
        payload_chars = len(encoded(result))
        # Include the size fields themselves. Only increase the charge: a digit
        # boundary in remaining_input_chars can otherwise oscillate by one.
        while payload_chars <= budget:
            result["returned_chars"] = payload_chars
            result["remaining_input_chars"] = budget - payload_chars
            final_chars = len(encoded(result))
            if final_chars <= payload_chars:
                return result
            payload_chars = final_chars
        if not sliced["text"]:
            break
        chunk_size = min(chunk_size - 1, max(0, chunk_size - max(1, payload_chars - budget)))
    raise ValueError("total input limit exceeded")


class OmittedContextReader:
    """Stateful bounded reader enforcing one cumulative input budget across reads."""

    def __init__(
        self,
        ex,
        topic: str,
        *,
        mode: str,
        expected_revision: int,
        max_total_chars: int = MAX_TOTAL_INPUT_CHARS,
        expected_context_hash: str | None = None,
        initial_input_chars: int = 0,
    ):
        task_scope(topic)
        if mode not in _VALID_MODES:
            raise ValueError("context mode must be head, task or shared")
        if mode == "head":
            raise ValueError("context mode 'head' does not allow omitted context reads")
        if type(max_total_chars) is not int or not 1 <= max_total_chars <= MAX_TOTAL_INPUT_CHARS:
            raise ValueError(f"max_total_chars must be 1..{MAX_TOTAL_INPUT_CHARS}")
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("expected_revision must be a non-negative integer")
        if type(initial_input_chars) is not int or not 0 <= initial_input_chars <= max_total_chars:
            raise ValueError("initial_input_chars must fit the total input limit")
        rows = _load_memory_rows(ex, topic=topic, shared=mode == "shared")
        current_hash = digest(memory_block(rows, topic, mode))
        if expected_context_hash is not None and current_hash != expected_context_hash:
            raise ValueError("shared context changed (stale context hash)")
        self.exchange = ex
        self.topic = topic
        self.mode = mode
        self.expected_revision = expected_revision
        self.expected_context_hash = current_hash
        self.max_total_chars = max_total_chars
        self.used_chars = initial_input_chars
        self._sequences = {r["id"]: r["seq"] for r in rows}
        self._lock = Lock()

    @property
    def remaining_chars(self) -> int:
        return max(0, self.max_total_chars - self.used_chars)

    def charge_input(self, chars: int):
        """Account for other JSON input, including data repeated on a new turn."""
        with self._lock:
            if type(chars) is not int or chars < 0:
                raise ValueError("input character charge must be a non-negative integer")
            if chars > self.remaining_chars:
                raise ValueError("total input limit exceeded")
            self.used_chars += chars

    def read(
        self,
        ref: str,
        *,
        cursor: int = 0,
        size: int = DEFAULT_READ_SIZE,
        query: str = "",
        expected_seq: int | None = None,
    ) -> dict:
        with self._lock:
            if expected_seq is not None and (type(expected_seq) is not int or expected_seq < 0):
                raise ValueError("expected_seq must be a non-negative integer")
            if isinstance(ref, str) and ref.startswith(("memory:", "pin:")):
                seq = self._sequences.get(ref.split(":", 1)[1])
                if seq is None:
                    raise ValueError("entry absent from reader snapshot")
                if expected_seq is not None and expected_seq != seq:
                    raise ValueError("stale entry sequence")
                expected_seq = seq
            page = read_omitted(
                self.exchange,
                self.topic,
                mode=self.mode,
                expected_revision=self.expected_revision,
                ref=ref,
                cursor=cursor,
                size=size,
                query=query,
                expected_seq=expected_seq,
                expected_context_hash=self.expected_context_hash,
                remaining_input_chars=self.remaining_chars,
            )
            self.used_chars += page["returned_chars"]
            return page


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
