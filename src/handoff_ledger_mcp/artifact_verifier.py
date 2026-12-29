"""Operator-selected, one-shot verification of exact published team artifacts.

Supports the built-in json-object/v1 worker plus operator-allowlisted local
verifiers declared outside the project in <home>/verifiers.json. This is process
separation, not an OS sandbox. Authorization/control are operator CLI APIs,
never MCP tools.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from . import paths
from .peer_context import digest

VERIFIER = "json-object"
VERIFIER_VERSION = "1"
VERIFIER_MANIFEST = "verifiers.json"
MANIFEST_LIMIT = 65536
INPUT_LIMIT = 64000
OUTPUT_LIMIT = 4096
POLL_SECONDS = 0.05
_RESULTS = {"valid_json_object", "invalid_json", "not_object", "depth_limit", "input_limit"}
_VERIFIER_ID = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_SAFE_REASON = re.compile(r"^[a-z0-9_.-]{1,64}$")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS artifact_verifications(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
        run TEXT NOT NULL, task TEXT NOT NULL, artifact_version INTEGER NOT NULL,
        artifact_digest TEXT NOT NULL, artifact_sha256 TEXT NOT NULL,
        verifier TEXT NOT NULL, verifier_version TEXT NOT NULL, timeout_seconds INTEGER NOT NULL,
        authorized_at REAL NOT NULL, revoked_at REAL, cancelled_at REAL,
        state TEXT NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL,
        started_at REAL, deadline_at REAL, ended_at REAL, output_bytes INTEGER NOT NULL DEFAULT 0)""")
    db.execute("""CREATE INDEX IF NOT EXISTS artifact_verifications_run
        ON artifact_verifications(run,task,seq)""")


@contextmanager
def _connect(ex):
    with ex.connect() as db:
        # A blocked ledger must not prevent the supervisor from killing its worker.
        db.execute("PRAGMA busy_timeout=50")
        yield db


def _board(db, run):
    row = db.execute("SELECT board FROM teams WHERE id=?", (run,)).fetchone()
    if row is None:
        raise ValueError("unknown team run")
    return json.loads(row["board"])


def _row(db, ident):
    row = db.execute("SELECT * FROM artifact_verifications WHERE id=?", (ident,)).fetchone()
    if row is None:
        raise ValueError("unknown verification receipt")
    return dict(row)


def _binding(work):
    data = work["artifact"].encode("utf-8")
    item_digest = digest({key: work[key] for key in ("id", "artifact", "evidence")})
    if len(data) > INPUT_LIMIT or item_digest != work["digest"]:
        raise ValueError("artifact exceeds limit or has an inconsistent digest")
    return work["version"], item_digest, hashlib.sha256(data).hexdigest()


def _matches(row, board):
    try:
        return _binding(board["work"][row["task"]]) == (
            row["artifact_version"], row["artifact_digest"], row["artifact_sha256"])
    except (KeyError, TypeError, ValueError):
        return False


def _view(row, board):
    result = dict(row)
    result["stale"] = not _matches(row, board)
    result["status"] = row["outcome"]
    reason = row["reason"]
    if result["stale"]:
        result["status"], reason = "not_run", "artifact_changed"
    elif row["revoked_at"] is not None:
        result["status"], reason = "not_run", "revoked"
    elif row["cancelled_at"] is not None and row["outcome"] == "verified":
        result["status"], reason = "not_run", "cancelled"
    elif row["state"] == "running" and time.time() >= row["deadline_at"]:
        result["status"], reason = "failed", "deadline_expired"
    result.update(effective_reason=reason, operator_acceptance="not_granted",
                  isolation="separate_process_not_os_sandbox")
    return result


def summary(db, run, board):
    """Latest operator selection per artifact; computed inside the board read snapshot."""
    result = {}
    for task in board["work"]:
        row = db.execute("""SELECT * FROM artifact_verifications
            WHERE run=? AND task=? ORDER BY seq DESC LIMIT 1""", (run, task)).fetchone()
        result[task] = (_view(dict(row), board) if row else
                        dict(status="not_run", effective_reason="not_authorized",
                             operator_acceptance="not_granted"))
    return result


def read(ex, ident):
    with ex.connect() as db:
        db.execute("BEGIN")
        row = _row(db, ident)
        return _view(row, _board(db, row["run"]))


