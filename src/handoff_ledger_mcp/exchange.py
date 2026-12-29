"""Project-owned task exchange with optimistic-locked handoffs and SHA-256 verification.

Controller enqueues and independently reviews tasks; MCP workers claim, hand off,
and submit results with freshly computed allowlisted file manifests.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import uuid

from . import checkpoints, directions, git_state, integrity, peers, receipts, task_evidence
from .brief import read_brief
from .context_routes import load_source, plan_context
from .evidence import EvidenceError, build_manifest, verify_manifest
from .paths import (
    is_link,
    resolve_exchange_dir,
    resolve_memory_dir,
    resolve_project_root,
    safe_subdir,
)
from .pool_import import _sensitive_labels

_HANDOFF_SECRET_PATTERN = re.compile(
    r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?:authorization|password|api[_-]?key|access[_-]?token)\s*[:=]\s*[\"']?[^\s<>*]{6,}"
)


class ConnectorError(ValueError):
    """Raised when an exchange operation violates protocol, scope, or state constraints."""


def text(value: object, limit: int = 4000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ConnectorError("expected nonempty bounded text")
    return value


def validated(value, limit):
    value = text(value, limit)
    labels = set(_sensitive_labels(value)) - {
        "windows_absolute_path", "unix_absolute_path", "email",
    }
    if labels or _HANDOFF_SECRET_PATTERN.search(value):
        raise ConnectorError("handoff rejected: summary contains suspected credentials or private keys")
    return value

class Exchange:
    """Atomic SQLite-backed task exchange and handoff ledger bound to one project root."""

    def __init__(
        self,
        project: str | Path | None = None,
        *,
        exchange_dir: str | None = None,
        memory_dir: str | None = None,
    ):
        original = resolve_project_root(project)
        for part in [original, *original.parents]:
            if is_link(part):
                raise ConnectorError("linked project refused")
        try:
            self.project = original.resolve(strict=True)
        except OSError:
            raise ConnectorError("project directory is unavailable") from None
        if not self.project.is_dir():
            raise ConnectorError("project must be a directory")
        self.exchange_dir_name = resolve_exchange_dir(exchange_dir)
        self.memory_dir_name = resolve_memory_dir(memory_dir)
        self.directory = safe_subdir(self.project, self.exchange_dir_name)
        self.database = self.directory / "exchange.sqlite3"
        self._paths()
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory == self.project / ".handoff-ledger":
            try:
                with (self.directory / ".gitignore").open("x", encoding="utf-8") as ignore:
                    ignore.write("*\n")
            except FileExistsError:
                pass
        with self.connect() as db:
            # SQLite otherwise autocommits DDL before the first DML statement.
            # Serialize initializers and roll back the entire upgrade on failure.
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS meta (project TEXT NOT NULL)")
            row = db.execute("SELECT project FROM meta").fetchone()
            if row is None:
                db.execute("INSERT INTO meta VALUES (?)", (str(self.project),))
            elif row[0] != str(self.project):
                raise ConnectorError("database belongs to another project")
            db.execute(
                """CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, state TEXT NOT NULL, body TEXT NOT NULL,
                worker TEXT, claim TEXT, result TEXT, review TEXT)"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS submissions (
                id TEXT PRIMARY KEY, task_id TEXT NOT NULL, specification TEXT NOT NULL)"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS context_reads (
                id TEXT PRIMARY KEY, task_id TEXT NOT NULL, source TEXT NOT NULL,
                sha256 TEXT NOT NULL, brief_sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
                recorded_at TEXT NOT NULL)"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS memory_reads (
                client TEXT PRIMARY KEY, tool TEXT NOT NULL, recorded_at TEXT NOT NULL)"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS task_handoffs (
                task_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, author TEXT NOT NULL,
                summary TEXT NOT NULL, receipt TEXT)"""
            )
            handoff_cols = {
                row[1] for row in db.execute("PRAGMA table_info(task_handoffs)").fetchall()
            }
            if "receipt" not in handoff_cols:
                db.execute("ALTER TABLE task_handoffs ADD COLUMN receipt TEXT")
            checkpoints.initialize(db)
            peers.initialize(db)
            from . import team
            team.initialize(db)
            directions.initialize(db)
            db.execute(
                "CREATE TABLE IF NOT EXISTS history_task_clock(id TEXT PRIMARY KEY, at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TRIGGER IF NOT EXISTS history_clock_insert AFTER INSERT ON tasks BEGIN "
                "INSERT OR REPLACE INTO history_task_clock "
                "VALUES(new.id, strftime('%Y-%m-%dT%H:%M:%fZ','now')); END"
            )
            db.execute(
                "CREATE TRIGGER IF NOT EXISTS history_clock_update AFTER UPDATE ON tasks BEGIN "
                "INSERT OR REPLACE INTO history_task_clock "
                "VALUES(new.id, strftime('%Y-%m-%dT%H:%M:%fZ','now')); END"
            )
            db.execute(
                "CREATE TRIGGER IF NOT EXISTS history_clock_handoff AFTER INSERT ON task_handoffs BEGIN "
                "INSERT OR REPLACE INTO history_task_clock "
                "VALUES(new.task_id, strftime('%Y-%m-%dT%H:%M:%fZ','now')); END"
            )
            if (
                db.execute("SELECT 1 FROM tasks LIMIT 1").fetchone()
                and not db.execute("SELECT 1 FROM history_task_clock LIMIT 1").fetchone()
            ):
                db.execute(
                    "INSERT OR IGNORE INTO history_task_clock "
                    "SELECT id, strftime('%Y-%m-%dT%H:%M:%fZ','now') FROM tasks"
                )

    def _paths(self) -> None:
        for path in (
            self.directory,
            self.database,
            Path(str(self.database) + "-journal"),
            Path(str(self.database) + "-wal"),
            Path(str(self.database) + "-shm"),
        ):
            if is_link(path):
                raise ConnectorError("linked storage refused")
            sidecar = path not in (self.directory, self.database)
            try:
                if path.exists() and path.is_file():
                    info = os.lstat(path)
                    if stat.S_ISLNK(info.st_mode):
                        raise ConnectorError("linked storage refused")
                    links = path.stat().st_nlink
                    if (links != 1 and not (sidecar and links == 0)) or (
                        stat.S_ISREG(info.st_mode)
                        and info.st_nlink != 1
                        and not (sidecar and info.st_nlink == 0)
                    ):
                        raise ConnectorError("hardlinked storage refused")
            except FileNotFoundError:
                # A concurrent SQLite commit can remove a sidecar between these checks.
                # Core storage disappearing must still surface as a failure.
                if not sidecar:
                    raise

    @contextmanager
    def connect(self):
        self._paths()
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _storage_prefixes(self) -> tuple[str, ...]:
        return tuple(Path(name).as_posix() + "/" for name in
                     (self.exchange_dir_name, self.memory_dir_name))

    def approval_scope(self, task: dict) -> dict:
        """Preview existing workspace changes without touching the draft or Git index."""
        return git_state.review_scope(self.project, self._storage_prefixes(), task["body"])

    def _lock_git_head(self, body: dict) -> None:
        if (self.project / ".git").exists():
            body["git_head"] = git_state.head(self.project)

    def handoff_history(self, task_id: str, *, before: int | None = None) -> list[dict]:
        """Newest first, up to 50 rows. Omit before for the first page."""
        text(task_id, 64)
        with self.connect() as db:
            rows = db.execute(
                "SELECT revision, author, summary, receipt FROM handoff_history "
                "WHERE task_id=? AND (? IS NULL OR revision < ?) ORDER BY revision DESC LIMIT 50",
                (task_id, before, before),
            )
            return [dict(revision=row["revision"], author=row["author"],
                         summary_preview=row["summary"][:200],
                         saved_at=checkpoints.metadata(row["receipt"]).get("saved_at"))
                    for row in rows]

    def handoff_stall_count(self, task_id: str, *, up_to: int | None = None) -> int:
        """Read-only tail count of consecutive unchanged failing handoff revisions."""
        text(task_id, 64)
        if up_to is not None and (type(up_to) is not int or up_to < 0):
            raise ConnectorError("up_to must be a non-negative integer")
        if up_to == 0:
            return 0
        with self.connect() as db:
            rows = db.execute(
                "SELECT receipt FROM handoff_history "
                "WHERE task_id=? AND (? IS NULL OR revision <= ?) ORDER BY revision DESC",
                (task_id, up_to, up_to),
            )
            return checkpoints.stall_count(row["receipt"] for row in rows)

    def direction_history(self, topic, before=None):
        with self.connect() as db:
            return directions.history(db, text(topic, 64), before)

    def direction_topics(self):
        with self.connect() as db:
            return directions.topics(db)

    def set_direction(self, topic, goal, files, acceptance, *, revision=0, actor="maintainer"):
        """Operator CLI only. A replacement requires the latest direction revision."""
        validated(topic, 64)
        scope = {key: directions.field(self, key, value, validated)
                 for key, value in dict(goal=goal, files=files, acceptance=acceptance).items()}
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM tasks WHERE id=?", (topic,)).fetchone():
                raise ConnectorError("formal tasks keep their approved specification")
            current = directions.read(db, topic)
            directions.expect(current, revision)
            if current and current["pending"]:
                raise ConnectorError("decide the pending proposal first")
            if current and current["scope"] == scope:
                return current
            return directions.append(db, topic, current, "set", scope, validated(actor, 100), "")

    def decide_direction(self, topic, revision, verdict, reason, actor="maintainer"):
        """Resolve one exact pending change without affecting any other task."""
        validated(topic, 64)
        if verdict not in ("accepted", "declined"):
            raise ConnectorError("choose accepted or declined")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = directions.read(db, topic)
            directions.expect(current, revision)
            if not current or not current["pending"]:
                raise ConnectorError("no pending direction proposal")
            proposal = current["pending"]
            scope = dict(current["scope"])
            if verdict == "accepted":
                key = proposal["field"]
                scope[key] = directions.field(self, key, proposal["proposed"], validated)
            return directions.append(db, topic, current, verdict, scope,
                                     validated(actor, 100), validated(reason, 1000))

    def task_handoff(
        self,
        task_id: str = "default",
        summary: str | None = None,
        revision: int = 0,
        author: str = "",
        files: list[str] | None = None,
        *,
        progress: dict | None = None,
        checks: list[dict] | None = None,
        at_revision: int | None = None,
        expected_fingerprint: str | None = None,
        direction_revision: int | None = None,
        proposal: dict | None = None,
        planned_files: list[str] | None = None,
        memory_refs: list[dict] | None = None,
        append: bool = False,
        restore_revision: int | None = None,
        _delivery: tuple | None = None,
    ) -> dict:
        """Read the latest note, inspect history, or append with optimistic locking."""
        task_id = text(task_id, 64)
        restoring = restore_revision is not None
        writing = summary is not None or restoring
        if type(append) is not bool or (append and (
                summary is None or checks is not None or expected_fingerprint is not None or proposal is not None)):
            raise ConnectorError("append requires a summary delta without checks or proposals")
        if restoring and (type(restore_revision) is not int or restore_revision < 1 or any(
                v is not None for v in (summary, progress, checks, proposal, expected_fingerprint, memory_refs))):
            raise ConnectorError("restore_revision requires a prior revision without replacement content")
        if writing:
            validated(task_id, 64)
            if author:
                validated(author, 100)
        if at_revision is not None and (writing or type(at_revision) is not int or at_revision < 1):
            raise ConnectorError("at_revision is a positive read-only selector")
        if planned_files is not None and (writing or at_revision is not None):
            raise ConnectorError("planned_files requires a current read")
        if not writing and (proposal is not None or direction_revision is not None):
            raise ConnectorError("a direction proposal requires a checkpoint")
        if not writing and any(v is not None for v in (progress, checks, expected_fingerprint, memory_refs)):
            raise ConnectorError("writing progress or checks requires a summary")
        if writing:
            if not restoring:
                validated(summary, 4000)
            if files is not None and (not isinstance(files, list) or not all(isinstance(x, str) for x in files)):
                raise ConnectorError("files must be a list of paths")
            progress, checks = checkpoints.normalize(progress, checks, validated)
        with integrity.snapshot(self, writing, memory_refs,
                                include_pins=_delivery is not None) as sources, self.connect() as db:
            db.execute("BEGIN IMMEDIATE" if writing else "BEGIN")
            task = db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            state = task["state"] if task else None
            mode = "strict" if task else "ad-hoc"
            row = db.execute(
                "SELECT revision, author, summary, receipt FROM task_handoffs WHERE task_id=?",
                (task_id,),
            ).fetchone()
            latest = row["revision"] if row else 0
            direction = directions.read(db, task_id) if not task else None
            if not writing:
                if at_revision is not None:
                    row = db.execute(
                        "SELECT revision, author, summary, receipt FROM handoff_history "
                        "WHERE task_id=? AND revision=?", (task_id, at_revision),
                    ).fetchone()
                    if not row:
                        raise ConnectorError("unknown handoff revision")
                current = dict(row) if row else dict(revision=0, author="", summary="", receipt=None)
                raw = current.pop("receipt")
                report = receipts.read(self.project, raw)
                info = checkpoints.assess(checkpoints.metadata(raw), report, checkpoints.head(self.project),
                                          state, current["revision"] != latest)
                info.update(integrity.provenance(checkpoints.metadata(raw)))
                saved_revision = checkpoints.metadata(raw).get("direction_revision")
                if at_revision is not None:
                    direction = directions.read(db, task_id, saved_revision) if saved_revision else None
                    if direction:
                        info["recommended_action"] = "history_only"
                        info["historical"] = True
                if direction:
                    info["direction"] = direction
                    if not info["historical"] and latest and (saved_revision or 0) < direction["basis"]:
                        info["recheck_reasons"].append("direction_changed")
                        if info["checks"]:
                            info["check_freshness"] = "needs_recheck"
                        info["recommended_action"] = "recheck"
                if planned_files is not None:
                    advice = directions.advise(self, direction, planned_files, validated)
                    info["plan"] = advice
                    if advice["outside"]:
                        info["recommended_action"] = "ask_human"
                return dict(task_id=task_id, mode=mode, receipt=report, **current, **info)
            lineage = {}
            if _delivery is not None and (not append or task or direction or revision != latest):
                raise ConnectorError("listener requires the current undirected topic revision")
            if append and type(revision) is int:
                summary, progress, inherited = integrity.append_delta(
                    db, task_id, row, revision, summary, progress)
                lineage["appended_from"] = revision
                revision = latest
                if memory_refs is not None and not isinstance(memory_refs, list):
                    raise ConnectorError("memory_refs must be a list")
                memory_refs = inherited + [r for r in (memory_refs or []) if r not in inherited]
            if type(revision) is not int or revision != latest:
                raise ConnectorError(
                    f"handoff conflict: expected revision {latest}, got {revision}; "
                    "re-read the latest handoff and merge before updating"
                )
            if restoring:
                if restore_revision >= latest:
                    raise ConnectorError("only a prior revision can be restored")
                summary, older = integrity.previous(db, task_id, restore_revision)
                progress = older.get("progress", {})
                memory_refs = older.get("memory_refs", [])
                lineage["restored_from"] = restore_revision
            if restoring or append:
                validated(summary, 4000)
                progress, checks = checkpoints.normalize(progress, None, validated)
            refs = integrity.validate_sources(task_id, sources, [summary, *progress.values()], memory_refs)
            if refs:
                lineage["memory_refs"] = refs
            payload = json.dumps([task_id, author, summary, progress, checks, files, refs], ensure_ascii=False)
            if db.execute(
                "SELECT 1 FROM tasks WHERE claim IS NOT NULL AND instr(?, claim) > 0 LIMIT 1",
                (payload,),
            ).fetchone():
                raise ConnectorError("remove the claim credential from the handoff summary")
            if direction:
                directions.expect(direction, direction_revision)
                if progress.get("question"):
                    raise ConnectorError("use proposal for direction changes and pending for routine work")
                if progress.get("goal", direction["scope"]["goal"]) != direction["scope"]["goal"]:
                    raise ConnectorError("goal differs from direction; propose a change first")
                if proposal is not None:
                    direction = directions.propose(self, db, task_id, direction, proposal,
                                                   author or "worker", validated)
            elif proposal is not None or direction_revision is not None:
                raise ConnectorError("requires a Quick Mode direction set by the operator")
            before = checkpoints.head(self.project)
            receipt_obj = receipts.capture(self.project, self._storage_prefixes(), files,
                                           code=bool(re.fullmatch(r"code-[a-f0-9]{16}", task_id)))
            after = checkpoints.head(self.project)
            checkpoints.stamp(receipt_obj, before, after, progress, checks)
            report = receipts.report(self.project, receipt_obj, recheck=False)
            info = checkpoints.assess(receipt_obj["checkpoint"], report, after, state)
            receipt_obj["checkpoint"].update(lineage)
            info.update(lineage)
            if direction:
                receipt_obj["checkpoint"]["direction_revision"] = direction["revision"]
                info["direction"] = direction
            if expected_fingerprint is not None:
                previous = checkpoints.metadata(row["receipt"]) if row else {}
                if direction and previous.get("direction_revision", 0) < direction["basis"]:
                    raise ConnectorError("direction changed; capture a fresh baseline before checks")
                if (not expected_fingerprint or expected_fingerprint != previous.get("fingerprint")
                        or expected_fingerprint != info["fingerprint"] or info["recheck_reasons"]
                        or previous.get("head_unstable") or not receipts.read(self.project, row["receipt"])["verified"]):
                    raise ConnectorError("snapshot changed or incomplete; recheck before recording results")
            db.execute(
                "INSERT OR REPLACE INTO task_handoffs(task_id, revision, author, summary, receipt) "
                "VALUES (?,?,?,?,?)",
                (task_id, revision + 1, author, summary, json.dumps(receipt_obj, ensure_ascii=False)),
            )
            if _delivery is not None:
                peers.complete(db, _delivery, task_id, author, revision + 1, sources)
            if not direction and not task and not restoring and not progress.get("question"):
                peers.publish(db, task_id, author, revision + 1, 0 if _delivery is None else _delivery[2] + 1)
            return dict(task_id=task_id, mode=mode, revision=revision + 1, author=author,
                        summary=summary, receipt=report, **info)

    def list_handoffs(self, limit: int | None = 50) -> list[dict]:
        """List recorded handoff threads (both ad-hoc zero-friction and formal task handoffs)."""
        with self.connect() as db:
            query = (
                "SELECT h.task_id, h.revision, h.author, substr(h.summary,1,200) AS summary, "
                "CASE WHEN t.id IS NOT NULL THEN 'strict' ELSE 'ad-hoc' END AS mode "
                "FROM task_handoffs h "
                "LEFT JOIN tasks t ON t.id = h.task_id "
                "ORDER BY h.rowid DESC"
            )
            rows = db.execute(
                query if limit is None else query + " LIMIT ?",
                () if limit is None else (limit,),
            ).fetchall()
        return [
            dict(
                task_id=r["task_id"],
                mode=r["mode"],
                revision=r["revision"],
                author=r["author"],
                summary_preview=r["summary"][:200],
            )
            for r in rows
        ]

    def record_memory_read(self, client: str | None, tool: str, hits: int = 0, *,
                           baseline=None, response=None) -> None:
        with self.connect() as db:
            if client:
                db.execute(
                    "INSERT OR REPLACE INTO memory_reads VALUES(?,?,?)",
                    (client, tool, datetime.now(timezone.utc).isoformat()),
                )
            db.execute("""CREATE TABLE IF NOT EXISTS memory_usage (
                tool TEXT PRIMARY KEY, calls INTEGER NOT NULL, hits INTEGER NOT NULL)""")
            db.execute("""INSERT INTO memory_usage VALUES (?,1,?)
                ON CONFLICT(tool) DO UPDATE SET calls=calls+1,hits=hits+excluded.hits""",
                       (tool, int(hits > 0)))
            if baseline is not None and response is not None:
                from .metrics import count_read
                count_read(db, tool, baseline, response)

    def read_stats(self):
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_usage'").fetchone():
                return {}
            return {r["tool"]: dict(calls=r["calls"], nonempty=r["hits"])
                    for r in db.execute("SELECT * FROM memory_usage")}

    def memory_reads(self) -> dict[str, dict[str, str]]:
        with self.connect() as db:
            return {
                r["client"]: dict(tool=r["tool"], at=r["recorded_at"])
                for r in db.execute("SELECT * FROM memory_reads")
            }

    def enqueue(
        self,
        title: str,
        goal: str,
        files: list[str],
        acceptance: list[str],
        request_id: str | None = None,
    ) -> dict:
        text(title, 160)
        text(goal, 8000)
        if not isinstance(files, list) or not 1 <= len(files) <= 30:
            raise ConnectorError("1..30 existing evidence files required")
        if not isinstance(acceptance, list) or not 1 <= len(acceptance) <= 20:
            raise ConnectorError("1..20 acceptance conditions required")
        for condition in acceptance:
            text(condition, 500)
        if request_id is not None:
            text(request_id, 80)
        specification = json.dumps(
            dict(title=title, goal=goal, files=files, acceptance=acceptance),
            ensure_ascii=False,
            sort_keys=True,
        )
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = (
                db.execute(
                    "SELECT task_id, specification FROM submissions WHERE id=?",
                    (request_id,),
                ).fetchone()
                if request_id is not None
                else None
            )
            if previous:
                if previous["specification"] != specification:
                    raise ConnectorError("request ID already belongs to different task content")
                task_id = previous["task_id"]
            else:
                manifest = build_manifest(str(self.project), files)
                body = dict(
                    project=str(self.project),
                    title=title,
                    goal=goal,
                    files=files,
                    acceptance=acceptance,
                    baseline=manifest,
                )
                self._lock_git_head(body)
                task_id = uuid.uuid4().hex
                db.execute(
                    "INSERT INTO tasks(id, state, body) VALUES (?, 'queued', ?)",
                    (task_id, json.dumps(body, ensure_ascii=False)),
                )
                if request_id is not None:
                    db.execute(
                        "INSERT INTO submissions VALUES (?,?,?)",
                        (request_id, task_id, specification),
                    )
        return self.get(task_id)

    def get(self, task_id: str) -> dict:
        """Project only public task fields, including for snapshots and CLI responses."""
        return self._load_task(task_id, internal=False)

    def _load_task(self, task_id: str, *, internal: bool) -> dict:
        text(task_id, 64)
        with self.connect() as db:
            fields = "id, state, body, worker, result, review"
            if internal:
                fields += ", claim"
            row = db.execute(f"SELECT {fields} FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise ConnectorError("unknown task")
        item = dict(row)
        for key in ("body", "result", "review"):
            item[key] = json.loads(item[key]) if item[key] else None
        return item

    def propose_task(
        self,
        title: str,
        goal: str,
        files: list[str],
        acceptance: list[str],
        author: str = "worker",
        *,
        team_provenance: dict | None = None,
    ) -> dict:
        """Draft a strict-mode task for human/controller approval (cannot be claimed until approved)."""
        text(title, 160)
        text(goal, 8000)
        text(author, 100)
        if not isinstance(files, list) or not 1 <= len(files) <= 30:
            raise ConnectorError("1..30 existing evidence files required")
        if not isinstance(acceptance, list) or not 1 <= len(acceptance) <= 20:
            raise ConnectorError("1..20 acceptance conditions required")
        for condition in acceptance:
            text(condition, 500)
        # Validate allowlisted files upfront via evidence.build_manifest (rejects secrets/traversal).
        manifest = build_manifest(str(self.project), files)
        body = dict(
            project=str(self.project),
            title=title,
            goal=goal,
            files=files,
            acceptance=acceptance,
            baseline=manifest,
            proposed_by=author,
            proposed_at=datetime.now(timezone.utc).isoformat(),
        )
        if team_provenance is not None:
            body["team_provenance"] = team_provenance
        task_id = uuid.uuid4().hex
        with self.connect() as db:
            db.execute(
                "INSERT INTO tasks(id, state, body) VALUES (?, 'draft', ?)",
                (task_id, json.dumps(body, ensure_ascii=False)),
            )
        return self.get(task_id)

    def approve_task(self, task_id: str, actor: str = "maintainer") -> dict:
        """Controller-only: approve a drafted strict task and lock fresh SHA-256 baseline hashes."""
        text(actor, 100)
        item = self.get(task_id)
        if item["state"] != "draft":
            raise ConnectorError("only draft tasks can be approved")
        body = dict(item["body"])
        body["baseline"] = build_manifest(str(self.project), body["files"])
        self._lock_git_head(body)
        body["approved_by"] = actor
        body["approved_at"] = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            changed = db.execute(
                "UPDATE tasks SET state='queued', body=? WHERE id=? AND state='draft'",
                (json.dumps(body, ensure_ascii=False), task_id),
            ).rowcount
            if changed != 1:
                raise ConnectorError("draft state changed")
        return self.get(task_id)

    def reject_draft(self, task_id: str, reason: str, actor: str = "maintainer") -> dict:
        """Controller-only: reject and cancel a drafted strict task."""
        text(reason, 1000)
        text(actor, 100)
        item = self.get(task_id)
        if item["state"] != "draft":
            raise ConnectorError("only draft tasks can be rejected")
        review_payload = json.dumps(
            dict(verdict="cancelled", independent_evidence=f"{actor}: {reason}"),
            ensure_ascii=False,
        )
        with self.connect() as db:
            changed = db.execute(
                "UPDATE tasks SET state='cancelled', review=? WHERE id=? AND state='draft'",
                (review_payload, task_id),
            ).rowcount
            if changed != 1:
                raise ConnectorError("draft state changed")
        return self.get(task_id)

    def list_tasks(self, limit: int | None = 50, state: str | None = None) -> list[dict]:
        with self.connect() as db:
            if state is not None:
                query = "SELECT id, state, body FROM tasks WHERE state=? ORDER BY rowid DESC"
                params: tuple = (state,) if limit is None else (state, limit)
            else:
                query = "SELECT id, state, body FROM tasks ORDER BY rowid DESC"
                params = () if limit is None else (limit,)
            rows = db.execute(
                query if limit is None else query + " LIMIT ?",
                params,
            )
            return [dict(id=r["id"], state=r["state"], title=json.loads(r["body"])["title"])
                    for r in rows]

    def claim(self, task_id: str, worker: str) -> dict:
        text(worker, 100)
        item = self.get(task_id)
        if not verify_manifest(str(self.project), item["body"]["baseline"])["ok"]:
            raise ConnectorError("baseline changed; controller must enqueue a fresh task")
        claim_token = uuid.uuid4().hex
        with self.connect() as db:
            changed = db.execute(
                "UPDATE tasks SET state='running', worker=?, claim=? "
                "WHERE id=? AND state='queued'",
                (worker, claim_token, task_id),
            ).rowcount
            if changed != 1:
                raise ConnectorError("task is not queued")
        return dict(self.get(task_id), claim=claim_token)

    def submit(self, task_id: str, claim: str, summary: str) -> dict:
        text(summary)
        item = self._load_task(task_id, internal=True)
        if not claim or item["state"] != "running" or item["claim"] != claim:
            raise ConnectorError("active claim required")
        if claim in summary:
            raise ConnectorError("remove the claim credential from the submission summary")
        result = dict(
            summary=summary,
            manifest=build_manifest(str(self.project), item["body"]["files"]),
        )
        with self.connect() as db:
            changed = db.execute(
                "UPDATE tasks SET state='review', result=? "
                "WHERE id=? AND state='running' AND claim=?",
                (json.dumps(result, ensure_ascii=False), task_id, claim),
            ).rowcount
            if changed != 1:
                raise ConnectorError("claim changed")
        return self.get(task_id)

    def review_checks(self, item: dict) -> dict:
        """Recompute all acceptance checks for both CLI and programmatic review."""
        body = item["body"]
        manifest = (item.get("result") or {}).get("manifest")
        baseline = {f["path"]: f["sha256"] for f in body["baseline"]["files"]}
        try:
            check = verify_manifest(self.project, manifest)
        except (EvidenceError, OSError):
            check = {"ok": False, "problems": [{"reason": "unreadable or invalid manifest"}]}
        files = (manifest or {}).get("files", []) if isinstance(manifest, dict) else []
        submitted = {f["path"]: f["sha256"] for f in files} if check["ok"] else {}
        errors = []
        if not check["ok"]:
            errors.append("submitted evidence changed or is unverifiable")
        elif baseline.keys() != submitted.keys():
            errors.append("submitted paths differ from approved paths")
        scope = git_state.review_scope(
            self.project, self._storage_prefixes(), body, check_index=not errors,
        )
        if scope["state"] == "unavailable":
            errors.append("Git scope check unavailable: " + scope["diagnostic"])
        if scope.get("index_mismatches"):
            errors.append(
                "staged content differs from verified working files or has no regular index entry: "
                + json.dumps(scope["index_mismatches"], ensure_ascii=False)
                + ". Inspect git diff --cached and git diff, then reconcile the index before review."
            )
        if scope["outside"]:
            errors.append("changes outside allowlist: " + json.dumps(scope["outside"], ensure_ascii=False))
        result_checks = {
            "integrity": check, "scope": scope, "errors": errors,
            "changed_from_baseline": [p for p in submitted if submitted[p] != baseline.get(p)],
        }
        if body.get("team_provenance"):
            from . import team
            result_checks["team_provenance"] = team.provenance_status(self, body["team_provenance"])
        return result_checks

    def review(self, task_id: str, verdict: str, evidence: str) -> dict:
        if verdict not in ("accepted", "blocked"):
            raise ConnectorError("invalid verdict")
        text(evidence, 8000)
        item = self.get(task_id)
        if item["state"] != "review":
            raise ConnectorError("task is not awaiting review")
        if verdict == "accepted":
            checks = self.review_checks(item)
            if checks["errors"]:
                raise ConnectorError("; ".join(checks["errors"]))
        review_payload = json.dumps(
            dict(verdict=verdict, independent_evidence=evidence),
            ensure_ascii=False,
        )
        with self.connect() as db:
            changed = db.execute(
                "UPDATE tasks SET state=?, review=?, claim=NULL WHERE id=? AND state='review' "
                "AND result=? AND body=?",
                (verdict, review_payload, task_id, json.dumps(item["result"], ensure_ascii=False),
                 json.dumps(item["body"], ensure_ascii=False)),
            ).rowcount
            if changed != 1:
                raise ConnectorError("review state changed")
        return self.get(task_id)

    def _context_task_in_db(self, db, task_id: str) -> tuple[dict, str]:
        row = db.execute("SELECT state, body FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is not None:
            if row["state"] not in ("queued", "running", "review", "blocked"):
                raise ConnectorError("context access requires an active task")
            body = json.loads(row["body"])
            item = dict(id=task_id, kind="formal", state=row["state"], body=body)
            return item, body["title"] + "\n" + body["goal"]
        direction = directions.read(db, task_id)
        if direction is not None:
            scope = direction["scope"]
            item = dict(
                id=task_id,
                kind="directed",
                state="directed",
                direction_revision=direction["revision"],
                body={"kind": "directed", "scope": scope},
            )
            task_text = "\n".join([scope["goal"], *scope["files"], *scope["acceptance"]])
            return item, task_text
        raise ConnectorError(f"task not found: {task_id}")

    def _context_task(self, task_id: str) -> tuple[dict, str]:
        with self.connect() as db:
            db.execute("BEGIN")
            return self._context_task_in_db(db, task_id)

    def context_plan(self, task_id: str) -> dict:
        item, task_text = self._context_task(task_id)
        plan = plan_context(str(self.project), task_text)
        notes, recheck = task_evidence.inspect_findings(self, item, plan)
        return dict(plan, evidence=notes, evidence_recheck=recheck, **self.context_history(task_id))

    def context_share(
        self,
        task_id: str,
        read_id: str,
        finding: str,
        *,
        reader: str,
        supporting_read_ids: list[str] | None = None,
    ) -> dict:
        if not isinstance(finding, str) or _HANDOFF_SECRET_PATTERN.search(finding):
            raise ConnectorError("remove suspected credentials from the finding")
        return task_evidence.publish(
            self,
            task_id,
            read_id,
            finding,
            reader,
            supporting_read_ids=supporting_read_ids,
        )

    def context_history(self, task_id: str) -> dict:
        """Read bounded audit metadata, including after a task has ended; never read sources."""
        with self.connect() as db:
            db.execute("BEGIN")
            if (
                db.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is None
                and directions.read(db, task_id) is None
            ):
                raise ConnectorError(f"task not found: {task_id}")
            loaded_total = db.execute(
                "SELECT COUNT(*) FROM context_reads WHERE task_id=?", (task_id,)
            ).fetchone()[0]
            loaded = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM context_reads WHERE task_id=? ORDER BY rowid DESC LIMIT 20",
                    (task_id,),
                )
            ]
        return dict(task_id=task_id, loaded=loaded, loaded_total=loaded_total, loaded_limit=20)

    def context_read(
        self,
        task_id: str,
        source: str,
        source_sha256: str,
        brief_sha256: str,
        *,
        window_options: dict | None = None,
        reader: str | None = None,
        held_excerpt_sha256: str | None = None,
    ) -> dict:
        if held_excerpt_sha256 is not None:
            held_excerpt_sha256 = task_evidence.check_excerpt_sha256(held_excerpt_sha256)
        item, task_text = self._context_task(task_id)
        result = load_source(
            str(self.project),
            task_text,
            source,
            source_sha256=source_sha256,
            brief_sha256=brief_sha256,
        )
        if read_brief(str(self.project))["sha256"] != brief_sha256:
            raise ConnectorError("project brief changed during context read")
        if window_options is not None:
            data = result.pop("text").replace("\r\n", "\n").replace("\r", "\n")
            result.update(task_evidence.window(data, **window_options))
            result["source_bytes"] = result["bytes"]
            excerpt_text = result["text"]
            result["bytes"] = len(excerpt_text.encode("utf-8"))
            excerpt_bytes = result["bytes"]
            excerpt_sha256 = (
                task_evidence.excerpt_digest(
                    task_id=task_id,
                    task_body=item["body"],
                    source=result["source"],
                    source_sha256=result["sha256"],
                    brief_sha256=result["brief_sha256"],
                    mode="window",
                    start=result["start"],
                    end=result["end"],
                    query=window_options.get("query", ""),
                    size=window_options.get("size", task_evidence.DEFAULT_WINDOW),
                    text=excerpt_text,
                )
                if result["found"]
                else None
            )
        else:
            result["source_bytes"] = result["bytes"]
            excerpt_text = result["text"]
            excerpt_bytes = len(excerpt_text.encode("utf-8"))
            excerpt_sha256 = task_evidence.excerpt_digest(
                task_id=task_id,
                task_body=item["body"],
                source=result["source"],
                source_sha256=result["sha256"],
                brief_sha256=result["brief_sha256"],
                mode="full",
                start=0,
                end=len(excerpt_text),
                query="",
                size=None,
                text=excerpt_text,
            )
        unchanged = (
            held_excerpt_sha256 is not None
            and excerpt_sha256 is not None
            and task_evidence.matches_excerpt(held_excerpt_sha256, excerpt_sha256)
        )
        if unchanged:
            result.pop("text", None)
            result["bytes"] = 0
            result["unchanged"] = True
            result["full_excerpt_delivered"] = False
        else:
            result["unchanged"] = False
            result["full_excerpt_delivered"] = excerpt_sha256 is not None
        result["excerpt_sha256"] = excerpt_sha256
        result["excerpt_bytes"] = excerpt_bytes
        read_id = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                current_item, _ = self._context_task_in_db(db, task_id)
            except ConnectorError:
                raise ConnectorError("task changed during context read") from None
            if current_item["kind"] != item["kind"] or current_item["body"] != item["body"]:
                raise ConnectorError("task changed during context read")
            db.execute(
                "INSERT INTO context_reads VALUES (?,?,?,?,?,?,?)",
                (
                    read_id,
                    task_id,
                    result["source"],
                    result["sha256"],
                    result["brief_sha256"],
                    result["bytes"],
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            # A validated held excerpt still has a shareable window receipt.
            # Register its metadata even when the response omits the body.
            if reader and window_options is not None and excerpt_text:
                task_evidence.remember_window(db, item, read_id, reader, result)
        response = dict(result, task_id=task_id, read_id=read_id)
        response["returned_bytes"] = task_evidence.serialized_bytes(response)
        return response

    def recover(
        self,
        task_id: str,
        reason: str,
        action: str = "requeue",
        expected_claim: str | None = None,
    ) -> dict:
        """Controller-only interrupt recovery for running or blocked tasks."""
        if action not in ("requeue", "cancel"):
            raise ConnectorError("invalid recovery action")
        text(reason, 1000)
        item = self._load_task(task_id, internal=True)
        if expected_claim is not None and expected_claim != item["claim"]:
            raise ConnectorError("claim changed; refresh before recovery")
        if item["state"] not in ("running", "blocked"):
            raise ConnectorError("only running or blocked tasks can be recovered")
        body = dict(item["body"])
        history = list(body.get("recovery_history") or [])
        history.append(
            {
                "action": action,
                "from_state": item["state"],
                "previous_worker": item.get("worker"),
                "previous_result": item.get("result"),
                "previous_review": item.get("review"),
                "reason": reason,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )
        body["recovery_history"] = history
        body_json = json.dumps(body, ensure_ascii=False)
        if action == "requeue":
            if not verify_manifest(str(self.project), item["body"]["baseline"])["ok"]:
                raise ConnectorError("baseline changed; controller must enqueue a fresh task")
            with self.connect() as db:
                changed = db.execute(
                    "UPDATE tasks SET state='queued', body=?, worker=NULL, claim=NULL, "
                    "result=NULL, review=NULL WHERE id=? AND state=? AND claim IS ? AND body=?",
                    (
                        body_json,
                        task_id,
                        item["state"],
                        item["claim"],
                        json.dumps(item["body"], ensure_ascii=False),
                    ),
                ).rowcount
                if changed != 1:
                    raise ConnectorError("task state changed")
        else:
            review_payload = json.dumps(
                dict(verdict="cancelled", independent_evidence=reason),
                ensure_ascii=False,
            )
            with self.connect() as db:
                changed = db.execute(
                    "UPDATE tasks SET state='cancelled', body=?, claim=NULL, review=? "
                    "WHERE id=? AND state=? AND claim IS ? AND body=?",
                    (
                        body_json,
                        review_payload,
                        task_id,
                        item["state"],
                        item["claim"],
                        json.dumps(item["body"], ensure_ascii=False),
                    ),
                ).rowcount
                if changed != 1:
                    raise ConnectorError("task state changed")
        return self.get(task_id)

    def handoff_snapshot(self) -> dict:
        """Build a deterministic, SHA-256 verifiable handoff snapshot for the bound project."""
        tasks = [self.get(item["id"]) for item in self.list_tasks(limit=None)]
        counts: dict[str, int] = {}
        for item in tasks:
            st = item["state"]
            counts[st] = counts.get(st, 0) + 1
        lines = [
            f"Project: {self.project}",
            (
                f"Tasks: queued={counts.get('queued', 0)} running={counts.get('running', 0)} "
                f"review={counts.get('review', 0)} accepted={counts.get('accepted', 0)} "
                f"blocked={counts.get('blocked', 0)} cancelled={counts.get('cancelled', 0)}"
            ),
            "Boundary: acceptance=controller_only",
        ]
        active = [t for t in tasks if t["state"] in ("queued", "running", "review", "blocked")]
        if active:
            lines.append("Active tasks:")
            for task in active[:10]:
                files_str = ", ".join(task["body"].get("files") or [])
                lines.append(
                    f"- [{task['state']}] {task['body']['title']} (id={task['id']}, files={files_str})"
                )
        else:
            lines.append("Active tasks: none")
        snapshot: dict = {
            "schema": 1,
            "project": str(self.project),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "capabilities": {
                "acceptance": "controller_only",
            },
            "counts": counts,
            "tasks": tasks,
            "summary_text": "\n".join(lines),
        }
        for task in tasks:
            manifest = (task.get("result") or {}).get("manifest") or task["body"]["baseline"]
            try:
                task["evidence_check"] = verify_manifest(str(self.project), manifest)
            except EvidenceError:
                task["evidence_check"] = {"ok": False, "problems": ["invalid evidence"]}
        valid = sum(1 for task in tasks if task["evidence_check"]["ok"])
        lines.append(
            f"File evidence: {valid} verified / {len(tasks) - valid} changed or unverifiable"
        )
        for task in tasks:
            if not task["evidence_check"]["ok"]:
                lines.append(
                    f"- Re-verify evidence: {task['id']} (recorded state: {task['state']})"
                )
        snapshot["summary_text"] = "\n".join(lines)
        snapshot["sha256"] = hashlib.sha256(
            json.dumps(
                snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest()
        return snapshot
