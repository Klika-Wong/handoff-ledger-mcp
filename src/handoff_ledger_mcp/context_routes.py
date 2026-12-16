"""On-demand context routing over one fixed brief. Standard library only.

Public API
----------
plan_context(project, task_text) -> dict
load_source(project, task_text, path, *, source_sha256, brief_sha256) -> dict

Only ``PROJECT_CONTEXT.md`` is read.  No directory scan and no token estimate:
the plan returns routing metadata (section tags, matched tags, pointer paths,
file digests) and content is fetched one routed path at a time by
``load_source``.

Every pointer is validated with :mod:`evidence` (plain source/document
extensions, no traversal/absolute/sensitive/link targets, binary sniffing) and
capped at 32768 bytes.  Each candidate is checked separately, so one bad
pointer never blocks the others.  Rejections never echo branch text or content;
a file that fails lands in ``unavailable`` as an index plus a generic reason.
Rejected calls raise :class:`ContextRouteError`, a ``ValueError`` subclass so a
controller can refuse on ``except ValueError``.
"""

from __future__ import annotations

import hashlib
import os
import re

from . import evidence
from .evidence import EvidenceError
from .brief import read_brief

__all__ = [
    "ContextRouteError",
    "MAX_SOURCE_BYTES",
    "MAX_ROUTES",
    "MAX_SOURCES",
    "MAX_TASK_CHARS",
    "plan_context",
    "load_source",
]

SCHEMA = 1
BRIEF = "PROJECT_CONTEXT.md"
MAX_SOURCE_BYTES = 32768
MAX_TASK_CHARS = 16000
MAX_ROUTES = 3
MAX_SOURCES = 8

_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_MATCH = re.compile(r"^match:(.*)$")
_BULLET = re.compile(r"^[ \t]*[-*+][ \t]+(.*?)[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_BIDI = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f")
_LABELS = frozenset(("路径", "path", "文件", "file", "pointer", "指针"))
_NOTE_LABELS = frozenset(("说明", "备注", "note", "desc", "描述", "理由"))


class ContextRouteError(ValueError):
    """Raised for rejected calls.  Messages never contain task or file text."""


# --------------------------------------------------------------------------- #
# Input validation (generic messages only)
# --------------------------------------------------------------------------- #
def _check_task(task_text):
    if not isinstance(task_text, str) or not task_text.strip():
        raise ContextRouteError("task_text must be a non-empty string")
    if len(task_text) > MAX_TASK_CHARS:
        raise ContextRouteError("task_text exceeds %d characters" % MAX_TASK_CHARS)
    return task_text


def _check_sha(value):
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise ContextRouteError("digest must be 64 lowercase hex characters")
    return value


def _canonical_root(project):
    if not isinstance(project, (str, os.PathLike)):
        raise ContextRouteError("project must be a path")
    try:
        raw = os.fspath(project)
    except TypeError:
        raise ContextRouteError("project must be a path") from None
    if isinstance(raw, bytes) or not raw or not os.path.isdir(raw):
        raise ContextRouteError("project must be an existing directory")
    resolved = os.path.realpath(os.path.abspath(raw))
    if not os.path.isdir(resolved) or evidence._is_link(raw):
        raise ContextRouteError("project must be an existing directory")
    return resolved


def _generic_reason(message):
    """Map an evidence message to a fixed reason without echoing any path."""
    text = str(message or "")
    if "exceeds max_bytes" in text:
        return "source exceeds 32768 bytes"
    if "symbolic links" in text:
        return "source is a symbolic link"
    if "escapes the project" in text:
        return "source escapes the project"
    if "changed" in text:
        return "source changed while reading"
    if "not text" in text:
        return "source is not plain text"
    if "unsupported file type" in text:
        return "source type is not allowlisted"
    if "sensitive" in text or "restricted" in text or "malformed" in text:
        return "source is a protected path"
    if "traversal" in text:
        return "source path has traversal"
    if "absolute" in text or "drive" in text or "stream" in text:
        return "source path must be project-relative"
    if "does not exist" in text or "not a regular file" in text:
        return "source is not an available regular file"
    return "source is not available"


def _scan_text(candidate):
    """Reject control and bidi characters before any path handling."""
    for ch in candidate:
        code = ord(ch)
        if code < 32 or code == 127 or 0xD800 <= code <= 0xDFFF or ch in _BIDI:
            raise ContextRouteError("pointer contains control characters")


def _validated_path(candidate):
    """Return the canonical relative path for a pointer, or raise generically."""
    if not isinstance(candidate, str) or not candidate:
        raise ContextRouteError("pointer is not a path")
    _scan_text(candidate)
    try:
        normalized = evidence._normalize_relative(candidate)  # noqa: SLF001
    except EvidenceError as exc:
        raise ContextRouteError(_generic_reason(exc)) from None
    try:
        evidence._validate_rel(normalized)  # noqa: SLF001
    except EvidenceError as exc:
        raise ContextRouteError(_generic_reason(exc)) from None
    return normalized


