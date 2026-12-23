"""Dependency-free evidence manifests for a project's explicitly allowlisted files.

Public API
----------
build_manifest(project, relative_paths, max_bytes=1048576) -> dict
verify_manifest(project, manifest) -> dict

CLI
---
python evidence.py manifest --project <dir> <file> [<file> ...]
python evidence.py verify   --project <dir> <manifest.json>

Only the Python standard library is used.  Manifests record path/size/sha256
and never file content.  Every path is validated conservatively: traversal,
absolute paths, ADS/device syntax, Windows trailing dots/spaces, reserved
device names, sensitive files/directories and symlinks are all rejected.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import unicodedata

__all__ = ["EvidenceError", "build_manifest", "verify_manifest", "SCHEMA"]

SCHEMA = 1
_CHUNK = 64 * 1024
_SNIFF_LIMIT = 2 * 1024 * 1024  # binary scan covers this much of a file

# Directory names (case-folded, exact) that may never be part of a path.
_FORBIDDEN_DIRS = frozenset(
    {
        ".git", ".handoff-ledger", ".workbench-connector", ".workbench-memory",
        ".model-desk", ".env", ".workbench-review", ".workbuddy", ".codex",
        ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".npm", ".config",
        ".cache", ".local", ".gnupg2", ".pki", ".vscode", ".idea",
        "secrets", "credentials", "private", "private_keys",
    }
)
# Exact file names (case-folded) that may never be allowlisted.
_FORBIDDEN_FILES = frozenset(
    {
        ".env", ".netrc", "_netrc", ".git-credentials", ".pgpass", ".npmrc",
        ".pypirc", ".htpasswd", ".dockerconfigjson", "credentials", "credentials.json",
        "secrets.json", "token.json", "session.json", "auth.json", "cookies.txt",
        "shadow", "passwd",
    }
)
# Case-insensitive name suffixes that mark credential / key / token / session.
_SENSITIVE_SUFFIXES = (
    ".env", ".log", ".session", ".token", ".secret", ".secrets", ".credentials",
    ".credential", ".auth", ".pem", ".key", ".passwd", ".pgpass", ".kdbx",
)
# Case-insensitive substrings that mark credential / key / token / session files.
_SENSITIVE_SUBSTRINGS = (
    "credential", "secret", "token", "session", "apikey", "api_key", "api-key",
    "private_key", "privatekey", "private-key", "passwd", "password",
)
# Extensions that may hold key material or binary payloads.
_FORBIDDEN_EXTS = frozenset(
    {
        ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".crt", ".cer",
        ".der", ".db", ".sqlite", ".sqlite3", ".kdbx", ".log", ".env",
        ".session", ".token", ".cookies", ".ovpn", ".ppk",
    }
)
# Explicit plain-text source/document allowlist.  Deliberately excludes
# .log, .env, session/token/runtime config extensions.
_TEXT_EXTS = frozenset(
    {
        ".txt", ".md", ".markdown", ".rst", ".text",
        ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
        ".json", ".jsonl", ".toml", ".ini", ".cfg", ".conf",
        ".yaml", ".yml", ".xml", ".csv", ".tsv",
        ".html", ".htm", ".vue", ".css", ".scss", ".sh", ".bash", ".ps1", ".bat", ".cmd",
        ".c", ".h", ".cc", ".cpp", ".hpp", ".java", ".go", ".rs", ".rb", ".lua",
        ".sql", ".diff", ".patch",
    }
)
# Windows reserved device names (stored with or without extension).
_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {"com%d" % i for i in range(1, 10)}
    | {"lpt%d" % i for i in range(1, 10)}
)
_BIDI_CONTROLS = frozenset(
    "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f"
)


class EvidenceError(Exception):
    """Rejected input with a stable category for receipt coverage."""

    def __init__(self, message: str, *, reason: str = "invalid_path"):
        super().__init__(message)
        self.reason = reason


# --------------------------------------------------------------------------- #
# Path helpers
# --------------------------------------------------------------------------- #
def _canonical_project(project):
    if not isinstance(project, (str, os.PathLike)):
        raise EvidenceError("project must be a path")
    try:
        raw = os.fspath(project)
    except TypeError:
        raise EvidenceError("project must be a path") from None
    if isinstance(raw, bytes):
        raise EvidenceError("project must be a text path")
    if not raw or not os.path.isdir(raw):
        raise EvidenceError("project is not an existing directory")
    if os.path.islink(raw):
        raise EvidenceError("project must not be a symlink")
    resolved = os.path.realpath(os.path.abspath(raw))
    if not os.path.isdir(resolved):
        raise EvidenceError("project is not an existing directory")
    return resolved


def _normalize_relative(rel):
    """Return a canonical POSIX-style relative path or raise EvidenceError."""
    if not isinstance(rel, str) or not rel.strip():
        raise EvidenceError("path must be a non-empty string")
    for ch in rel:
        code = ord(ch)
        if code < 32 or code == 127 or 0xD800 <= code <= 0xDFFF:
            raise EvidenceError("path contains control characters")
        if ch in _BIDI_CONTROLS:
            raise EvidenceError("path contains bidirectional control characters")
    text = unicodedata.normalize("NFC", rel)
    if text != text.strip():
        # Windows silently drops trailing dots/spaces; reject instead.
        raise EvidenceError("path has surrounding whitespace")
    if ":" in text or "\x00" in text:
        raise EvidenceError("drive/stream syntax is not allowed")
    if os.path.isabs(text) or text.startswith(("/", "\\")):
        raise EvidenceError("absolute paths are not allowed")
    parts = []
    for part in text.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise EvidenceError("path traversal is not allowed")
        if part != part.strip():
            raise EvidenceError("path segment has surrounding whitespace")
        if part.endswith((".", " ")):
            raise EvidenceError("path segment with trailing dot/space is not allowed")
        parts.append(part)
    if not parts:
        raise EvidenceError("path must name a file")
    return "/".join(parts)


def _check_sensitive(rel):
    lowered = unicodedata.normalize("NFC", rel).casefold()
    segs = lowered.split("/")
    for index, part in enumerate(segs):
        folded = part.rstrip(". ")
        if not folded:
            raise EvidenceError("malformed path segment")
        if folded in _FORBIDDEN_DIRS or folded in _RESERVED_NAMES:
            raise EvidenceError("path is in a restricted directory: %s" % folded, reason="sensitive")
    name = segs[-1].rstrip(". ")
    if not name:
        raise EvidenceError("malformed file name")
    stem = name.split(".", 1)[0]
    if name in _FORBIDDEN_FILES or stem in _RESERVED_NAMES or name in _RESERVED_NAMES:
        raise EvidenceError("sensitive file name is not allowed: %s" % name, reason="sensitive")
    flat = name.replace("-", "_").replace(" ", "_")
    if "env" in flat.split("."):
        raise EvidenceError("sensitive file name is not allowed: %s" % name, reason="sensitive")
    for suffix in _SENSITIVE_SUFFIXES:
        if name.endswith(suffix):
            raise EvidenceError("sensitive file name is not allowed: %s" % name, reason="sensitive")
    for marker in _SENSITIVE_SUBSTRINGS:
        if marker in flat:
            raise EvidenceError("sensitive file name is not allowed: %s" % name, reason="sensitive")
    ext = os.path.splitext(name)[1]
    if ext in _FORBIDDEN_EXTS:
        raise EvidenceError("restricted file type is not allowed: %s" % ext, reason="unsupported_type")
    return ext


def _check_text_extension(rel, *, receipt=False):
    """Only ordinary source/document text extensions are allowlisted."""
    # A root ignore rule can change what Git reports. Hash it for quick
    # handoffs only. Context readers and formal allowlists keep their policy.
    if receipt and rel == ".gitignore":
        return
    ext = os.path.splitext(rel.rsplit("/", 1)[-1].rstrip(". "))[1]
    if ext not in _TEXT_EXTS:
        raise EvidenceError("unsupported file type is not allowed: %s" % rel, reason="unsupported_type")


def _is_link(path):
    if os.path.islink(path):
        return True
    checker = getattr(os.path, "isjunction", None)
    if checker is not None:
        try:
            if checker(path):
                return True
        except OSError:
            return True
    return False


def _resolve_inside(project, rel, *, receipt=False):
    """Resolve `rel` under `project`, rejecting symlink/junction escapes.

    The final resolved path is re-validated against sensitive names so that a
    link target cannot smuggle a denied path past the lexical checks.
    """
    lexical = os.path.join(project, *rel.split("/"))
    component = project
    for part in rel.split("/"):
        component = os.path.join(component, part)
        if _is_link(component):
            raise EvidenceError("symbolic links are not allowed: %s" % rel)
    real = os.path.realpath(lexical)
    prefix = project + os.sep
    if real != project and not real.startswith(prefix):
        raise EvidenceError("path escapes the project: %s" % rel)
    if not os.path.lexists(real):
        raise EvidenceError("file does not exist: %s" % rel, reason="missing")
    if _is_link(real) or _is_link(lexical):
        raise EvidenceError("symbolic links are not allowed: %s" % rel)
    if not os.path.isfile(real):
        raise EvidenceError("not a regular file: %s" % rel, reason="missing")
    # Re-check the resolved location: no link anywhere on the real parent chain.
    cursor = real
    while True:
        parent = os.path.dirname(cursor)
        if parent == cursor:
            raise EvidenceError("path escapes the project: %s" % rel)
        if _is_link(parent):
            raise EvidenceError("symbolic links are not allowed: %s" % rel)
        if parent == project:
            break
        cursor = parent
    relative_real = os.path.relpath(real, project).replace(os.sep, "/")
    _check_sensitive(relative_real)
    _check_text_extension(relative_real, receipt=receipt)
    return real


def _sniff_bytes(rel, sample):
    """Reject binary payloads; raises EvidenceError without echoing content."""
    if not sample:
        return
    if b"\x00" in sample:
        raise EvidenceError("file is not text: %s" % rel, reason="binary")
    control = sum(1 for b in sample if b < 9 or 13 < b < 32)
    if control:
        raise EvidenceError("file is not text: %s" % rel, reason="binary")


def _hash_file(path, rel, max_bytes):
    """Hash one file, verifying size stays stable across the read."""
    stat_a = os.stat(path)
    if not stat.S_ISREG(stat_a.st_mode):
        raise EvidenceError("not a regular file: %s" % rel, reason="missing")
    if stat_a.st_size > max_bytes:
        raise EvidenceError("file exceeds max_bytes: %s" % rel, reason="too_large")
    digest = hashlib.sha256()
    total = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise EvidenceError("file exceeds max_bytes: %s" % rel, reason="too_large")
            _sniff_bytes(rel, chunk)
            digest.update(chunk)
    stat_b = os.stat(path)
    if (
        stat_b.st_size != stat_a.st_size
        or stat_b.st_mtime_ns != stat_a.st_mtime_ns
        or stat_b.st_ino != stat_a.st_ino
        or total != stat_b.st_size
    ):
        raise EvidenceError("file changed while reading: %s" % rel, reason="unstable")
    return total, digest.hexdigest()


def _windows_volume_alias(root, recorded, current):
    """Compare both Windows serial formats on a single live directory handle.

    Old CPython used BY_HANDLE_FILE_INFORMATION. Newer versions can use
    FILE_ID_INFO. Never accept a guessed or truncated serial on its own.
    """
    if os.name != "nt" or recorded[1] != current[1]:
        return False
    import ctypes as c
    from ctypes import wintypes as w

    class Legacy(c.Structure):
        _fields_ = [("attributes", w.DWORD), ("times", w.FILETIME * 3),
                    ("volume", w.DWORD), ("size", w.DWORD * 2), ("links", w.DWORD),
                    ("high", w.DWORD), ("low", w.DWORD)]

    class Modern(c.Structure):
        _fields_ = [("volume", c.c_uint64), ("identifier", c.c_ubyte * 16)]

    kernel = c.WinDLL("kernel32")
    open_dir = kernel.CreateFileW
    open_dir.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    open_dir.restype = w.HANDLE
    handle = open_dir(root, 0, 7, None, 3, 0x02000000, None)  # OPEN_EXISTING, BACKUP_SEMANTICS
    if handle in (None, w.HANDLE(-1).value):
        return False
    try:
        old, new = Legacy(), Modern()
        if not kernel.GetFileInformationByHandle(w.HANDLE(handle), c.byref(old)):
            return False
        if not kernel.GetFileInformationByHandleEx(w.HANDLE(handle), 18, c.byref(new), c.sizeof(new)):
            return False
        old_id = (old.high << 32) | old.low
        new_id = int.from_bytes(bytes(new.identifier), "little")
        return (old_id == new_id == current[1]
                and {old.volume, new.volume} == {current[0], recorded[0]})
    except (AttributeError, OSError):
        return False
    finally:
        kernel.CloseHandle(w.HANDLE(handle))


def _project_id(project, stat_result):
    return {
        "path": project,
        "dev_ino": [stat_result.st_dev, stat_result.st_ino],
    }


def _validate_rel(rel, *, receipt=False):
    _check_sensitive(rel)
    _check_text_extension(rel, receipt=receipt)


def _fold_path(rel):
    """Case/dot/space-folded form of a relative path, to detect aliases."""
    return "/".join(part.rstrip(". ").casefold() for part in rel.split("/"))


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def build_manifest(project, relative_paths, max_bytes=1048576, *, receipt=False):
    """Build a deterministic manifest for an explicit file allowlist."""
    root = _canonical_project(project)
    if isinstance(relative_paths, (str, bytes, os.PathLike)):
        relative_paths = [relative_paths]
    try:
        items = list(relative_paths)
    except TypeError:
        raise EvidenceError("relative_paths must be an iterable of paths") from None
    if not items:
        raise EvidenceError("at least one file is required")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise EvidenceError("max_bytes must be a positive integer")

    # alias -> (canonical spelling, resolved path)
    seen = {}
    for item in items:
        rel = _normalize_relative(item)
        _validate_rel(rel, receipt=receipt)
        real = _resolve_inside(root, rel, receipt=receipt)
        alias = _fold_path(rel)
        if alias in seen:
            if seen[alias][0] == rel:
                continue
            # Windows folds case/dots/spaces, so spellings may denote one file.
            raise EvidenceError("duplicate path alias is not allowed: %s" % rel)
        seen[alias] = (rel, real)

    files = []
    for alias in sorted(seen, key=lambda item: seen[item][0]):
        rel, real = seen[alias]
        size, sha = _hash_file(real, rel, max_bytes)
        files.append({"path": rel, "size": size, "sha256": sha})

    return {
        "schema": SCHEMA,
        "project": _project_id(root, os.stat(root)),
        "max_bytes": max_bytes,
        "files": files,
    }


def _require(condition, message):
    if not condition:
        raise EvidenceError(message)


def _valid_hex_sha(value):
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def verify_manifest(project, manifest, *, receipt=False):
    """Re-verify a manifest against current files.  Hashes are recomputed."""
    root = _canonical_project(project)
    _require(isinstance(manifest, dict), "manifest must be an object")
    _require(set(manifest) == {"schema", "project", "max_bytes", "files"}, "manifest has unexpected keys")
    schema = manifest.get("schema")
    _require(_is_int(schema) and schema == SCHEMA, "schema mismatch")
    max_bytes = manifest.get("max_bytes")
    if not _is_int(max_bytes) or max_bytes <= 0:
        raise EvidenceError("manifest max_bytes is invalid")

    recorded = manifest.get("project")
    _require(isinstance(recorded, dict), "manifest project is malformed")
    _require(set(recorded) == {"path", "dev_ino"}, "manifest project is malformed")
    _require(recorded.get("path") == root, "project path mismatch")
    current = _project_id(root, os.stat(root))
    dev_ino = recorded.get("dev_ino")
    _require(
        isinstance(dev_ino, list)
        and len(dev_ino) == 2
        and all(_is_int(part) for part in dev_ino),
        "manifest project is malformed",
    )
    if dev_ino != current["dev_ino"] and not _windows_volume_alias(root, dev_ino, current["dev_ino"]):
        raise EvidenceError("project identity mismatch")
    entries = manifest.get("files")
    _require(isinstance(entries, list) and entries, "manifest files must be a non-empty list")

    expected = {}
    seen_alias = set()
    for entry in entries:
        _require(isinstance(entry, dict), "malformed file entry")
        _require(set(entry) == {"path", "size", "sha256"}, "malformed file entry")
        rel = entry.get("path")
        _require(isinstance(rel, str), "malformed file entry path")
        _require(rel == _normalize_relative(rel), "file entry path is not canonical")
        _require(rel not in expected, "duplicate file entry")
        alias = _fold_path(rel)
        _require(alias not in seen_alias, "duplicate file entry alias")
        seen_alias.add(alias)
        _validate_rel(rel, receipt=receipt)
        size = entry.get("size")
        _require(_is_int(size) and 0 <= size <= max_bytes, "malformed file entry size")
        _require(_valid_hex_sha(entry.get("sha256")), "malformed file entry sha256")
        expected[rel] = entry

    _require(list(expected) == sorted(expected), "manifest files are not in canonical order")

    problems = []
    for rel in sorted(expected):
        entry = expected[rel]
        try:
            real = _resolve_inside(root, rel, receipt=receipt)
            actual_size, actual_sha = _hash_file(real, rel, max_bytes)
        except EvidenceError as exc:
            problems.append({"path": rel, "reason": str(exc)})
            continue
        if actual_size != entry["size"]:
            problems.append({"path": rel, "reason": "size mismatch"})
        elif actual_sha != entry["sha256"]:
            problems.append({"path": rel, "reason": "sha256 mismatch"})

    return {
        "ok": not problems,
        "project": root,
        "checked": len(expected),
        "problems": problems,
    }


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


def _run_verify(args):
    try:
        handler = open(args.manifest, "r", encoding="utf-8")
    except OSError:
        _emit({"ok": False, "error": "manifest file is not readable"})
        return 2
    try:
        with handler as handle:
            manifest = json.load(handle)
        result = verify_manifest(args.project, manifest)
    except EvidenceError as exc:
        _emit({"ok": False, "error": str(exc)})
        return 2
    except ValueError:
        _emit({"ok": False, "error": "manifest is not valid JSON"})
        return 2
    _emit(result)
    return 0 if result["ok"] else 2


def main(argv=None):
    parser = argparse.ArgumentParser(prog="evidence", description="Project file evidence manifests")
    sub = parser.add_subparsers(dest="command", required=True)

    p_manifest = sub.add_parser("manifest", help="build a manifest")
    p_manifest.add_argument("--project", required=True)
    p_manifest.add_argument("--max-bytes", type=int, default=1048576)
    p_manifest.add_argument("files", nargs="+")

    p_verify = sub.add_parser("verify", help="verify a manifest file")
    p_verify.add_argument("--project", required=True)
    p_verify.add_argument("manifest")

    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            _emit(build_manifest(args.project, args.files, max_bytes=args.max_bytes))
            return 0
        return _run_verify(args)
    except EvidenceError as exc:
        _emit({"ok": False, "error": str(exc)})
        return 2
    except (OSError, ValueError, TypeError):
        _emit({"ok": False, "error": "operation failed"})
        return 2


if __name__ == "__main__":
    sys.exit(main())
