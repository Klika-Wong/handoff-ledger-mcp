"""共享池扫描、复制导入与脱敏导出（工单 2）。

共享池目录必须由调用方显式传入，默认与项目记忆完全隔离；导入只复制
条目正文与来源哈希，后续池文件变化不会影响已导入副本。导出前执行严格
的敏感信息扫描，命中绝对路径、密钥特征或邮箱时直接拒绝。
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import uuid

from .paths import is_link as _is_link_path, normalize_system_prefix

_ENTRY_SUFFIXES = frozenset({".json", ".md"})
_KINDS = frozenset({"fact", "decision", "agreement", "lesson", "risk", "preference"})

_SENSITIVE_PATTERNS = (
    ("windows_absolute_path", re.compile(r"(?i)(?<![A-Za-z])[A-Za-z]:[\\/]")),
    ("unix_absolute_path", re.compile(
        r"(?i)/(?:Users|home|root|etc|var|opt|tmp|mnt|Volumes|private|usr|bin|sbin|Library|System)/"
    )),
    ("api_key", re.compile(r"(?i)\bsk-[A-Za-z0-9_\-]*")),
    ("api_key_field", re.compile(r"(?i)\bapi[_-]?key\b")),
    ("token_field", re.compile(r"(?i)\b(?:access[_-]?token|token)\s*=")),
    ("password_field", re.compile(r"(?i)\b(?:password|passwd|pwd)\b")),
    ("secret_field", re.compile(r"(?i)\bsecret\b")),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
)


class PoolImportError(ValueError):
    """共享池扫描、导入或脱敏导出错误。"""


def _utcnow():
    return datetime.now(timezone.utc)


def _iso(value=None):
    value = value or _utcnow()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _unlinked(path):
    try:
        parts = (path, *path.parents)
    except (OSError, RuntimeError) as exc:
        raise PoolImportError(f"cannot inspect path: {path}") from exc
    for part in parts:
        try:
            if _is_link_path(part):
                raise PoolImportError(f"symlinks/junctions are not allowed: {part}")
        except OSError as exc:
            raise PoolImportError(f"cannot inspect path: {part}") from exc


def _is_link(path):
    try:
        return _is_link_path(path)
    except OSError:
        return True


def _is_entry_file(path):
    return path.suffix.lower() in _ENTRY_SUFFIXES


def _validated_pool_root(pool_root, *, create=False):
    try:
        root = Path(pool_root)
    except TypeError as exc:
        raise PoolImportError("invalid pool root") from exc
    if not root.is_absolute():
        root = root.absolute()
    root = normalize_system_prefix(root)
    _unlinked(root)
    if create and not root.exists():
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PoolImportError("cannot create pool root") from exc
        _unlinked(root)
    if not root.exists():
        raise PoolImportError("pool root does not exist")
    try:
        root = root.resolve(strict=True)
    except OSError as exc:
        raise PoolImportError("pool root is unavailable") from exc
    if not root.is_dir():
        raise PoolImportError("pool root must be a directory")
    _unlinked(root)
    return root


def _safe_rel(rel, *, allow_empty=False):
    if not isinstance(rel, str):
        raise PoolImportError("path must be a string")
    text = rel.strip().replace("\\", "/")
    if not text:
        if allow_empty:
            return Path(".")
        raise PoolImportError("path must not be empty")
    if "\x00" in text:
        raise PoolImportError("path contains a NUL byte")
    path = Path(text)
    windows = PureWindowsPath(text)
    if (path.is_absolute() or windows.is_absolute() or windows.drive
            or windows.root or ".." in path.parts or ".." in windows.parts):
        raise PoolImportError(f"path escapes pool root: {rel!r}")
    return path


def _resolve_in_pool(root, rel):
    path = _safe_rel(rel)
    candidate = root / path
    _unlinked(candidate)
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise PoolImportError(f"cannot resolve pool path: {rel!r}") from exc
    if not resolved.is_relative_to(root):
        raise PoolImportError(f"path escapes pool root: {rel!r}")
    return candidate


def _parse_front_matter(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    metadata = {}
    for index in range(1, len(lines)):
        line = lines[index]
        if line.strip() == "---":
            return metadata, "\n".join(lines[index + 1:])
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            metadata[key] = value
    return {}, text


def _first_heading(text):
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return ""


def _parse_entry_file(path, rel):
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise PoolImportError(f"cannot read pool entry: {rel}") from exc
    digest = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PoolImportError(f"pool entry is not UTF-8: {rel}") from exc
    suffix = path.suffix.lower()
    metadata = {}
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise PoolImportError(f"invalid JSON in pool entry: {rel}") from exc
        if isinstance(data, dict):
            title = data.get("title") or data.get("name") or path.stem
            kind = data.get("kind") or "fact"
            body = data.get("body")
            if body is None:
                body = data.get("content")
            if body is None:
                body = data.get("text")
            if body is None:
                body = ""
            if not isinstance(body, str):
                body = json.dumps(body, ensure_ascii=False)
            metadata = {
                key: value for key, value in data.items()
                if key not in ("title", "name", "kind", "body", "content", "text")
            }
        else:
            title = path.stem
            kind = "fact"
            body = json.dumps(data, ensure_ascii=False)
    else:
        front, rest = _parse_front_matter(text)
        title = front.get("title") or _first_heading(rest) or path.stem
        kind = front.get("kind") or "fact"
        body = rest.strip()
        metadata = dict(front)
    title = str(title).strip() or path.stem
    kind = str(kind).strip() or "fact"
    if kind not in _KINDS:
        raise PoolImportError(f"unsupported memory kind {kind!r} in pool entry: {rel}")
    return {
        "path": rel.as_posix() if isinstance(rel, Path) else str(rel),
        "name": path.name,
        "title": title,
        "kind": kind,
        "body": body,
        "metadata": metadata,
        "sha256": digest,
        "size": len(raw),
    }


def _walk_entry_files(directory):
    files = []
    try:
        children = sorted(directory.iterdir(), key=lambda item: item.name.lower())
    except OSError as exc:
        raise PoolImportError(f"cannot list pool directory: {directory}") from exc
    for child in children:
        if child.name.startswith("."):
            continue
        if _is_link(child):
            continue
        if child.is_dir():
            files.extend(_walk_entry_files(child))
        elif child.is_file() and _is_entry_file(child):
            files.append(child)
    return files


def scan_pool_tree(pool_root):
    """递归扫描分级文件夹，返回可直接交给前端渲染的树。"""
    root = _validated_pool_root(pool_root)

    def build(directory, rel):
        node = {
            "name": directory.name if rel.parts else root.name,
            "path": rel.as_posix() if rel.parts else "",
            "type": "folder",
            "children": [],
        }
        try:
            children = sorted(
                directory.iterdir(),
                key=lambda item: (not item.is_dir(), item.name.lower()),
            )
        except OSError as exc:
            raise PoolImportError(f"cannot list pool directory: {directory}") from exc
        for child in children:
            if child.name.startswith(".") or _is_link(child):
                continue
            child_rel = rel / child.name
            if child.is_dir():
                node["children"].append(build(child, child_rel))
            elif child.is_file() and _is_entry_file(child):
                try:
                    parsed = _parse_entry_file(child, child_rel)
                    node["children"].append({
                        "name": child.name,
                        "path": child_rel.as_posix(),
                        "type": "entry",
                        "kind": parsed["kind"],
                        "title": parsed["title"],
                        "body": parsed["body"],
                        "metadata": parsed["metadata"],
                        "sha256": parsed["sha256"],
                        "size": parsed["size"],
                    })
                except PoolImportError as exc:
                    node["children"].append({
                        "name": child.name,
                        "path": child_rel.as_posix(),
                        "type": "entry",
                        "error": str(exc),
                    })
        return node

    return build(root, Path())


def _unsafe_metadata(value):
    if isinstance(value, dict):
        return any(re.search(r"(?i)(token|authorization|cookie|key|password|passwd|secret)$", k)
                   or _unsafe_metadata(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_unsafe_metadata(item) for item in value)
    return bool(_sensitive_labels(value))


def import_to_project(pool_root, rel_paths, memory_flow, actor="user", *, source_scope=None, as_candidate=False):
    """把选中文件/文件夹下的条目复制导入记忆流。"""
    root = _validated_pool_root(pool_root)
    if not hasattr(memory_flow, "append_event"):
        raise PoolImportError("memory_flow must provide append_event()")
    if rel_paths is None:
        rel_paths = []
    if isinstance(rel_paths, str):
        rel_paths = [rel_paths]
    if not isinstance(rel_paths, (list, tuple)):
        raise PoolImportError("rel_paths must be a list of strings")

    selected = []
    seen = set()
    for rel in rel_paths:
        path = _resolve_in_pool(root, rel)
        if not path.exists():
            raise PoolImportError(f"pool path not found: {rel}")
        if path.is_dir():
            candidates = _walk_entry_files(path)
        elif path.is_file() and _is_entry_file(path):
            candidates = [path]
        else:
            raise PoolImportError(f"not a JSON/MD memory entry: {rel}")
        for candidate in candidates:
            try:
                candidate_rel = candidate.relative_to(root).as_posix()
            except ValueError as exc:
                raise PoolImportError("pool path escapes root") from exc
            if candidate_rel not in seen:
                seen.add(candidate_rel)
                selected.append((candidate, candidate_rel))

    # 先全部解析，避免某个坏文件导致前面的条目已经半途写入。
    parsed = []
    for path, rel in selected:
        if _is_link(path):
            raise PoolImportError(f"symlink pool entry is not allowed: {rel}")
        item = _parse_entry_file(path, Path(rel))
        if as_candidate and (_sensitive_labels(item["title"], item["body"], item["path"])
                             or re.search(r'''(?i)["']?(?:access[_-]?token|token|authorization|cookie)["']?\s*[:=]''',
                                          item["body"])
                             or _unsafe_metadata(item["metadata"])):
            raise PoolImportError("pool entry requires sanitization")
        parsed.append(item)

    imported = []
    for item in parsed:
        payload = {
            "title": item["title"],
            "body": item["body"],
            "text": item["body"],
            "pool_source": {
                **({"scope": source_scope} if source_scope else {}),
                "path": item["path"],
                "sha256": item["sha256"],
            },
            "source_format": Path(item["path"]).suffix.lower(),
        }
        if item["metadata"] and not as_candidate:
            payload["pool_metadata"] = item["metadata"]
        event = memory_flow.append_event(
            actor=actor,
            event_type="propose" if as_candidate else "import",
            kind=item["kind"],
            payload=payload,
            fact_time="unknown" if as_candidate else str(item["metadata"].get("fact_time") or "unknown"),
        )
        imported.append({
            "entry_id": event["entry_id"],
            "path": item["path"],
            "sha256": item["sha256"],
            "kind": item["kind"],
            "title": item["title"],
        })
    return {
        "pool_root": str(root),
        "imported": imported,
        "count": len(imported),
        "paths": [item["path"] for item in imported],
    }


def _entry_text(entry, keys):
    for key in keys:
        if key in entry and entry[key] is not None:
            value = entry[key]
            if isinstance(value, str):
                if value:
                    return value
                continue
            return json.dumps(value, ensure_ascii=False)
    return ""


def _sensitive_labels(*texts):
    labels = []
    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        for label, pattern in _SENSITIVE_PATTERNS:
            if pattern.search(text) and label not in labels:
                labels.append(label)
    return labels


def export_to_pool(entry, pool_root, folder, *, exclusive=False):
    """对条目做严格脱敏检查后写入共享池分级文件夹。"""
    if not isinstance(entry, dict):
        raise PoolImportError("entry must be a dict")
    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
    title = _entry_text(entry, ("title", "name")) or _entry_text(payload, ("title", "name"))
    body = (_entry_text(entry, ("body", "text", "content"))
            or _entry_text(payload, ("body", "text", "content")))
    title = title.strip() or "记忆条目"
    body = body.strip()
    kind = str(entry.get("kind") or payload.get("kind") or "fact").strip() or "fact"
    if kind not in _KINDS:
        raise PoolImportError(f"unsupported memory kind: {kind!r}")

    labels = _sensitive_labels(title, body)
    if labels:
        raise PoolImportError(
            "export rejected: sensitive content detected (" + ", ".join(labels) + ")"
        )

    root = _validated_pool_root(pool_root, create=True)
    folder_rel = _safe_rel(folder, allow_empty=True) if folder is not None else Path(".")
    target_dir = root / folder_rel
    _unlinked(target_dir)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PoolImportError("cannot create export folder") from exc
    _unlinked(target_dir)
    try:
        resolved_dir = target_dir.resolve(strict=True)
    except OSError as exc:
        raise PoolImportError("export folder is unavailable") from exc
    if not resolved_dir.is_relative_to(root):
        raise PoolImportError("export folder escapes pool root")

    base = str(entry.get("entry_id") or entry.get("id") or "").strip()
    if base:
        base = re.sub(r"[^A-Za-z0-9_.-]+", "-", base).strip("-._") or "entry"
    else:
        base = re.sub(r"[^A-Za-z0-9_.-]+", "-", title).strip("-._") or "entry"
        suffix = hashlib.sha256((title + "\n" + body).encode("utf-8")).hexdigest()[:8]
        base = f"{base}-{suffix}"
    if len(base) > 80:
        base = base[:80]
    filename = base + ".json"
    target = target_dir / filename
    _unlinked(target)
    if target.exists() and target.is_symlink():
        raise PoolImportError("refusing to write through symlink")

    data = {
        "title": title,
        "kind": kind,
        "body": body,
        "exported_at": _iso(),
        "source_entry_id": entry.get("entry_id") or entry.get("id"),
    }
    if entry.get("harness_sources"):
        data["harness_sources"] = sorted({s for s in entry["harness_sources"]
                                         if isinstance(s,str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9 -]{0,40}",s)})
    raw = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    temporary = target.with_name(f".{filename}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(raw)
        if exclusive:
            os.link(temporary, target)
        else:
            os.replace(temporary, target)
    except OSError as exc:
        raise PoolImportError("cannot write pool export") from exc
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass
    return {
        "ok": True,
        "path": target.relative_to(root).as_posix(),
        "folder": folder_rel.as_posix() if folder_rel.parts else "",
        "sha256": digest,
        "pool_root": str(root),
    }
