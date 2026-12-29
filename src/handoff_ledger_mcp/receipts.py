"""Quick handoff coverage and integrity are independent observations."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

from .evidence import EvidenceError, build_manifest, verify_manifest
from .git_state import GitUnavailable, status

LIMIT = 30


def capture(root: Path, storage: tuple[str, ...], files: list[str] | None, *, code=False) -> dict:
    limit = 80 if code else LIMIT
    source = "explicit"
    diagnostic = None
    if files is not None:
        paths = list(dict.fromkeys(files))
        if len(paths) > limit:
            raise ValueError(f"at most {limit} distinct handoff files; split the handoff into topics")
    elif not (root / ".git").exists():
        paths, source = [], "non_git"
        diagnostic = GitUnavailable("non_git")
    else:
        try:
            paths, source = list(status(root, storage)), "git"
        except GitUnavailable as exc:
            paths, source = [], "git_unavailable"
            diagnostic = exc

    skipped = []
    counts = Counter()
    manifest = None
    entries = []
    seen = set()
    for index, path in enumerate(paths):
        if len(entries) == limit:
            counts["limit"] = len(paths) - index
            break
        try:
            one = build_manifest(root, [path], receipt=True)
        except EvidenceError as exc:
            counts[exc.reason] += 1
            if exc.reason == "sensitive" and len(skipped) < LIMIT:
                skipped.append(path)
            continue
        except OSError:
            counts["unreadable"] += 1
            continue
        entry = one["files"][0]
        key = entry["path"].casefold()
        if key in seen:
            counts["duplicate"] += 1
            continue
        seen.add(key)
        entries.append(entry)
        if manifest is None:
            manifest = one
    if manifest:
        manifest["files"] = sorted(entries, key=lambda entry: entry["path"])
    return {
        "manifest": manifest,
        "source": source,
        "git_error": diagnostic.reason if diagnostic else None,
        "git_hint": str(diagnostic) if diagnostic else None,
        "detected_files": len(paths),
        "truncated": bool(counts["limit"]),
        "skipped_sensitive": skipped,
        "skipped_reasons": dict(counts),
        "coverage": "empty" if not entries else ("partial" if counts else "complete"),
    }


def report(root: Path, stored: dict, *, recheck: bool) -> dict:
    manifest = stored.get("manifest")
    recorded = (manifest or {}).get("files", [])
    coverage = stored.get("coverage", "unknown" if recorded else "empty")
    changed, missing = [], []
    if recheck and manifest:
        check = verify_manifest(root, manifest, receipt=True)
        for issue in check["problems"]:
            target = missing if issue["reason"].startswith(
                ("file does not exist", "not a regular file")
            ) else changed
            target.append(issue["path"])
    failed = set(changed + missing)
    unchanged = [f["path"] for f in recorded if f["path"] not in failed]
    # Old clients can still read revision zero or skip sensitive names. Never
    # signal success for a written note with no files or a truncated selection.
    skipped_reasons = stored.get("skipped_reasons", {})
    ok = (
        not failed and not stored.get("truncated")
        and not (set(skipped_reasons) - {"sensitive"})
        and (bool(recorded) or stored.get("source") == "none")
    )
    return {
        "ok": ok,
        "verified": bool(recorded) and coverage == "complete" and ok,
        "coverage": coverage,
        "source": stored.get("source", "legacy"),
        "git_error": stored.get("git_error"),
        "git_hint": stored.get("git_hint"),
        "detected_files": stored.get("detected_files"),
        "recorded_files": len(recorded),
        "truncated": stored.get("truncated"),
        "unchanged": unchanged,
        "changed": changed,
        "missing": missing,
        "skipped_sensitive": stored.get("skipped_sensitive", []),
        "skipped_reasons": skipped_reasons,
    }


def read(root: Path, raw: str | None) -> dict:
    if not raw:
        return report(root, {"source": "none", "detected_files": 0, "truncated": False}, recheck=False)
    try:
        return report(root, json.loads(raw), recheck=True)
    except (ValueError, TypeError, AttributeError, EvidenceError, OSError):
        return dict(report(root, {"source": "unreadable"}, recheck=False), ok=False, coverage="unknown")