def history(ex, run, *, before=None):
    """At most 50 receipts, newest first. Use the last seq as the next before cursor."""
    if before is not None and (type(before) is not int or before < 1):
        raise ValueError("before must be a positive receipt sequence")
    with ex.connect() as db:
        db.execute("BEGIN")
        board = _board(db, run)
        rows = db.execute("""SELECT * FROM artifact_verifications
            WHERE run=? AND (? IS NULL OR seq<?) ORDER BY seq DESC LIMIT 50""",
                          (run, before, before))
        return [_view(dict(row), board) for row in rows]


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _check_safe_regular_file(
    path: Path, project_root: Path, label: str, *, reject_hardlinks: bool = True
) -> Path:
    if paths.is_link(path):
        raise ValueError(f"{label} must not be a symlink or junction")
    if paths.is_link(path.parent):
        raise ValueError(f"{label} parent directory must not be a symlink or junction")
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ValueError(f"{label} not found") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{label} must be a regular file")
    if reject_hardlinks and info.st_nlink != 1:
        raise ValueError(f"{label} must not be hardlinked")
    resolved = path.resolve(strict=True)
    if resolved == project_root or resolved.is_relative_to(project_root):
        raise ValueError(f"{label} must live outside the project repository")
    return resolved


def _manifest_path(project: Path, home=None) -> Path:
    project_root = project.resolve()
    home_dir = paths.resolve_home(home)
    if paths.is_link(home_dir):
        raise ValueError("verifier home directory must not be a symlink or junction")
    resolved_home = home_dir.resolve(strict=False)
    if resolved_home == project_root or resolved_home.is_relative_to(project_root):
        raise ValueError("verifier manifest home must live outside the project repository")
    return home_dir / VERIFIER_MANIFEST


