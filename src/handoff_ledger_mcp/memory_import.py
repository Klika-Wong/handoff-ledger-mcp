"""Discover and import project memory/instruction files from major AI coding agents.

Supports Claude Code, OpenAI Codex, Gemini CLI, OpenCode, Cursor, GitHub Copilot,
Windsurf, Cline, and Antigravity. All imported entries enter the candidate stage
for review and are scanned for credentials before ingestion.
"""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import unicodedata

from .memory_flow import MemoryFlow, _unlinked
from .pool_import import _sensitive_labels

LOCATIONS: tuple[tuple[str, str], ...] = (
    ("Claude", "CLAUDE.md"),
    ("Claude", ".claude/CLAUDE.md"),
    ("Claude", ".claude/memory/*.md"),
    ("Claude", ".claude/rules/*.md"),
    ("Codex", ".codex/memories/*.md"),
    ("Agent", "AGENTS.md"),
    ("Gemini", "GEMINI.md"),
    ("Gemini", ".gemini/memory/*.md"),
    ("OpenCode", ".opencode/memory/*.md"),
    ("Cursor", ".cursor/rules/*.mdc"),
    ("GitHub Copilot", ".github/copilot-instructions.md"),
    ("Windsurf", ".windsurf/rules/*.md"),
    ("Cline", ".clinerules/*.md"),
    ("WorkBuddy", ".workbuddy/memory/*.md"),
    ("DeepSeek Harness", ".dsh/memory/*.md"),
    ("Antigravity", ".antigravity/memory/*.md"),
)
MAX_SOURCE_BYTES = 1024 * 1024

_SECRET_PATTERN = re.compile(
    r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?:authorization|password|api[_-]?key|access[_-]?token)\s*[:=]\s*[\"']?[^\s<>*]{6,}"
)


def claude_directory(project: Path) -> Path | None:
    """Locate Claude Code's native project memory directory when uniquely matched."""
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    slug = re.sub(r"[^a-zA-Z0-9]", "-", str(project))
    directory = config / "projects" / slug / "memory"
    if not directory.is_dir():
        return None
    registry = (
        config / ".claude.json"
        if os.environ.get("CLAUDE_CONFIG_DIR")
        else Path.home() / ".claude.json"
    )
    try:
        projects = json.loads(registry.read_bytes()).get("projects", {})
        matching = {
            Path(p).resolve()
            for p in projects
            if Path(p).is_absolute()
            and re.sub(r"[^a-zA-Z0-9]", "-", str(Path(p))).casefold() == slug.casefold()
        }
        if matching == {project}:
            _unlinked(directory)
            return directory
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def codex_summaries() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "memories/rollout_summaries"


def discover(project: str | Path) -> list[dict[str, str]]:
    """Discover project-scoped instruction and memory files across supported agents."""
    root = Path(project).resolve(strict=True)
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    for client, pattern in LOCATIONS:
        for path in sorted(root.glob(pattern)):
            try:
                _unlinked(path)
                if not path.is_file():
                    continue
            except (OSError, ValueError):
                continue
            relative = path.relative_to(root).as_posix()
            if relative not in seen:
                seen.add(relative)
                sources.append(dict(client=client, path=relative))
    native = claude_directory(root)
    if native:
        for path in sorted(native.glob("*.md")):
            sources.append(dict(client="Claude", path="@claude/" + path.name))
    summaries_dir = codex_summaries()
    if summaries_dir.is_dir():
        for path in sorted(summaries_dir.glob("*.md")):
            try:
                _unlinked(path)
                if path.stat().st_nlink != 1:
                    continue
                with path.open("rb") as stream:
                    header = stream.read(4096).decode("utf-8-sig", errors="ignore").splitlines()
                cwd = next(
                    (
                        s[5:].strip().removeprefix("\\\\?\\")
                        for s in header[:8]
                        if s.startswith("cwd: ")
                    ),
                    "",
                )
                if cwd and Path(cwd).is_absolute() and Path(cwd).resolve() == root:
                    sources.append(dict(client="Codex", path="@codex/" + path.name))
            except (OSError, ValueError):
                continue
    return sources


def parse_sections(path: Path, project: Path):
    """Yield ``(heading, start_line, body)`` blocks after rejecting credentials/links."""
    yield from _sections(path, project, _read_source(path))


