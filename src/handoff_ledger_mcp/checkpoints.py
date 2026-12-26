"""Append-only checkpoints and conservative, non-executing evidence review."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from . import git_state

STALL_WARNING_THRESHOLD = 3


def _extract_checkpoint(entry) -> dict:
    if isinstance(entry, str):
        return metadata(entry)
    if isinstance(entry, dict):
        if "receipt" in entry:
            raw = entry["receipt"]
            if isinstance(raw, str):
                return metadata(raw)
            if isinstance(raw, dict):
                cp = raw.get("checkpoint")
                return cp if isinstance(cp, dict) else {}
            return {}
        if isinstance(entry.get("checkpoint"), dict):
            return entry["checkpoint"]
        return entry
    return {}


def _has_non_passing_check(meta: dict) -> bool:
    checks = meta.get("checks")
    return (
        isinstance(checks, list)
        and bool(checks)
        and any(isinstance(c, dict) and c.get("status") != "passed" for c in checks)
    )


def stall_count(entries) -> int:
    """Count consecutive newest-first revisions with identical fingerprint and non-passing checks.

    Returns 0 unless at least 2 consecutive revisions share the same non-empty file
    manifest fingerprint and non-passing checks, so a single fresh failing checkpoint
    or a file edit always resets the count to 0.
    """
    anchor_fp = None
    streak = 0
    for entry in entries:
        meta = _extract_checkpoint(entry)
        fp = meta.get("fingerprint")
        if not isinstance(fp, str) or not fp or not _has_non_passing_check(meta):
            break
        if anchor_fp is None:
            anchor_fp = fp
        elif fp != anchor_fp:
            break
        streak += 1
    return streak if streak >= 2 else 0


# Keep the latest-row table readable by 0.1.x. Import only the last surviving
# revision of a legacy topic; never manufacture lost versions or capture times.
def initialize(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS handoff_history (
        task_id TEXT NOT NULL, revision INTEGER NOT NULL, author TEXT NOT NULL,
        summary TEXT NOT NULL, receipt TEXT, PRIMARY KEY(task_id, revision))""")
    for event in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS prevent_history_{event}
            BEFORE {event} ON handoff_history BEGIN
            SELECT RAISE(ABORT, 'handoff history is append-only'); END""")
    db.execute("""INSERT OR IGNORE INTO handoff_history
        SELECT h.task_id, h.revision, h.author, h.summary, h.receipt FROM task_handoffs h
        WHERE h.revision > 0 AND NOT EXISTS (
            SELECT 1 FROM handoff_history v WHERE v.task_id=h.task_id AND v.revision=h.revision
        )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS prevent_history_replace
        BEFORE INSERT ON handoff_history WHEN EXISTS (
        SELECT 1 FROM handoff_history WHERE task_id=new.task_id AND revision=new.revision)
        BEGIN SELECT RAISE(ABORT, 'handoff revision already exists'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS save_handoff_revision
        AFTER INSERT ON task_handoffs BEGIN
        INSERT INTO handoff_history VALUES
            (new.task_id, new.revision, new.author, new.summary, new.receipt);
        END""")


def head(root: Path) -> dict:
    if not (root / ".git").exists():
        return {"state": "non_git", "oid": None}
    try:
        oid = git_state.head(root)
    except git_state.GitUnavailable as exc:
        return {"state": "unavailable", "oid": None, "reason": exc.reason}
    return {"state": "commit" if oid else "unborn", "oid": oid or None}


def normalize(progress, checks, validate) -> tuple[dict, list[dict]]:
    progress = {} if progress is None else progress
    checks = [] if checks is None else checks
    if not isinstance(progress, dict) or set(progress) - {
        "goal", "done", "decisions", "attempts", "pending", "next", "question"
    }:
        raise ValueError("unknown progress field or invalid progress")
    clean = {key: validate(value, 2000) for key, value in progress.items()}
    if not isinstance(checks, list) or len(checks) > 20:
        raise ValueError("provide at most 20 checks")
    reports = []
    for check in checks:
        if not isinstance(check, dict) or set(check) - {"command", "exit_code", "result"}:
            raise ValueError("expected command, exit_code and optional result")
        command = validate(check.get("command"), 500)
        code = check.get("exit_code")
        if "exit_code" not in check or (code is not None and type(code) is not int):
            raise ValueError("exit_code must be an integer or null for not run")
        status = "not_run" if code is None else "passed" if code == 0 else "failed"
        note = validate(check["result"], 1000) if "result" in check else ""
        reports.append(dict(command=command, exit_code=code, status=status, result=note))
    return clean, reports


def stamp(receipt: dict, before: dict, after: dict, progress: dict, checks: list) -> None:
    # Bind the report to the actual recorded paths and bytes, never just the note.
    files = (receipt.get("manifest") or {}).get("files", [])
    payload = [after, [(f["path"], f["sha256"]) for f in files]]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    receipt["checkpoint"] = dict(
        saved_at=datetime.now(timezone.utc).isoformat(), git=after,
        head_unstable=before != after, progress=progress, checks=checks,
        fingerprint=digest if files else None,
    )


def metadata(raw) -> dict:
    try:
        obj = json.loads(raw or "{}")
        value = obj.get("checkpoint") if isinstance(obj, dict) else None
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def assess(meta: dict, report: dict, now: dict, task_state: str | None,
           historical: bool = False) -> dict:
    saved = meta.get("git")
    reasons = []
    if not saved:
        reasons.append("legacy_snapshot")
    elif saved.get("state") == "unavailable" or now["state"] == "unavailable":
        reasons.append("git_unavailable")
    elif saved != now:
        reasons.append("head_changed")
    if meta.get("head_unstable"):
        reasons.append("head_changed_during_capture")
    if not report["verified"]:
        if report["changed"]:
            reasons.append("files_changed")
        if report["missing"]:
            reasons.append("files_missing")
        if report["coverage"] != "complete" or not reasons:
            reasons.append("incomplete_receipt")
    checks = meta.get("checks", [])
    progress = meta.get("progress", {})
    # Advice only. Never transition a formal task or grant write access.
    if historical:
        action = "history_only"
    elif task_state in ("accepted", "cancelled", "rejected"):
        action = "closed"
    elif task_state in ("draft", "review", "blocked") or progress.get("question"):
        action = "ask_human"
    elif task_state == "queued":
        action = "claim_first"
    elif task_state == "running":
        action = "check_owner"
    elif reasons or any(t["status"] != "passed" for t in checks):
        action = "recheck"
    else:
        action = "continue"
    return dict(
        saved_at=meta.get("saved_at"), git_at_save=saved, git_now=now,
        progress=progress, checks=checks, fingerprint=meta.get("fingerprint"),
        check_source="self_reported_at_save" if checks else None,
        check_freshness=("not_recorded" if not checks else
                         "needs_recheck" if reasons else "snapshot_matches"),
        recheck_reasons=reasons, task_state=task_state,
        recommended_action=action, historical=historical,
    )


def markdown(note: dict) -> str:
    """Render notes as indented data. Never evaluate a recorded command."""
    def literal(value):
        return "\n".join("    " + line for line in str(value).splitlines())

    lines = ["# Handoff", "", literal(note["task_id"]), "",
             f"Revision {note['revision']} · {note['saved_at'] or 'unknown date'}",
             f"Recommended action: {note['recommended_action']}",
             f"Task state: {note['task_state'] or 'ad-hoc'}"]
    if note.get("stall_count", 0) >= STALL_WARNING_THRESHOLD:
        lines.append(
            f"Stall warning: stalled_handoff_loop ({note['stall_count']} consecutive "
            "unchanged failing revisions; pause and ask the operator to re-scope)"
        )
    lines.extend(["", "## Summary", "", literal(note["summary"])])
    for key, value in note["progress"].items():
        lines.extend(["", "## " + key.title(), "", literal(value)])
    lines.extend(["", "## Verification", "",
                  "Self-reported results. Commands are inert text. Review before sharing.",
                  f"Snapshot match covers recorded paths only. Status: {note['check_freshness']}",
                  f"Recheck: {', '.join(note['recheck_reasons']) or 'none detected'}",
                  f"Coverage: {note['receipt']['coverage']}",
                  f"Fingerprint: {note['fingerprint'] or 'none'}"])
    for key in ("git_at_save", "git_now"):
        ref = note[key] or {}
        lines.append(f"{key}: {ref.get('oid') or ref.get('state') or 'unknown'}")
    for key in ("changed", "missing", "unchanged", "skipped_reasons"):
        if note["receipt"].get(key):
            lines.extend(["", key, "", literal(json.dumps(note["receipt"][key], ensure_ascii=False))])
    for check in note["checks"]:
        lines.extend(["", f"- {check['status']} (exit {check['exit_code']})", "",
                      literal(check["command"]), literal(check["result"])])
    return "\n".join(lines).rstrip() + "\n"
