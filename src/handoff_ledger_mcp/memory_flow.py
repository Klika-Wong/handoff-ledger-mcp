"""流动式记忆库（工单 2）。

事件只追加写入 ``<project>/.workbench-memory/events/<safe_actor>.jsonl``。
SQLite 索引与 FTS5 只是可丢弃的投影，随时可以由 JSONL 100% 重建。
所有 Git 操作都只发生在 ``.workbench-memory/`` 内部，绝不触碰上层项目的
``.git``；版本控制失败时降级为“不备份”，不会让记忆写入崩溃。
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from functools import wraps
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import uuid

from .paths import DEFAULT_MEMORY_DIR, is_link as _is_link_path, normalize_system_prefix, resolve_memory_dir, safe_subdir

MEMORY_DIR_NAME = DEFAULT_MEMORY_DIR
DEFAULT_SETTINGS = {
    "retention_days": 30,
    "version_control": "git",
    "pool_isolation": True,
}
EVENT_TYPES = frozenset({
    "capture", "propose", "confirm", "reject", "cite", "verify",
    "supersede", "discard", "restore", "pin", "unpin", "import", "source",
})
KINDS = frozenset({"fact", "decision", "agreement", "lesson", "risk", "preference"})
_INTERNAL_TYPES = frozenset({"settings"})
_STAGE_BY_TYPE = {
    "capture": "captured",
    "propose": "candidate",
    "confirm": "active",
    "reject": "rejected",
    "discard": "discarded",
    "restore": "active",
    "import": "active",
    "supersede": "superseded",
}
_ACTIVE_TYPES = frozenset({"confirm", "cite", "verify", "restore"})
_TOUCH_TYPES = frozenset({"propose"}) | _ACTIVE_TYPES
_STAGES = ("captured", "candidate", "active", "needs_review",
           "rejected", "discarded", "superseded")


class MemoryFlowError(ValueError):
    """记忆流校验、授权或存储错误。"""


def memory_topic(title):
    return " ".join(title.casefold().split())


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _utcnow():
    return datetime.now(timezone.utc)


def _iso(value):
    if not isinstance(value, datetime):
        value = _parse_dt(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _parse_dt(value):
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise MemoryFlowError(f"invalid timestamp: {value!r}") from exc
    else:
        raise MemoryFlowError(f"invalid timestamp: {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _unlinked(path):
    """拒绝路径自身或任意父级上的 symlink / junction。"""
    try:
        parts = (path, *path.parents)
    except (OSError, RuntimeError) as exc:
        raise MemoryFlowError(f"cannot inspect path: {path}") from exc
    for part in parts:
        try:
            if _is_link_path(part):
                raise MemoryFlowError(f"symlinks/junctions are not allowed: {part}")
        except OSError as exc:
            raise MemoryFlowError(f"cannot inspect path: {part}") from exc


def _safe_actor(actor):
    text = str(actor).strip()
    if not text:
        raise MemoryFlowError("actor must not be empty")
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", text)
    if safe in ("", ".", ".."):
        safe = "unknown"
    if safe != text:
        # 中文/空格等 actor 经过替换后可能碰撞，用短哈希保持文件名唯一。
        safe = f"{safe[:60]}-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]}"
    return safe[:80]


def _sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validated_project(project):
    try:
        path = Path(project)
    except TypeError as exc:
        raise MemoryFlowError("invalid project path") from exc
    if not path.is_absolute():
        path = path.absolute()
    path = normalize_system_prefix(path)
    _unlinked(path)
    try:
        path = path.resolve(strict=True)
    except OSError as exc:
        raise MemoryFlowError("project directory does not exist") from exc
    if not path.is_dir():
        raise MemoryFlowError("project must be a real directory")
    _unlinked(path)
    return path


def _project_relative_path(project, rel):
    text = str(rel).strip()
    if not text:
        raise MemoryFlowError("evidence path must not be empty")
    path = Path(text)
    windows = PureWindowsPath(text)
    if (path.is_absolute() or windows.is_absolute() or windows.drive
            or windows.root or ".." in path.parts or ".." in windows.parts):
        raise MemoryFlowError("evidence path must stay within the project")
    candidate = project / path
    _unlinked(candidate)
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise MemoryFlowError("cannot resolve evidence path") from exc
    if not resolved.is_relative_to(project):
        raise MemoryFlowError("evidence path escapes the project")
    return candidate


def _evidence_files(evidence):
    if isinstance(evidence, dict):
        files = evidence.get("files")
        if isinstance(files, list):
            return [item for item in files if isinstance(item, dict)]
        return []
    if isinstance(evidence, list):
        found = []
        for item in evidence:
            found.extend(_evidence_files(item))
        return found
    return []


def _content_from_payload(payload):
    title = payload.get("title")
    title = title.strip() if isinstance(title, str) else ""
    body = None
    for key in ("body", "content", "text"):
        if key in payload and payload[key] is not None:
            body = payload[key]
            break
    if body is None:
        body = ""
    if not isinstance(body, str):
        body = json.dumps(body, ensure_ascii=False)
    text = payload.get("text")
    if not isinstance(text, str):
        text = body
    text = text.strip()
    if not title:
        source = body.strip() or text
        if source:
            title = source.splitlines()[0][:80]
    if title and title not in text:
        # 让前端搜索/展示同时覆盖标题与正文。
        text = f"{title}\n{text}".strip()
    return title, body.strip(), text


def _counts(entries):
    counts = {stage: 0 for stage in _STAGES}
    for entry in entries.values():
        counts[entry["stage"]] = counts.get(entry["stage"], 0) + 1
    counts["total"] = len(entries)
    return counts


def _like_pattern(value):
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _fts_query(value):
    tokens = re.findall(r"[A-Za-z0-9_]+", value)
    if not tokens:
        return None
    return " AND ".join(f'"{token}"' for token in tokens)


def _is_ascii(value):
    return all(ord(char) < 128 for char in value)


def _proc_error(proc):
    text = (proc.stderr or proc.stdout or "").strip()
    return text[-500:] if text else f"git exited with {proc.returncode}"


# ---------------------------------------------------------------------------
# 主类
# ---------------------------------------------------------------------------

@contextmanager
def _writer_lock(store):
    lock = store.root / "writer.sqlite3"
    for suffix in ("", "-journal", "-wal", "-shm"):
        path = Path(str(lock) + suffix)
        _unlinked(path)
        try:
            if path.exists():
                info = os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    raise MemoryFlowError(f"symlinks/junctions are not allowed: {path}")
                links = path.stat().st_nlink
                if (links != 1 and not (suffix and links == 0)) or (
                    stat.S_ISREG(info.st_mode)
                    and info.st_nlink != 1
                    and not (suffix and info.st_nlink == 0)
                ):
                    raise MemoryFlowError("linked memory lock")
        except FileNotFoundError:
            # Commits remove sidecars; the core writer lock must not disappear.
            if not suffix:
                raise
    with closing(sqlite3.connect(lock, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        yield


def _serialized(operation):
    """Give each project one cross-process writer for its event stream and cursors."""
    @wraps(operation)
    def run(store, *args, **kwargs):
        with _writer_lock(store):
            return operation(store, *args, **kwargs)
    return run


class MemoryFlow:
    def __init__(self, project, *, clock=None, memory_dir: str | None = None):
        self.project = _validated_project(project)
        self.memory_dir = resolve_memory_dir(memory_dir)
        self.root = safe_subdir(self.project, self.memory_dir)
        self.events_dir = self.root / "events"
        self.settings_path = self.root / "settings.json"
        self.grants_path = self.root / "grants.json"
        self.cursors_path = self.root / "cursors.json"
        self.index_path = self.root / "index.sqlite3"
        self.snapshots_dir = self.root / "snapshots"
        self._clock = clock
        self._vc_error = None
        self._fts5_available = False
        self._grants_wrapped = False
        self._cursors_wrapped = False
        _unlinked(self.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @_serialized
    def _initialize(self):
        self._ensure_storage()
        self.settings = self._load_settings()
        self._init_version_control()

    # -- 存储与设置 --------------------------------------------------------

    def _now(self):
        return _parse_dt(self._clock() if self._clock else _utcnow())

    def _ensure_storage(self):
        for path in (self.root, self.events_dir):
            _unlinked(path)
            if path.exists() and not path.is_dir():
                raise MemoryFlowError(f"memory storage path is not a directory: {path}")
            path.mkdir(parents=True, exist_ok=True)
            _unlinked(path)
        for path in (self.settings_path, self.grants_path, self.cursors_path):
            _unlinked(path)
            if path.exists() and not path.is_file():
                raise MemoryFlowError(f"memory storage file is invalid: {path}")
        if not self.grants_path.exists():
            self._write_json(self.grants_path, {})
        if not self.cursors_path.exists():
            self._write_json(self.cursors_path, {})

    def _write_json(self, path, data):
        _unlinked(path)
        if path.exists() and path.is_symlink():
            raise MemoryFlowError(f"refusing to write through symlink: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass

    def _validate_settings(self, data):
        if not isinstance(data, dict):
            raise MemoryFlowError("settings must be a JSON object")
        unknown = set(data) - set(DEFAULT_SETTINGS)
        if unknown:
            raise MemoryFlowError(f"unknown settings keys: {', '.join(sorted(unknown))}")
        if "retention_days" in data:
            value = data["retention_days"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise MemoryFlowError("retention_days must be a non-negative integer")
        if "version_control" in data:
            if data["version_control"] not in ("git", "snapshot", "none"):
                raise MemoryFlowError("version_control must be git, snapshot or none")
        if "pool_isolation" in data:
            if not isinstance(data["pool_isolation"], bool):
                raise MemoryFlowError("pool_isolation must be a boolean")

    def _load_settings(self):
        if not self.settings_path.exists():
            self._write_json(self.settings_path, dict(DEFAULT_SETTINGS))
            return dict(DEFAULT_SETTINGS)
        try:
            raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MemoryFlowError("settings.json is not valid JSON") from exc
        if not isinstance(raw, dict):
            raise MemoryFlowError("settings.json must contain a JSON object")
        merged = dict(DEFAULT_SETTINGS)
        merged.update(raw)
        self._validate_settings(merged)
        if merged != raw:
            self._write_json(self.settings_path, merged)
        return merged

    def get_settings(self):
        return dict(self.settings)

    @_serialized
    def update_settings(self, new_settings, grant_token=None, *, actor="user"):
        if not isinstance(new_settings, dict):
            raise MemoryFlowError("new_settings must be a JSON object")
        self._validate_settings(new_settings)
        grant = self._consume_grant(
            grant_token,
            {"settings", "update_settings"},
            purpose="update_settings",
        )
        previous = self._load_settings()
        merged = dict(previous)
        merged.update(new_settings)
        self._validate_settings(merged)
        self._write_json(self.settings_path, merged)
        self.settings = merged
        if merged["version_control"] == "git":
            try:
                self._ensure_git_repo()
            except Exception as exc:  # 版本控制失败降级，不影响设置生效
                self._vc_error = str(exc)
        self._append_raw(
            actor=actor,
            event_type="settings",
            kind="preference",
            payload={"settings": merged, "previous": previous},
            entry_id=None,
            evidence=None,
            fact_time="unknown",
            scope="project",
            grant=grant,
            commit=True,
        )
        return dict(merged)

    # -- 授权 --------------------------------------------------------------

    def _load_grants(self):
        if not self.grants_path.exists():
            self._grants_wrapped = False
            return {}
        try:
            data = json.loads(self.grants_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MemoryFlowError("grants.json is not valid JSON") from exc
        if not isinstance(data, dict):
            raise MemoryFlowError("grants.json must contain a JSON object")
        # 兼容早期迁移脚本的 {"grants": {...}} 包装格式。
        if set(data) == {"grants"} and isinstance(data["grants"], dict):
            self._grants_wrapped = True
            return dict(data["grants"])
        self._grants_wrapped = False
        return data

    def _write_grants(self, grants):
        payload = {"grants": grants} if self._grants_wrapped else grants
        self._write_json(self.grants_path, payload)

    @_serialized
    def issue_grant(self, target, ttl_seconds=600):
        if not isinstance(target, str) or not target.strip():
            raise MemoryFlowError("grant target must not be empty")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or ttl_seconds < 0:
            raise MemoryFlowError("ttl_seconds must be a non-negative integer")
        now = self._now()
        grants = self._load_grants()
        token = secrets.token_urlsafe(32)
        while token in grants:
            token = secrets.token_urlsafe(32)
        record = {
            "token": token,
            "target": target.strip(),
            "issued_at": _iso(now),
            "expires_at": _iso(now + timedelta(seconds=ttl_seconds)),
            "ttl_seconds": ttl_seconds,
            "used": False,
            "used_at": None,
        }
        grants[token] = record
        self._write_grants(grants)
        return dict(record)

    def _consume_grant(self, token, allowed_targets, *, purpose):
        if not isinstance(token, str) or not token.strip():
            raise MemoryFlowError("grant_token is required for this operation")
        token = token.strip()
        grants = self._load_grants()
        record = grants.get(token)
        if not isinstance(record, dict):
            raise MemoryFlowError("unknown grant token")
        if record.get("used"):
            raise MemoryFlowError("grant token has already been used")
        now = self._now()
        try:
            expires = _parse_dt(record.get("expires_at"))
        except MemoryFlowError as exc:
            raise MemoryFlowError("grant token has an invalid expiry") from exc
        if now >= expires:
            raise MemoryFlowError("grant token has expired")
        if record.get("target") not in allowed_targets:
            raise MemoryFlowError("grant token target mismatch")
        record["used"] = True
        record["used_at"] = _iso(now)
        record["purpose"] = purpose
        grants[token] = record
        self._write_grants(grants)
        return {
            "target": record.get("target"),
            "token_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "used_at": record["used_at"],
            "expires_at": record.get("expires_at"),
        }

    @_serialized
    def consume_grant(self, token, target):
        return self._consume_grant(token, {str(target)}, purpose="consume")

    def consume(self, token, target):
        return self.consume_grant(token, target)

    def _consume_grant_for_entry(self, entry_id, token, kind, event_type):
        targets = {
            entry_id,
            f"entry:{entry_id}",
            kind,
            event_type,
            f"{kind}:{entry_id}",
            f"{event_type}:{entry_id}",
        }
        return self._consume_grant(token, targets, purpose=event_type)

    @contextmanager
    def temporary_grant(self, target):
        """Do not leave an unused CLI authorization behind on a rejected write."""
        token = self.issue_grant(target)["token"]
        try:
            yield token
        finally:
            with _writer_lock(self):
                grants = self._load_grants()
                if token in grants and not grants[token].get("used"):
                    del grants[token]
                    self._write_grants(grants)

    # -- 事件读写 ----------------------------------------------------------

    def _load_events(self):
        events = []
        if not self.events_dir.exists():
            return events
        _unlinked(self.events_dir)
        for path in sorted(self.events_dir.glob("*.jsonl")):
            _unlinked(path)
            if not path.is_file():
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError) as exc:
                raise MemoryFlowError(f"cannot read event log: {path.name}") from exc
            for line_number, line in enumerate(lines, 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise MemoryFlowError(
                        f"invalid JSON event at {path.name}:{line_number}"
                    ) from exc
                if not isinstance(event, dict):
                    raise MemoryFlowError(f"event must be an object at {path.name}:{line_number}")
                seq = event.get("seq")
                if isinstance(seq, bool) or not isinstance(seq, int):
                    raise MemoryFlowError(f"event seq missing at {path.name}:{line_number}")
                events.append(event)
        events.sort(key=lambda item: (item["seq"], item.get("ts", ""), item.get("event_id", "")))
        return events

    def _next_seq(self):
        return max((event["seq"] for event in self._load_events()), default=0) + 1

    def _append_event_line(self, event):
        path = self.events_dir / f"{_safe_actor(event['actor'])}.jsonl"
        _unlinked(path)
        if path.exists() and not path.is_file():
            raise MemoryFlowError(f"event log path is invalid: {path}")
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _append_raw(self, *, actor, event_type, kind, payload, entry_id=None,
                    evidence=None, fact_time="unknown", scope="project",
                    grant=None, commit=True, seq=None):
        # Both callers hold the store writer lock through validation and fsync.
        actor_text = str(actor).strip()
        if not actor_text:
            raise MemoryFlowError("actor must not be empty")
        if not isinstance(payload, dict):
            raise MemoryFlowError("payload must be a JSON object")
        if kind not in KINDS:
            raise MemoryFlowError(f"unsupported memory kind: {kind!r}")
        payload = dict(payload)
        if grant is not None:
            payload["_grant"] = grant
        if isinstance(fact_time, datetime):
            fact_time = _iso(fact_time)
        elif fact_time not in (None, ""):
            fact_time = str(fact_time)
        else:
            fact_time = "unknown"
        try:
            json.dumps(payload, ensure_ascii=False)
            json.dumps(evidence, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise MemoryFlowError("payload and evidence must be JSON serializable") from exc
        event = {
            "event_id": uuid.uuid4().hex,
            "seq": self._next_seq() if seq is None else seq,
            "ts": _iso(self._now()),
            "scope": scope or "project",
            "entry_id": entry_id,
            "type": event_type,
            "kind": kind,
            "actor": actor_text,
            "evidence": evidence,
            "fact_time": fact_time if fact_time not in (None, "") else "unknown",
            "payload": payload,
        }
        self._append_event_line(event)
        if commit:
            self._version_control_commit(f"event {event_type} {entry_id or ''}".strip())
        return event

    def _check_replacement(self, entries, old, payload):
        """Compare both reviewed versions under the writer lock, against live evidence."""
        if set(payload) != {"superseded_by", "old_seq", "new_seq"}:
            raise MemoryFlowError("supersede requires a replacement ID and both reviewed sequences")
        replacement = payload["superseded_by"]
        new = entries.get(replacement) if isinstance(replacement, str) else None
        if new is None or new is old:
            raise MemoryFlowError("select two distinct existing entries")
        self.settings = self._load_settings()
        now = self._now()
        for row, seq in ((old, payload["old_seq"]), (new, payload["new_seq"])):
            if type(seq) is not int or seq != row["seq"]:
                raise MemoryFlowError("memory version changed; review both entries again")
            if (row["stage"] != "active" or self._evidence_review_reason(row)
                    or self._should_retention_discard(row, now)):
                raise MemoryFlowError("both entries must be active with current evidence")
        topic = memory_topic(old["title"])
        if (old["scope"] != new["scope"] or old["kind"] != new["kind"] or not topic
                or topic != memory_topic(new["title"]) or old["body"] == new["body"]):
            raise MemoryFlowError("same scope, kind and topic but different bodies required")

    @_serialized
    def append_event(self, actor, event_type, kind, payload, *, entry_id=None,
                     evidence=None, fact_time="unknown", grant_token=None):
        return self._append_checked(actor, event_type, kind, payload, entry_id=entry_id,
                                    evidence=evidence, fact_time=fact_time, grant_token=grant_token)

    @contextmanager
    def _import_writer(self):
        """Bounded sync only. Hold one writer lease and fsync every event before checkpointing."""
        with _writer_lock(self):
            events = self._load_events()
            initial = len(events)
            git = self.settings.get("version_control", "git") == "git"

            def append(actor, event_type, kind, payload, *, entry_id):
                event = self._append_checked(actor, event_type, kind, payload, entry_id=entry_id,
                                             history=events, commit=not git)
                events.append(event)
                return event

            try:
                yield events, append
            finally:
                # A disconnected client may already have saved part of this batch.
                if git and len(events) != initial:
                    self._version_control_commit(f"import {len(events) - initial} memory events")

    def _append_checked(self, actor, event_type, kind, payload, *, entry_id=None,
                        evidence=None, fact_time="unknown", grant_token=None, history=None, commit=True):
        if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
            raise MemoryFlowError(f"unsupported event type: {event_type!r}")
        if not isinstance(kind, str) or kind not in KINDS:
            raise MemoryFlowError(f"unsupported memory kind: {kind!r}")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise MemoryFlowError("payload must be a JSON object")

        events = self._load_events() if history is None else history
        entries = self._project_events(events)

        if event_type in ("capture", "import"):
            if entry_id is None:
                entry_id = uuid.uuid4().hex
            else:
                entry_id = str(entry_id).strip()
                if not entry_id:
                    raise MemoryFlowError("entry_id must not be empty")
                if entry_id in entries:
                    raise MemoryFlowError(f"entry already exists: {entry_id}")
        elif event_type == "propose":
            if entry_id is None:
                entry_id = uuid.uuid4().hex
            else:
                entry_id = str(entry_id).strip()
                if not entry_id:
                    raise MemoryFlowError("entry_id must not be empty")
                existing = entries.get(entry_id)
                if existing is not None:
                    # capture -> propose 是同一 ID 上的阶段推进，不允许改 kind。
                    kind = existing["kind"]
        else:
            if entry_id is None:
                raise MemoryFlowError(f"{event_type} requires entry_id")
            entry_id = str(entry_id).strip()
            existing = entries.get(entry_id)
            if existing is None:
                raise MemoryFlowError(f"unknown entry_id: {entry_id}")
            # 授权与事件记录一律使用条目真实 kind，防止调用方伪造成 fact 绕过。
            kind = existing["kind"]
            if event_type in ("confirm", "reject") and existing["stage"] != "candidate":
                raise MemoryFlowError("review requires a pending candidate")

        if entries.get(entry_id, {}).get("stage") == "superseded":
            if (event_type != "source" or set(payload) - {"agent_sources", "previous_import"}
                    or evidence is not None or fact_time != "unknown"):
                raise MemoryFlowError("superseded memory cannot be changed or restored")
        if event_type == "supersede":
            if evidence is not None or fact_time != "unknown":
                raise MemoryFlowError("supersede cannot modify the old evidence")
            self._check_replacement(entries, existing, payload)
            payload = dict(payload, scope=existing["scope"])

        grant = None
        if event_type == "confirm" and kind in ("decision", "agreement"):
            grant = self._consume_grant_for_entry(entry_id, grant_token, kind, event_type)
        elif event_type in ("supersede", "discard") and kind in ("decision", "agreement"):
            grant = self._consume_grant_for_entry(entry_id, grant_token, kind, event_type)

        scope = payload.get("scope")
        if not isinstance(scope, str) or not scope.strip():
            scope = "project"
        return self._append_raw(
            actor=actor,
            event_type=event_type,
            kind=kind,
            payload=payload,
            entry_id=entry_id,
            evidence=evidence,
            fact_time=fact_time,
            scope=scope.strip(),
            grant=grant,
            commit=commit,
            seq=None if history is None else (history[-1]["seq"] + 1 if history else 1),
        )

    # -- 投影 --------------------------------------------------------------

    def _project_events(self, events):
        entries = {}
        for event in events:
            event_type = event.get("type")
            if event_type in _INTERNAL_TYPES:
                continue
            if event_type not in EVENT_TYPES:
                continue
            entry_id = event.get("entry_id")
            if not isinstance(entry_id, str) or not entry_id:
                continue
            kind = event.get("kind") if event.get("kind") in KINDS else "fact"
            ts = _iso(event.get("ts"))
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            entry = entries.get(entry_id)
            if entry is None:
                entry = {
                    "entry_id": entry_id,
                    "kind": kind,
                    "scope": event.get("scope") or "project",
                    "stage": "captured",
                    "title": "",
                    "body": "",
                    "text": "",
                    "payload": {},
                    "evidence": None,
                    "fact_time": "unknown",
                    "actor": event.get("actor") or "",
                    "created_at": ts,
                    "updated_at": ts,
                    "last_active_at": ts,
                    "pinned": False,
                    "cite_count": 0,
                    "verify_count": 0,
                    "pool_source": None,
                    "needs_review_reason": None,
                    "superseded_by": None,
                    "discard_reason": None,
                    "seq": event["seq"],
                }
                entries[entry_id] = entry

            # Old clients may have appended late edits. Only retain source provenance.
            if entry["stage"] == "superseded":
                if event_type != "source":
                    continue
                for key in ("agent_sources", "previous_import"):
                    if key in payload:
                        entry["payload"][key] = payload[key]
                entry["seq"], entry["updated_at"] = event["seq"], ts
                continue
            for key, value in payload.items():
                if isinstance(key, str) and key.startswith("_"):
                    continue
                entry["payload"][key] = value
            title, body, text = _content_from_payload(entry["payload"])
            entry["title"], entry["body"], entry["text"] = title, body, text
            if isinstance(payload.get("pool_source"), dict):
                entry["pool_source"] = payload["pool_source"]
            if event.get("evidence") is not None:
                entry["evidence"] = event["evidence"]
            fact_time = event.get("fact_time")
            if fact_time not in (None, "", "unknown"):
                entry["fact_time"] = str(fact_time)
            if event_type in _STAGE_BY_TYPE:
                entry["stage"] = _STAGE_BY_TYPE[event_type]
            if event_type == "pin":
                entry["pinned"] = True
            elif event_type == "unpin":
                entry["pinned"] = False
            elif event_type == "cite":
                entry["cite_count"] += 1
            elif event_type == "verify":
                entry["verify_count"] += 1
            elif event_type == "supersede":
                entry["pinned"] = False
                replacement = (payload.get("superseded_by")
                               or payload.get("replacement_id")
                               or payload.get("new_entry_id"))
                if isinstance(replacement, str) and replacement.strip():
                    entry["superseded_by"] = replacement.strip()
            if event_type in _TOUCH_TYPES:
                entry["last_active_at"] = ts
            entry["updated_at"] = ts
            entry["seq"] = event["seq"]
        return entries

    def _evidence_review_reason(self, entry):
        if entry["stage"] != "active":
            return None
        for item in _evidence_files(entry.get("evidence")):
            rel = item.get("path")
            expected = item.get("sha256")
            if not isinstance(rel, str) or not rel.strip():
                return "invalid_evidence_path"
            if not isinstance(expected, str) or not expected.strip():
                return f"invalid_sha256:{rel}"
            try:
                path = _project_relative_path(self.project, rel)
            except MemoryFlowError:
                return f"invalid_path:{rel}"
            if path is None or not path.is_file():
                return f"missing:{rel}"
            try:
                actual = _sha256_file(path)
            except OSError:
                return f"unreadable:{rel}"
            if actual.lower() != expected.strip().lower():
                return f"sha256_changed:{rel}"
        return None

    def _should_retention_discard(self, entry, reference_now):
        # 只回收仍然“活着”的条目；rejected/superseded/discarded 是终态，
        # needs_review 需要人工核对，不能被静默回收。
        if entry["stage"] not in ("captured", "candidate", "active"):
            return False
        days = self.settings.get("retention_days", 30)
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            days = 30
        if entry["pinned"] or entry["cite_count"] or entry["verify_count"]:
            return False
        last_active = _parse_dt(entry["last_active_at"])
        return last_active < reference_now - timedelta(days=days)

    def _reset_index_file(self):
        _unlinked(self.index_path)
        if self.index_path.exists():
            if not self.index_path.is_file():
                raise MemoryFlowError("index.sqlite3 is not a regular file")
            try:
                self.index_path.unlink()
            except OSError as exc:
                raise MemoryFlowError("cannot replace memory index") from exc
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.index_path) + suffix)
            if sidecar.exists():
                try:
                    sidecar.unlink()
                except OSError:
                    pass

    def _write_index(self, entries, reference_now):
        self._reset_index_file()
        try:
            connection = sqlite3.connect(str(self.index_path))
        except sqlite3.Error as exc:
            raise MemoryFlowError("cannot open memory index") from exc
        fts5 = True
        try:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE entries (
                        entry_id TEXT PRIMARY KEY,
                        stage TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        scope TEXT,
                        actor TEXT,
                        title TEXT,
                        body TEXT,
                        text TEXT,
                        payload_json TEXT,
                        evidence_json TEXT,
                        fact_time TEXT,
                        created_at TEXT,
                        updated_at TEXT,
                        last_active_at TEXT,
                        pinned INTEGER NOT NULL DEFAULT 0,
                        cite_count INTEGER NOT NULL DEFAULT 0,
                        verify_count INTEGER NOT NULL DEFAULT 0,
                        pool_source_json TEXT,
                        needs_review_reason TEXT,
                        superseded_by TEXT,
                        discard_reason TEXT,
                        seq INTEGER NOT NULL
                    )
                    """
                )
                try:
                    connection.execute(
                        "CREATE VIRTUAL TABLE entries_fts USING fts5("
                        "entry_id UNINDEXED, title, body, text)"
                    )
                except sqlite3.OperationalError:
                    fts5 = False
                insert_sql = (
                    "INSERT INTO entries (entry_id, stage, kind, scope, actor, title, body, "
                    "text, payload_json, evidence_json, fact_time, created_at, updated_at, "
                    "last_active_at, pinned, cite_count, verify_count, pool_source_json, "
                    "needs_review_reason, superseded_by, discard_reason, seq) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                )
                ordered = sorted(
                    entries.values(),
                    key=lambda item: (item["last_active_at"], item["seq"]),
                    reverse=True,
                )
                for entry in ordered:
                    connection.execute(
                        insert_sql,
                        (
                            entry["entry_id"], entry["stage"], entry["kind"],
                            entry["scope"], entry["actor"], entry["title"],
                            entry["body"], entry["text"],
                            json.dumps(entry["payload"], ensure_ascii=False, sort_keys=True),
                            None if entry["evidence"] is None else json.dumps(
                                entry["evidence"], ensure_ascii=False, sort_keys=True),
                            entry["fact_time"], entry["created_at"],
                            entry["updated_at"], entry["last_active_at"],
                            1 if entry["pinned"] else 0,
                            entry["cite_count"], entry["verify_count"],
                            None if entry["pool_source"] is None else json.dumps(
                                entry["pool_source"], ensure_ascii=False, sort_keys=True),
                            entry["needs_review_reason"], entry["superseded_by"],
                            entry["discard_reason"], entry["seq"],
                        ),
                    )
                    if fts5:
                        connection.execute(
                            "INSERT INTO entries_fts (entry_id, title, body, text) "
                            "VALUES (?,?,?,?)",
                            (entry["entry_id"], entry["title"], entry["body"], entry["text"]),
                        )
        except sqlite3.Error as exc:
            raise MemoryFlowError("failed to rebuild memory index") from exc
        finally:
            connection.close()
        self._fts5_available = fts5
        return fts5

    @_serialized
    def rebuild_index(self, reference_now=None):
        return self._index(reference_now, force=True)

    def _index(self, reference_now=None, force=False):
        reference = self._now() if reference_now is None else _parse_dt(reference_now)
        self.settings = self._load_settings()
        _unlinked(self.events_dir)
        # Older cached projections may contain revived superseded entries.
        stamp = ["terminal-supersede-v1", self.settings["retention_days"]]
        for path in sorted(self.events_dir.glob("*.jsonl")):
            _unlinked(path)
            stat = path.stat()
            stamp.append([path.name, stat.st_size, stat.st_mtime_ns, stat.st_ino])
        signature = json.dumps(stamp)
        _unlinked(self.index_path)
        if self.index_path.is_file() and not force:
            try:
                with closing(sqlite3.connect(self.index_path.as_uri()+"?mode=ro", uri=True)) as db:
                    row = db.execute("SELECT signature,start,expiry,report FROM shared_cache_v1").fetchone()
                if row and row[0] == signature and _parse_dt(row[1]) <= reference and (not row[2] or reference <= _parse_dt(row[2])):
                    return dict(json.loads(row[3]), rebuilt_at=_iso(reference))
            except (sqlite3.Error, ValueError):
                pass
        events = self._load_events()
        entries = self._project_events(events)
        for entry in entries.values():
            reason = self._evidence_review_reason(entry)
            if reason and entry["stage"] == "active":
                entry["stage"] = "needs_review"
                entry["needs_review_reason"] = reason
            if entry["stage"] == "active" and self._should_retention_discard(entry, reference):
                entry["stage"] = "discarded"
                entry["discard_reason"] = "retention"
        fts5 = self._write_index(entries, reference)
        report = {
            "events": len(events),
            "entries": len(entries),
            "counts": _counts(entries),
            "fts5": fts5,
            "rebuilt_at": _iso(reference),
        }

        # Evidence can change independently of the event stream. Recheck it on each read.
        if not any(entry.get("evidence") for entry in entries.values()):
            expiries = [_parse_dt(e["last_active_at"]) + timedelta(days=self.settings["retention_days"])
                        for e in entries.values() if e["stage"] == "active" and not
                        (e["pinned"] or e["cite_count"] or e["verify_count"])]
            with closing(sqlite3.connect(self.index_path)) as db, db:
                db.execute("CREATE TABLE shared_cache_v1(signature,start,expiry,report)")
                db.execute("INSERT INTO shared_cache_v1 VALUES(?,?,?,?)",
                           (signature, _iso(reference), _iso(min(expiries)) if expiries else None, json.dumps(report)))
        return report

    @_serialized
    def indexed_counts(self):
        return self._index()["counts"]

    @contextmanager
    def locked_entries(self, *, include_pins=False, scope=None):
        """Hold task source versions stable while a checkpoint commits."""
        with _writer_lock(self):
            self._index()
            with closing(sqlite3.connect(self.index_path)) as db:
                db.row_factory = sqlite3.Row
                rows = db.execute(
                    "SELECT * FROM entries WHERE (scope LIKE 'task:%' AND (? IS NULL OR scope=?) "
                    "AND stage IN ('active','candidate')) OR (? AND scope='project' AND pinned=1 AND stage='active')",
                    (scope, scope, include_pins)
                )
                yield [self._row_to_entry(row) for row in rows]

    @_serialized
    def indexed_entries(self, pinned=False, *, scopes=None, active_only=False):
        report = self._index()
        with closing(sqlite3.connect(self.index_path)) as db:
            db.row_factory = sqlite3.Row
            filters, params = [], ()
            if pinned:
                filters.append("pinned=1 AND stage='active' AND scope='project'")
            if active_only:
                filters.append("stage='active'")
            if scopes is not None:
                params = tuple(scopes)
                if not params:
                    return report, []
                filters.append("scope IN (" + ",".join("?" for _ in params) + ")")
            sql = "SELECT * FROM entries"
            if filters:
                sql += " WHERE " + " AND ".join(filters)
            sql += " ORDER BY seq DESC" if pinned else " ORDER BY last_active_at DESC,seq DESC"
            return report, [self._row_to_entry(row) for row in db.execute(sql, params)]

    @_serialized
    def indexed_kind(self, entry_id):
        self._index()
        with closing(sqlite3.connect(self.index_path)) as db:
            row = db.execute("SELECT kind FROM entries WHERE entry_id=?", (entry_id,)).fetchone()
            return row[0] if row else None

    @_serialized
    def get_entry(self, entry_id):
        return self._project_events(self._load_events()).get(entry_id)

    def _row_to_entry(self, row):
        def decode(value, fallback):
            if value is None:
                return fallback
            try:
                return json.loads(value)
            except (TypeError, ValueError):
                return fallback

        return {
            "id": row["entry_id"],
            "entry_id": row["entry_id"],
            "stage": row["stage"],
            "kind": row["kind"],
            "scope": row["scope"],
            "actor": row["actor"],
            "title": row["title"],
            "body": row["body"],
            "text": row["text"],
            "payload": decode(row["payload_json"], {}),
            "evidence": decode(row["evidence_json"], None),
            "fact_time": row["fact_time"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_active_at": row["last_active_at"],
            "pinned": bool(row["pinned"]),
            "cite_count": row["cite_count"],
            "verify_count": row["verify_count"],
            "pool_source": decode(row["pool_source_json"], None),
            "needs_review_reason": row["needs_review_reason"],
            "superseded_by": row["superseded_by"],
            "discard_reason": row["discard_reason"],
            "seq": row["seq"],
        }

    @_serialized
    def query(self, stage=None, q="", limit=50, reference_now=None, *, scope=None):
        rebuilt = self._index(reference_now)
        stage_value = str(stage).strip() if stage else None
        search = str(q).strip() if q is not None else ""
        try:
            limit_value = int(limit)
        except (TypeError, ValueError) as exc:
            raise MemoryFlowError("limit must be an integer") from exc
        limit_value = max(1, min(limit_value, 1000))
        try:
            connection = sqlite3.connect(str(self.index_path))
            connection.row_factory = sqlite3.Row
        except sqlite3.Error as exc:
            raise MemoryFlowError("cannot open memory index") from exc
        try:
            rows = None
            if search:
                if rebuilt["fts5"] and _is_ascii(search):
                    match = _fts_query(search)
                    if match:
                        sql = (
                            "SELECT e.* FROM entries e WHERE e.entry_id IN "
                            "(SELECT entry_id FROM entries_fts WHERE entries_fts MATCH ?)"
                        )
                        params = [match]
                        if stage_value:
                            sql += " AND e.stage = ?"
                            params.append(stage_value)
                        if scope is not None:
                            sql += " AND e.scope = ?"
                            params.append(scope)
                        sql += " ORDER BY e.last_active_at DESC, e.seq DESC"
                        try:
                            rows = connection.execute(sql, params).fetchall()
                        except sqlite3.Error:
                            rows = None
                if rows is None or not rows:
                    pattern = _like_pattern(search)
                    sql = (
                        "SELECT * FROM entries WHERE ("
                        "title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\' OR "
                        "text LIKE ? ESCAPE '\\' OR payload_json LIKE ? ESCAPE '\\' OR "
                        "kind LIKE ? ESCAPE '\\' OR actor LIKE ? ESCAPE '\\')"
                    )
                    params = [pattern] * 6
                    if stage_value:
                        sql += " AND stage = ?"
                        params.append(stage_value)
                    if scope is not None:
                        sql += " AND scope = ?"
                        params.append(scope)
                    sql += " ORDER BY last_active_at DESC, seq DESC"
                    rows = connection.execute(sql, params).fetchall()
            else:
                sql = "SELECT * FROM entries"
                params = []
                if stage_value:
                    sql += " WHERE stage = ?"
                    params.append(stage_value)
                if scope is not None:
                    sql += (" AND " if stage_value else " WHERE ") + "scope = ?"
                    params.append(scope)
                sql += " ORDER BY last_active_at DESC, seq DESC"
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise MemoryFlowError("memory query failed") from exc
        finally:
            connection.close()
        entries = [self._row_to_entry(row) for row in rows]
        total = len(entries)
        entries = entries[:limit_value]
        return {
            "entries": entries,
            "items": entries,
            "total": total,
            "counts": rebuilt["counts"],
            "stage": stage_value,
            "q": search,
            "limit": limit_value,
            "fts5": rebuilt["fts5"],
            "reference_now": rebuilt["rebuilt_at"],
        }

    # -- 增量游标 ----------------------------------------------------------

    def _load_cursors(self):
        if not self.cursors_path.exists():
            self._cursors_wrapped = False
            return {}
        try:
            data = json.loads(self.cursors_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MemoryFlowError("cursors.json is not valid JSON") from exc
        if not isinstance(data, dict):
            raise MemoryFlowError("cursors.json must contain a JSON object")
        # 兼容早期迁移脚本的 {"readers": {...}} 包装格式。
        if (set(data) == {"readers"} and isinstance(data["readers"], dict)
                and not any(isinstance(data["readers"].get(k), int)
                            for k in ("seq", "last_seq", "cursor", "last_event_seq"))):
            self._cursors_wrapped = True
            return dict(data["readers"])
        self._cursors_wrapped = False
        return data

    def _write_cursors(self, cursors):
        payload = {"readers": cursors} if self._cursors_wrapped else cursors
        self._write_json(self.cursors_path, payload)

    def _scoped_events(self, scope):
        events = self._load_events()
        if scope is not None:
            # Review events may carry the default scope. The original entry owns the stream.
            owners = {}
            for event in events:
                if event.get("entry_id"):
                    owners.setdefault(event["entry_id"], event.get("scope") or "project")
            events = [event for event in events if owners.get(event.get("entry_id"), "project") == scope]
        return events

    @_serialized
    def events_after(self, scope, seq):
        """Metadata only. Do not advance another consumer's cursor."""
        events = [event for event in self._scoped_events(scope) if event["seq"] > seq]
        return [dict(seq=e["seq"], entry_id=e["entry_id"], kind=e["type"]) for e in events[:50]]

    @_serialized
    def feed(self, reader_id, advance=True, *, ack_seq=None, scope=None):
        reader = str(reader_id).strip()
        if not reader:
            raise MemoryFlowError("reader_id must not be empty")
        events = self._scoped_events(scope)
        cursors = self._load_cursors()
        current = cursors.get(reader)
        previous = 0
        if isinstance(current, dict):
            for key in ("seq", "last_seq", "cursor", "last_event_seq"):
                value = current.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    previous = max(0, value)
                    break
        latest = events[-1]["seq"] if events else 0
        if ack_seq is not None:
            if advance or type(ack_seq) is not int or not previous <= ack_seq <= latest:
                raise MemoryFlowError("ack_seq requires advance=false and a current event position")
            if ack_seq > previous:
                cursors[reader] = {"seq": ack_seq, "updated_at": _iso(self._now())}
                self._write_cursors(cursors)
            previous = ack_seq
        new_events = [event for event in events if event["seq"] > previous]
        next_cursor = new_events[-1]["seq"] if new_events else previous
        advanced = bool(advance and new_events)
        if advanced:
            cursors[reader] = {
                "seq": next_cursor,
                "updated_at": _iso(self._now()),
                "last_event_id": new_events[-1]["event_id"],
            }
            self._write_cursors(cursors)
        return {
            "reader_id": reader,
            "events": new_events,
            "items": new_events,
            "count": len(new_events),
            "cursor": next_cursor if advanced else previous,
            "next_cursor": next_cursor,
            "previous_cursor": previous,
            "latest_seq": latest,
            "advanced": advanced,
            "acknowledged": ack_seq,
        }

    # -- 独立版本管理 ------------------------------------------------------

    def _init_version_control(self):
        try:
            if self.settings.get("version_control") == "git":
                self._ensure_git_repo()
                self._git_commit("initialize memory flow")
        except Exception as exc:  # 降级：版本控制不可用不影响记忆写入
            self._vc_error = str(exc)

    def _run_git(self, args, *, cwd):
        git = shutil.which("git")
        if not git:
            raise MemoryFlowError("git executable is not available")
        environment = os.environ.copy()
        environment.setdefault("GIT_TERMINAL_PROMPT", "0")
        environment.setdefault("GIT_ASKPASS", "echo")
        try:
            return subprocess.run(
                [git, *args],
                stdin=subprocess.DEVNULL,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                env=environment,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise MemoryFlowError(f"git command failed: {exc}") from exc

    def _ensure_git_repo(self):
        git_dir = self.root / ".git"
        _unlinked(git_dir)
        if git_dir.exists():
            if not git_dir.is_dir():
                raise MemoryFlowError(".git exists but is not a local directory")
            return {"ok": True, "initialized": False}
        proc = self._run_git(["init", "-q"], cwd=self.root)
        if proc.returncode != 0:
            raise MemoryFlowError(f"git init failed: {_proc_error(proc)}")
        _unlinked(git_dir)
        if not git_dir.is_dir():
            raise MemoryFlowError("git init did not create a local repository")
        return {"ok": True, "initialized": True}

    def _git_commit(self, message):
        git_dir = self.root / ".git"
        try:
            _unlinked(git_dir)
            if not git_dir.is_dir():
                self._ensure_git_repo()
            # 关键安全边界：没有本地 .git 时绝不运行 add/commit，
            # 否则 Git 可能向上发现外层项目仓库。
            if not git_dir.is_dir():
                return {"mode": "git", "committed": False,
                        "error": "local git repository unavailable"}
            paths = []
            if self.settings_path.is_file():
                paths.append("settings.json")
            if any(self.events_dir.glob("*.jsonl")):
                paths.append("events")
            if not paths:
                return {"mode": "git", "committed": False, "reason": "no_tracked_files"}
            proc = self._run_git(["add", "-A", "--", *paths], cwd=self.root)
            if proc.returncode != 0:
                return {"mode": "git", "committed": False, "error": _proc_error(proc)}
            proc = self._run_git([
                "-c", "user.name=Workbench Memory",
                "-c", "user.email=memory@localhost",
                "-c", "commit.gpgsign=false",
                "commit", "-m", message, "--no-verify",
            ], cwd=self.root)
            if proc.returncode != 0:
                text = (proc.stdout + proc.stderr).lower()
                if "nothing to commit" in text or "no changes added" in text:
                    return {"mode": "git", "committed": False,
                            "reason": "nothing_to_commit"}
                return {"mode": "git", "committed": False, "error": _proc_error(proc)}
            head = self._run_git(["rev-parse", "HEAD"], cwd=self.root)
            commit = head.stdout.strip() if head.returncode == 0 else None
            return {"mode": "git", "committed": True, "commit": commit}
        except Exception as exc:
            return {"mode": "git", "committed": False, "error": str(exc)}

    def _snapshot(self, message):
        try:
            _unlinked(self.snapshots_dir)
            self.snapshots_dir.mkdir(parents=True, exist_ok=True)
            _unlinked(self.snapshots_dir)
            stamp = _iso(self._now()).replace("-", "").replace(":", "").replace("+", "Z")
            target = self.snapshots_dir / stamp
            if target.exists():
                target = self.snapshots_dir / f"{stamp}-{uuid.uuid4().hex[:8]}"
            target.mkdir(parents=True, exist_ok=False)
            if self.events_dir.is_dir():
                shutil.copytree(self.events_dir, target / "events")
            if self.settings_path.is_file():
                shutil.copy2(self.settings_path, target / "settings.json")
            manifest = {"created_at": _iso(self._now()), "message": message}
            (target / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return {
                "mode": "snapshot",
                "committed": True,
                "snapshot": target.relative_to(self.root).as_posix(),
            }
        except Exception as exc:
            return {"mode": "snapshot", "committed": False, "error": str(exc)}

    def _version_control_commit(self, message):
        mode = self.settings.get("version_control", "git")
        if mode == "git":
            return self._git_commit(message)
        if mode == "snapshot":
            return self._snapshot(message)
        return {"mode": "none", "committed": False}