# --------------------------------------------------------------------------- #
# Brief parsing
# --------------------------------------------------------------------------- #
def _heading(line):
    match = _HEADING.match(line)
    if match is None:
        return None
    return len(match.group(1)), match.group(2).strip()


def _parse_match_sections(content):
    """Return ``[(tags, body_lines, end_index), ...]`` in document order.

    A match section starts at ``### match: tag1 tag2`` and ends at the next
    Markdown heading of depth 1-3 (a new match heading starts a new section);
    deeper ``####`` headings stay inside the section.  ``end_index`` is the
    index in ``body_lines`` of the first deeper heading, or None.  Fenced code
    blocks are copied verbatim so their content cannot fake headings.
    """
    sections = []
    current = None
    in_fence = False
    for line in content.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
            if current is not None:
                current[1].append(line)
            continue
        if in_fence:
            if current is not None:
                current[1].append(line)
            continue
        parsed = _heading(line)
        if parsed is not None:
            depth, body = parsed
            if depth <= 3:
                found = _MATCH.match(body)
                if found is not None:
                    current = [found.group(1).split(), [], None]
                    sections.append(current)
                else:
                    current = None
                continue
            if current is not None and current[2] is None:
                current[2] = len(current[1])
        if current is not None:
            current[1].append(line)
    return sections


def _strip_label(item, labels):
    label, sep, value = item.partition(":")
    if sep and label.strip().casefold() in labels:
        return value.strip()
    return item


def _pointers(body_lines, end_index=None):
    """Extract pointers from ``- 项目相对路径`` bullets up to the block end.

    ``end_index`` bounds the block explicitly (index of the first line after a
    deeper heading); when None the whole body is scanned.  Only bullet records
    are pointers; headings and prose inside the block are ignored.
    """
    build_lines = body_lines if end_index is None else body_lines[:end_index]
    pointers = []
    fenced = False
    for line in build_lines:
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        bullet = _BULLET.match(line)
        if bullet is None:
            continue
        item = bullet.group(1).strip()
        if not item:
            continue
        if item.partition(":")[1] and item.partition(":")[0].strip().casefold() in _NOTE_LABELS:
            continue  # commentary bullet, not a pointer
        item = _strip_label(item, _LABELS).strip()
        if item.startswith("`") and item.endswith("`") and len(item) > 1:
            item = item[1:-1].strip()
        if not item or (not any(ch.isalnum() or ch in "._-/\\" for ch in item)):
            continue
        pointers.append(item)
    return pointers


def _fold(path):
    return "/".join(part.rstrip(". ").casefold() for part in path.split("/"))


# --------------------------------------------------------------------------- #
# Plan
# --------------------------------------------------------------------------- #
def _empty_plan(project, summary, brief_sha):
    return {
        "schema": SCHEMA,
        "project": project,
        "available": False,
        "brief_sha256": brief_sha,
        "summary": summary,
        "routes": [],
        "sources": [],
        "unavailable": [],
        "token_count": None,
    }


def _examine(tags, matched, pointers):
    """Keep ordered unique candidates, including generic rejected-pointer markers.

    Filesystem checks belong to _verify_candidate with the bound project root.
    No existence check may resolve against the controller's working directory.
    """
    records = []
    seen = set()
    for raw in pointers:
        try:
            rel = _validated_path(raw)
        except ContextRouteError:
            key = raw.casefold()
            if key not in seen:
                seen.add(key)
                records.append({"path": None, "key": key, "reason": "source is not available"})
            continue
        key = _fold(rel)
        if key in seen:
            continue
        seen.add(key)
        records.append({"path": rel, "key": key, "reason": None})
    return records


def _verify_candidate(root, rel):
    """Explicitly evidence-check one source; return the entry or a reason."""
    try:
        manifest = evidence.build_manifest(root, [rel], max_bytes=MAX_SOURCE_BYTES)
        entry = manifest["files"][0]
    except EvidenceError as exc:
        return None, _generic_reason(exc)
    except (OSError, ValueError):
        return None, "source is not available"
    if entry["path"] != rel:
        return None, "source is not available"
    return {"path": entry["path"], "sha256": entry["sha256"], "bytes": entry["size"]}, None


def _route_paths(paths, kept):
    out = []
    for path in paths:
        if path in kept and path not in out:
            out.append(path)
    return out


