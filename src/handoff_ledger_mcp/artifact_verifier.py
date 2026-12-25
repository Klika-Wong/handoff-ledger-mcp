"""Operator-selected, one-shot verification of exact published team artifacts.

Only the installed json-object/v1 worker may run. This is process separation, not
an OS sandbox. Authorization/control are operator CLI APIs, never MCP tools.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .peer_context import digest

VERIFIER = "json-object"
VERIFIER_VERSION = "1"
INPUT_LIMIT = 64000
OUTPUT_LIMIT = 4096
POLL_SECONDS = 0.05
_RESULTS = {"valid_json_object", "invalid_json", "not_object", "depth_limit", "input_limit"}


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


def authorize(ex, run, task, verifier, version, artifact_digest, *, timeout=5):
    """Operator CLI only: approve one invocation against the explicitly selected version."""
    if verifier != VERIFIER:
        raise ValueError("only the installed json-object verifier is supported")
    if type(timeout) is not int or not 1 <= timeout <= 30:
        raise ValueError("timeout must be 1..30 seconds")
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
                   (ident, run, task, *binding, VERIFIER, VERIFIER_VERSION, timeout, time.time()))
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


def _guard(db, row):
    current = _row(db, row["id"])
    if current["revoked_at"] is not None:
        return "revoked"
    if current["cancelled_at"] is not None:
        return "cancelled"
    if not _matches(row, _board(db, row["run"])):
        return "artifact_changed"
    if (current["verifier"], current["verifier_version"]) != (VERIFIER, VERIFIER_VERSION):
        return "verifier_changed"
    if current["state"] != "running":
        return "inactive"
    return None


def _spawn(stream, cwd):
    """Private trusted-runner boundary: fixed installed code, bounded stdin, no user argv."""
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    return subprocess.Popen(
        [sys.executable, "-I", "-S", str(Path(__file__).with_name("_json_verifier.py").resolve())],
        stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        cwd=cwd, env=env, shell=False, close_fds=True)


def _supervise(ex, row, data, until, cancel):
    # The child receives only artifact bytes. The parent owns the snapshot and ledger writes.
    with tempfile.TemporaryDirectory(prefix="hl-verifier-") as scratch:
        with tempfile.TemporaryFile() as stream:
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
                    reason = _guard(db, row)
                    if reason:
                        return "failed", reason, 0
                    if cancel is not None and cancel.is_set():
                        return "failed", "cancelled", 0
                    if time.monotonic() >= until:
                        return "failed", "timeout", 0
                    proc = _spawn(stream, scratch)
                reader.start()
                while True:
                    if cancel is not None and cancel.is_set():
                        return "failed", "cancelled", 0
                    if time.monotonic() >= until:
                        return "failed", "timeout", 0
                    with _connect(ex) as db:
                        reason = _guard(db, row)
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


def run(ex, ident, *, cancel=None):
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
        if (row["verifier"], row["verifier_version"]) != (VERIFIER, VERIFIER_VERSION):
            raise ValueError("approved verifier is no longer installed")
        data = board["work"][row["task"]]["artifact"].encode("utf-8")
        now = time.time()
        until = time.monotonic() + row["timeout_seconds"]
        db.execute("""UPDATE artifact_verifications SET state='running',reason='running',
            started_at=?,deadline_at=? WHERE id=?""", (now, now + row["timeout_seconds"], ident))
    try:
        outcome, reason, size = _supervise(ex, row, data, until, cancel)
    except KeyboardInterrupt:
        outcome, reason, size = "failed", "cancelled", 0
    except Exception:
        # Never promote partial output or leak unexpected worker/host exception text.
        outcome, reason, size = "failed", "runner_error", 0
    with _connect(ex) as db:
        db.execute("BEGIN IMMEDIATE")
        changed = _guard(db, row)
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