def _read_source(path):
    _unlinked(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("source must be a regular non-hardlinked file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_SOURCE_BYTES + 1)
    if len(raw) > MAX_SOURCE_BYTES:
        raise ValueError("source exceeds 1 MiB limit")
    return raw


def _sections(path, project, raw):
    content = raw.decode("utf-8-sig")
    if path.parent == codex_summaries():
        header = next(
            (
                s[5:].strip().removeprefix("\\\\?\\")
                for s in content.splitlines()[:8]
                if s.startswith("cwd: ")
            ),
            "",
        )
        if not header or not Path(header).is_absolute() or Path(header).resolve() != project:
            raise ValueError("Codex summary belongs to a different project")
        content = re.sub(r"\A(?:[a-z_]+:[^\n]*\n)+", "", content)
    sensitive = set(_sensitive_labels(content)) - {
        "windows_absolute_path",
        "unix_absolute_path",
        "email",
    }
    if sensitive or _SECRET_PATTERN.search(content):
        raise ValueError("source rejected: contains suspected credentials or private keys")
    heading, first, lines, fence = "", 1, [], ""
    for number, line in enumerate(content.splitlines(), 1):
        stripped = line.lstrip()
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        match = None if fence else re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if match:
            if any(s.strip() for s in lines):
                yield heading, first, "\n".join(lines).strip()
            heading, first, lines = match[1], number, []
        else:
            lines.append(line.rstrip())
        if marker:
            if not fence:
                fence = marker[1]
            elif stripped.startswith(fence):
                fence = ""
    if any(s.strip() for s in lines):
        yield heading, first, "\n".join(lines).strip()


def import_selected(memory: MemoryFlow, selected: list[str]) -> dict:
    """Import selected discovered sources into *memory* as deduplicated candidates."""
    allowed = {s["path"]: s for s in discover(memory.project)}
    if (
        not isinstance(selected, list)
        or not selected
        or not all(isinstance(p, str) and p in allowed for p in selected)
    ):
        raise ValueError("selected paths must come from discover(project)")
    from .runner_lock import _exclusive_runner_lock
    with _exclusive_runner_lock(memory.root / "import.lock"):
        return _import_sources(memory, {path: (allowed[path], None) for path in selected})


def _import_sources(memory, inputs, *, stop=None):
    """Caller holds import.lock. Lazy read manual imports, reuse verified sync bytes."""
    result: dict = dict(added=0, updated=0, duplicate=0, review=0, errors=[])
    if not inputs:
        return result
    if all(blocks is not None for _, blocks in inputs.values()):
        with memory._import_writer() as (events, append):
            return _save_sources(memory, inputs, result, events, append, stop)
    return _save_sources(memory, inputs, result, memory._load_events(), memory.append_event, stop)


def _save_sources(memory, inputs, result, events, append, stop):
    latest: dict[tuple[str, str], str] = {}
    origins: dict[str, list[dict]] = {}
    headings: dict[str, set[str]] = {}
    for event in events:
        payload = event.get("payload") or {}
        if event["actor"] != "handoff-import" or not payload.get("agent_sources"):
            continue
        eid = event["entry_id"]
        origins[eid] = payload["agent_sources"]
        src = origins[eid][-1]
        latest[(src["path"], src["anchor"])] = eid
        headings.setdefault(src["heading"], set()).add(eid)
    for relative, (metadata, blocks) in inputs.items():
        if blocks is None:
            try:
                if relative.startswith("@codex/"):
                    path = codex_summaries() / Path(relative).name
                elif relative.startswith("@claude/"):
                    directory = claude_directory(memory.project)
                    if directory is None:
                        raise ValueError("Claude project memory directory is no longer available")
                    path = directory / Path(relative).name
                else:
                    path = memory.project / relative
                blocks = list(parse_sections(path, memory.project))
            except (OSError, ValueError) as exc:
                reason = (
                    "unable to read file or decode UTF-8"
                    if isinstance(exc, (OSError, UnicodeError))
                    else str(exc)
                )
                result["errors"].append(dict(path=relative, reason=reason))
                continue
        counts: Counter[str] = Counter()
        for heading, line, body in blocks:
            if stop is not None and stop.is_set():
                # Leave the digest unacknowledged. Saved events deduplicate on reconnect.
                raise InterruptedError("memory collection stopped")
            counts[heading] += 1
            anchor = f"{heading}#{counts[heading]}"
            identity = unicodedata.normalize("NFC", heading + "\n" + body)
            eid = "agent-" + sha256(identity.encode()).hexdigest()
            key = (relative, anchor)
            previous = latest.get(key)
            if previous == eid:
                result["duplicate"] += 1
                continue
            source = dict(**metadata, heading=heading, anchor=anchor, line=line)
            prior_sources = origins.get(eid, [])
            sources = [s for s in prior_sources if (s["path"], s["anchor"]) != key] + [source]
            payload = dict(agent_sources=sources)
            related = headings.get(heading, set()) - {eid} if heading else set()
            if previous:
                payload["previous_import"] = previous
            if not prior_sources:
                payload.update(title=heading or Path(relative).stem, body=body)
                if related:
                    payload["related_imports"] = sorted(related)
            append(
                "handoff-import",
                "source" if prior_sources else "propose",
                "fact",
                payload,
                entry_id=eid,
            )
            result["updated" if previous else "duplicate" if prior_sources else "added"] += 1
            result["review"] += int(not prior_sources)
            latest[key], origins[eid] = eid, sources
            headings.setdefault(heading, set()).add(eid)
    return result


PINNED_BODY_CHARS = 1200


def pinned_context(memory, body_budget=PINNED_BODY_CHARS):
    """Only explicitly pinned, active project entries are sent automatically."""
    if type(body_budget) is not int or not 0 <= body_budget <= PINNED_BODY_CHARS:
        raise ValueError("body budget must be 0..1200 characters")
    if not body_budget or not any(memory.events_dir.glob("*.jsonl")):
        return []
    _, entries = memory.indexed_entries(pinned=True)
    return clip_entries(entries, body_budget)


def clip_entries(entries, body_budget, limit=5):
    # Deduplicate full sources before clipping. Task rules, acceptance, explicit inputs and
    # handoffs are separate blocks and never compete for this optional summary budget.
    result = []
    seen = {}
    remaining = body_budget
    for entry in entries:
        title, body = entry["title"], entry["body"]
        key = (" ".join(title.casefold().split()), body, entry.get("kind"))
        if key in seen:
            aliases = seen[key].setdefault("also_ids", [])
            if len(aliases) < 5:
                aliases.append(entry["id"])
            continue
        if len(result) >= limit:
            continue
        item = dict(id=entry["id"], title=title[:100], body=body)
        seen[key] = item
        result.append(item)
        if len(title) > 100:
            item["truncated"] = True
    # Short entries donate unused capacity. Tiny budgets can leave titles only.
    ordered = sorted(result, key=lambda item: len(item["body"]))
    for index, item in enumerate(ordered):
        body = item["body"]
        size = min(400, remaining // (len(ordered) - index))
        item["body"] = body[:size]
        if len(body) > size:
            item["truncated"] = True
        remaining -= len(item["body"])
    return result