def plan_context(project, task_text):
    """Route a task to <=3 brief sections and <=8 verified sources.

    At most the first MAX_SOURCES unique raw pointers are examined.  Every
    candidate is checked on its own, so one unavailable pointer is recorded in
    ``unavailable`` without discarding the sources that do verify.  Route
    ``paths`` list only verified, de-duplicated paths, in document order.
    """
    task_text = _check_task(task_text)
    fold = task_text.casefold()
    root = _canonical_root(project)
    brief = read_brief(root, include_content=True)
    if not brief["available"] or brief.get("content") is None:
        return _empty_plan(root, None, None)

    # 1. Select up to MAX_ROUTES matching sections, keep the first 8 unique
    #    raw pointers across them (unavailable pointers still count).
    sections = []
    candidate = []
    for tags, body, end_index in _parse_match_sections(brief["content"]):
        if not tags:
            continue
        matched = [tag for tag in tags if tag and tag.casefold() in fold]
        if not matched:
            continue
        section = {"tags": tags, "matched_tags": matched,
                   "records": _examine(tags, matched, _pointers(body, end_index))}
        sections.append(section)
        candidate.extend(section["records"])
        if len(sections) >= MAX_ROUTES:
            break
    examined = []
    seen = set()
    for record in candidate:
        if record["key"] not in seen:
            seen.add(record["key"])
            examined.append(record)
        if len(examined) == MAX_SOURCES:
            break

    # 2. Verify each examined source independently.
    by_path = {}
    unavailable = []
    for index, record in enumerate(examined):
        if record["reason"] is not None:
            unavailable.append({"index": index,
                                "reason": record["reason"]})
            continue
        entry, reason = _verify_candidate(root, record["path"])
        if entry is None:
            unavailable.append({"index": index, "reason": reason})
            continue
        by_path[entry["path"]] = entry

    # 3. Sources and route paths in stable document order, verified only.
    kept = set(by_path)
    emitted = set()
    sources = []
    for record in examined:
        path = record["path"]
        if path in kept and path not in emitted:
            emitted.add(path)
            sources.append(by_path[path])
    routes = []
    for section in sections:
        routes.append({
            "tags": list(section["tags"]),
            "matched_tags": list(section["matched_tags"]),
            "paths": _route_paths([r["path"] for r in section["records"]], kept),
        })

    return {
        "schema": SCHEMA,
        "project": root,
        "available": True,
        "brief_sha256": brief["sha256"],
        "summary": brief["summary"],
        "routes": routes,
        "sources": sources,
        "unavailable": unavailable,
        "token_count": None,
    }


# --------------------------------------------------------------------------- #
# On-demand read
# --------------------------------------------------------------------------- #
def _read_bytes(root, rel):
    """Resolve, re-validate and read <=32768 bytes; hash those exact bytes."""
    path = os.path.join(root, *rel.split("/"))
    if evidence._is_link(path):  # noqa: SLF001  (link check without reading)
        raise ContextRouteError("source is a symbolic link")
    real = evidence._resolve_inside(root, rel)  # noqa: SLF001  (links/sensitive/ext)
    stat_a = os.stat(real)
    if stat_a.st_size > MAX_SOURCE_BYTES:
        raise ContextRouteError("source exceeds 32768 bytes")
    try:
        with open(real, "rb") as handle:
            data = handle.read(MAX_SOURCE_BYTES + 1)
    except OSError:
        raise ContextRouteError("source is not readable") from None
    evidence._sniff_bytes(rel, data)  # noqa: SLF001
    stat_b = os.stat(real)
    if (
        len(data) != stat_b.st_size
        or stat_a.st_size != stat_b.st_size
        or stat_a.st_mtime_ns != stat_b.st_mtime_ns
    ):
        raise ContextRouteError("source changed while reading")
    if len(data) > MAX_SOURCE_BYTES:
        raise ContextRouteError("source exceeds 32768 bytes")
    return data, hashlib.sha256(data).hexdigest()


def load_source(project, task_text, path, *, source_sha256, brief_sha256):
    """Return one routed source's text after fixed-digest and scope checks."""
    task_text = _check_task(task_text)
    root = _canonical_root(project)
    source_sha256 = _check_sha(source_sha256)
    brief_sha256 = _check_sha(brief_sha256)
    if not isinstance(path, str) or not path:
        raise ContextRouteError("path must be a non-empty string")
    try:
        rel = _validated_path(path)
    except ContextRouteError:
        raise ContextRouteError("path is not an allowed source") from None

    # Re-plan against the live brief: scope and digests must still match.
    plan = plan_context(root, task_text)
    if not plan["available"] or plan["brief_sha256"] != brief_sha256:
        raise ContextRouteError("brief changed since plan")
    allowed = {entry["path"]: entry["sha256"] for entry in plan["sources"]}
    if rel not in allowed:
        raise ContextRouteError("path is not in the current routed sources")
    if allowed[rel] != source_sha256:
        raise ContextRouteError("source digest does not match the current plan")

    try:
        data, digest = _read_bytes(root, rel)
    except EvidenceError as exc:
        raise ContextRouteError(_generic_reason(exc)) from None
    if digest != source_sha256:
        raise ContextRouteError("source changed since plan")
    try:
        text = data.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        raise ContextRouteError("source is not valid UTF-8 text") from None
    return {
        "source": rel,
        "sha256": digest,
        "brief_sha256": brief_sha256,
        "bytes": len(data),
        "text": text,
        "token_count": None,
    }