def _parse_verifier_entry(name: str, entry: dict, project_root: Path) -> dict:
    if not isinstance(name, str) or not _VERIFIER_ID.fullmatch(name) or name == VERIFIER:
        raise ValueError("invalid verifier identifier")
    if not isinstance(entry, dict) or not {"executable"} <= set(entry) or set(entry) - {
        "executable", "args", "timeout", "sha256"
    }:
        raise ValueError(f"invalid manifest entry for verifier {name}")
    raw_exe = entry["executable"]
    if not isinstance(raw_exe, str) or not raw_exe or len(raw_exe) > 512 or any(
        ch in raw_exe for ch in ("\x00", "\r", "\n")
    ):
        raise ValueError(f"invalid executable path for verifier {name}")
    exe_path = Path(raw_exe)
    if not exe_path.is_absolute() or ".." in exe_path.parts:
        raise ValueError(f"executable for verifier {name} must be a clean absolute path")
    resolved_exe = _check_safe_regular_file(
        exe_path, project_root, f"verifier {name} executable", reject_hardlinks=False
    )

    raw_args = entry.get("args", [])
    if not isinstance(raw_args, list) or len(raw_args) > 32:
        raise ValueError(f"args for verifier {name} must be a list of at most 32 strings")
    args = []
    for arg in raw_args:
        if not isinstance(arg, str) or len(arg) > 512 or any(ch in arg for ch in ("\x00", "\r", "\n")):
            raise ValueError(f"invalid static argument for verifier {name}")
        args.append(arg)

    max_timeout = entry.get("timeout", 30)
    if type(max_timeout) is not int or not 1 <= max_timeout <= 30:
        raise ValueError(f"timeout cap for verifier {name} must be 1..30 seconds")

    pinned_sha = entry.get("sha256")
    if pinned_sha is not None:
        if not isinstance(pinned_sha, str) or not _SHA256_HEX.fullmatch(pinned_sha):
            raise ValueError(f"sha256 pin for verifier {name} must be 64 lowercase hex characters")

    actual_sha = _file_sha256(resolved_exe)
    if pinned_sha is not None and actual_sha != pinned_sha:
        raise ValueError(f"verifier {name} executable sha256 mismatch")

    spec_digest = hashlib.sha256(
        json.dumps(
            {
                "name": name,
                "executable": str(resolved_exe),
                "args": args,
                "timeout": max_timeout,
                "sha256": actual_sha,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "name": name,
        "builtin": False,
        "executable": str(resolved_exe),
        "args": args,
        "max_timeout": max_timeout,
        "sha256": actual_sha,
        "pinned_sha256": pinned_sha,
        "version": f"custom:{spec_digest}",
    }


def load_registry(project: Path, *, home=None) -> dict[str, dict]:
    """Load operator-allowlisted verifiers from <home>/verifiers.json (never from project)."""
    project_root = Path(project).resolve()
    manifest_file = _manifest_path(project_root, home=home)
    if not manifest_file.exists() and not paths.is_link(manifest_file):
        return {}
    resolved_manifest = _check_safe_regular_file(manifest_file, project_root, "verifier manifest")
    raw_bytes = resolved_manifest.read_bytes()
    if len(raw_bytes) > MANIFEST_LIMIT:
        raise ValueError("verifier manifest exceeds size limit")
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("invalid verifier manifest JSON") from exc
    if not isinstance(data, dict) or "verifiers" not in data or set(data) - {"version", "verifiers"}:
        raise ValueError("verifier manifest must contain verifiers mapping")
    if "version" in data and data["version"] != 1:
        raise ValueError("unsupported verifier manifest version")
    entries = data["verifiers"]
    if not isinstance(entries, dict) or len(entries) > 64:
        raise ValueError("verifiers must be a mapping of at most 64 entries")
    return {
        name: _parse_verifier_entry(name, entry, project_root)
        for name, entry in entries.items()
    }


def list_verifiers(ex, *, home=None) -> list[dict]:
    """Operator CLI helper: list built-in and validated allowlisted local verifiers."""
    items = [
        {
            "name": VERIFIER,
            "builtin": True,
            "version": VERIFIER_VERSION,
            "max_timeout": 30,
            "sha256_pinned": False,
        }
    ]
    for name, spec in sorted(load_registry(ex.project, home=home).items()):
        items.append(
            {
                "name": name,
                "builtin": False,
                "version": spec["version"],
                "max_timeout": spec["max_timeout"],
                "sha256_pinned": spec["pinned_sha256"] is not None,
            }
        )
    return items


def _resolve_verifier(project: Path, name: str, *, home=None) -> dict:
    if name == VERIFIER:
        return {
            "name": VERIFIER,
            "builtin": True,
            "version": VERIFIER_VERSION,
            "max_timeout": 30,
        }
    registry = load_registry(project, home=home)
    if name not in registry:
        raise ValueError("verifier is not installed or operator-allowlisted")
    return registry[name]


def authorize(ex, run, task, verifier, version, artifact_digest, *, timeout=5, home=None):
    """Operator CLI only: approve one invocation against the explicitly selected version."""
    spec = _resolve_verifier(ex.project, verifier, home=home)
    if type(timeout) is not int or not 1 <= timeout <= spec["max_timeout"]:
        raise ValueError(f"timeout must be 1..{spec['max_timeout']} seconds")
    if type(version) is not int or version < 1:
        raise ValueError("expected a published artifact version")
    ident = uuid.uuid4().hex
    with _connect(ex) as db:
        db.execute("BEGIN IMMEDIATE")
        work = _board(db, run)["work"].get(task)
        if work is None:
            raise ValueError("no published artifact for this task")
        binding = _binding(work)
        if (version, artifact_digest) != binding[:2]:
            raise ValueError("artifact version or digest changed")
        db.execute("""INSERT INTO artifact_verifications(
            id,run,task,artifact_version,artifact_digest,artifact_sha256,
            verifier,verifier_version,timeout_seconds,authorized_at,state,outcome,reason)
            VALUES(?,?,?,?,?,?,?,?,?,?,'authorized','not_run','authorized')""",
                   (ident, run, task, *binding, spec["name"], spec["version"], timeout, time.time()))
    return read(ex, ident)


def control(ex, ident, action):
    """Operator CLI only. Terminal receipts keep their original recorded outcome."""
    if action not in ("revoke", "cancel"):
        raise ValueError("expected revoke or cancel")
    column = "revoked_at" if action == "revoke" else "cancelled_at"
    reason = "revoked" if action == "revoke" else "cancelled"
    with _connect(ex) as db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, ident)
        now = time.time()
        db.execute(f"UPDATE artifact_verifications SET {column}=COALESCE({column},?) WHERE id=?",
                   (now, ident))
        if row["state"] != "finished":
            db.execute("""UPDATE artifact_verifications SET state='finished',outcome=?,
                reason=?,ended_at=? WHERE id=?""",
                       ("failed" if row["state"] == "running" else "not_run", reason, now, ident))
    return read(ex, ident)


def _guard(db, row, *, project=None, home=None):
    current = _row(db, row["id"])
    if current["revoked_at"] is not None:
        return "revoked"
    if current["cancelled_at"] is not None:
        return "cancelled"
    if not _matches(row, _board(db, row["run"])):
        return "artifact_changed"
    if current["verifier"] == VERIFIER:
        if current["verifier_version"] != VERIFIER_VERSION:
            return "verifier_changed"
    elif project is not None:
        try:
            spec = _resolve_verifier(project, current["verifier"], home=home)
        except ValueError:
            return "verifier_changed"
        if spec["version"] != current["verifier_version"]:
            return "verifier_changed"
    if current["state"] != "running":
        return "inactive"
    return None


def _scrubbed_env() -> dict[str, str]:
    return {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}


def _spawn(stream, cwd):
    """Private trusted-runner boundary: fixed installed code, bounded stdin, no user argv."""
    return subprocess.Popen(
        [sys.executable, "-I", "-S", str(Path(__file__).with_name("_json_verifier.py").resolve())],
        stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        cwd=cwd, env=_scrubbed_env(), shell=False, close_fds=True)


def _spawn_custom(spec: dict, artifact_path: Path, cwd: str):
    """Spawn an operator-allowlisted verifier with static argv + read-only artifact path."""
    argv = [spec["executable"], *spec["args"], str(artifact_path)]
    return subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=cwd,
        env=_scrubbed_env(),
        shell=False,
        close_fds=True,
    )


def _parse_custom_verdict(returncode: int, raw: bytes) -> tuple[str, str]:
    if returncode != 0:
        return "failed", "worker_error"
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return "verified", "ok"
    try:
        parsed = json.loads(text)
    except ValueError:
        return "verified", "ok"
    if isinstance(parsed, dict) and "status" in parsed:
        status = parsed.get("status")
        reason = parsed.get("reason")
        clean_reason = (
            reason
            if isinstance(reason, str) and _SAFE_REASON.fullmatch(reason)
            else ("ok" if status == "verified" else "verifier_failed")
        )
        if status == "verified":
            return "verified", clean_reason
        if status == "failed":
            return "failed", clean_reason
        return "failed", "invalid_output"
    return "verified", "ok"


@contextmanager
def _worker_directory():
    directory = tempfile.TemporaryDirectory(prefix="hl-verifier-")
    try:
        yield directory.name
    finally:
        # Windows can briefly retain the child's working directory after wait().
        # Retry sharing violations only. Persistent cleanup errors still fail closed.
        for delay in (0.02, 0.05, 0.1, 0.2):
            try:
                directory.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 32:
                    raise
                time.sleep(delay)
        else:
            directory.cleanup()


def _supervise(ex, row, data, until, cancel, *, spec=None, home=None):
    # The child receives only artifact bytes. The parent owns the snapshot and ledger writes.
    is_custom = spec is not None and not spec.get("builtin", True)
    with _worker_directory() as scratch:
        artifact_path = Path(scratch) / "artifact.dat"
        with tempfile.TemporaryFile() as stream:
            if is_custom:
                artifact_path.write_bytes(data)
                os.chmod(artifact_path, stat.S_IREAD | getattr(stat, "S_IRGRP", 0) | getattr(stat, "S_IROTH", 0))
            else:
                stream.write(data)
                stream.seek(0)
            proc = None
            output = []
            ready = threading.Event()

            def collect():
                try:
                    output.append(proc.stdout.read(OUTPUT_LIMIT + 1))
                except Exception:
                    output.append(None)
                finally:
                    ready.set()

            reader = threading.Thread(target=collect, daemon=True)
            try:
                with _connect(ex) as db:
                    # Serialize the launch with revocation and artifact publication.
                    db.execute("BEGIN IMMEDIATE")
                    reason = _guard(db, row, project=ex.project, home=home)
                    if reason:
                        return "failed", reason, 0
                    if cancel is not None and cancel.is_set():
                        return "failed", "cancelled", 0
                    if time.monotonic() >= until:
                        return "failed", "timeout", 0
                    proc = _spawn_custom(spec, artifact_path, scratch) if is_custom else _spawn(stream, scratch)
                reader.start()
                while True:
                    if cancel is not None and cancel.is_set():
                        return "failed", "cancelled", 0
                    if time.monotonic() >= until:
                        return "failed", "timeout", 0
                    with _connect(ex) as db:
                        reason = _guard(db, row, project=ex.project, home=home)
                    if reason:
                        return "failed", reason, 0
                    if ready.is_set():
                        raw = output[0]
                        if raw is None:
                            return "failed", "output_error", 0
                        if len(raw) > OUTPUT_LIMIT:
                            return "failed", "output_limit", len(raw)
                        if proc.poll() is not None:
                            break
                    # Also yield when stdout has closed but the worker has not exited.
                    time.sleep(min(POLL_SECONDS, max(0, until - time.monotonic())))
                if is_custom:
                    status, verdict_reason = _parse_custom_verdict(proc.returncode, raw)
                    return status, verdict_reason, len(raw)
                if proc.returncode != 0:
                    return "failed", "worker_error", len(raw)
                try:
                    result = json.loads(raw.decode("utf-8"))
                    if (not isinstance(result, dict) or set(result) != {"status", "reason"}
                            or result["reason"] not in _RESULTS
                            or result["status"] != ("verified" if result["reason"] == "valid_json_object"
                                                    else "failed")):
                        raise ValueError("invalid worker verdict")
                except (ValueError, TypeError):
                    return "failed", "invalid_output", len(raw)
                return result["status"], result["reason"], len(raw)
            finally:
                if proc is not None:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
                if reader.ident is not None:
                    reader.join()
                if proc is not None:
                    proc.stdout.close()
                if is_custom and artifact_path.exists():
                    try:
                        os.chmod(artifact_path, stat.S_IWRITE | stat.S_IREAD)
                    except OSError:
                        pass


def run(ex, ident, *, cancel=None, home=None):
    """Run a single approved receipt. Optional local Event supports API cancellation.

    No runner, executable, command, fixture path or model response can be supplied.
    Concurrent invocations and retries of interrupted attempts are rejected.
    """
    with _connect(ex) as db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, ident)
        if row["state"] != "authorized" or row["revoked_at"] or row["cancelled_at"]:
            raise ValueError("verification is not available; authorize a new attempt")
        board = _board(db, row["run"])
        if not _matches(row, board):
            raise ValueError("artifact changed; authorize its new version")
        try:
            spec = _resolve_verifier(ex.project, row["verifier"], home=home)
        except ValueError as exc:
            raise ValueError("approved verifier is no longer installed") from exc
        if spec["version"] != row["verifier_version"]:
            raise ValueError("approved verifier is no longer installed")
        data = board["work"][row["task"]]["artifact"].encode("utf-8")
        now = time.time()
        until = time.monotonic() + row["timeout_seconds"]
        db.execute("""UPDATE artifact_verifications SET state='running',reason='running',
            started_at=?,deadline_at=? WHERE id=?""", (now, now + row["timeout_seconds"], ident))
    try:
        if spec["builtin"]:
            outcome, reason, size = _supervise(ex, row, data, until, cancel)
        else:
            outcome, reason, size = _supervise(ex, row, data, until, cancel, spec=spec, home=home)
    except KeyboardInterrupt:
        outcome, reason, size = "failed", "cancelled", 0
    except Exception:
        # Never promote partial output or leak unexpected worker/host exception text.
        outcome, reason, size = "failed", "runner_error", 0
    # The worker has exited. Allow concurrent control writes to finish
    # before rechecking authorization and recording the single receipt.
    with ex.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        changed = _guard(db, row, project=ex.project, home=home)
        if changed:
            outcome, reason = "failed", changed
        elif time.monotonic() >= until:
            outcome, reason = "failed", "timeout"
        elif cancel is not None and cancel.is_set():
            outcome, reason = "failed", "cancelled"
        db.execute("""UPDATE artifact_verifications SET state='finished',outcome=?,reason=?,
            ended_at=?,output_bytes=? WHERE id=? AND state='running'""",
                   (outcome, reason, time.time(), size, ident))
    return read(ex, ident)
