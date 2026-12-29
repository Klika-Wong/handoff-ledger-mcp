"""Project-local, model-directed context compression with lossless source recall.

The model decides what to summarize. Original blocks remain available by ID;
this archive does not alter an OpenCode session or the flowing memory index.

Optional task_id / session_id scope isolation is additive: legacy calls without
scope still work, but once a scope is supplied, reads and writes are confined
to it. The archive is always bound to one project root.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sqlite3
import uuid

from .memory_flow import MemoryFlow, MemoryFlowError, _unlinked

TIERS = (0, 1, 2, 3)
_MAX_EXPANSION = 100


class ContextArchive:
    def __init__(self, project, *, memory_dir: str | None = None):
        self.root = (
            project.root
            if isinstance(project, MemoryFlow)
            else MemoryFlow(project, memory_dir=memory_dir).root
        )
        self.path = self.root / "context_archive.sqlite3"
        _unlinked(self.path)
        if self.path.exists() and not self.path.is_file():
            raise MemoryFlowError("context archive path is invalid")
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS blocks (
                id TEXT PRIMARY KEY, tier INTEGER NOT NULL, content TEXT NOT NULL,
                sources TEXT NOT NULL, created_at TEXT NOT NULL,
                task_id TEXT, session_id TEXT, char_count INTEGER
            )""")
            required = {"task_id", "session_id", "char_count"}
            if required.issubset(row[1] for row in db.execute("PRAGMA table_info(blocks)")):
                self._indexes(db)
                return
            # Recheck under the write lock: another project client may have upgraded first.
            db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in db.execute("PRAGMA table_info(blocks)")}
            if "task_id" not in columns:
                db.execute("ALTER TABLE blocks ADD COLUMN task_id TEXT")
            if "session_id" not in columns:
                db.execute("ALTER TABLE blocks ADD COLUMN session_id TEXT")
            if "char_count" not in columns:
                db.execute("ALTER TABLE blocks ADD COLUMN char_count INTEGER")
            self._indexes(db)

    @staticmethod
    def _indexes(db):
        # Stream newest first without sorting large conversation bodies in a temp table.
        for key, columns in (("recent", "created_at DESC"), ("task", "task_id,created_at DESC"),
                             ("session", "session_id,created_at DESC")):
            db.execute(f"CREATE INDEX IF NOT EXISTS blocks_{key} ON blocks({columns})")

    @contextmanager
    def _connect(self):
        _unlinked(self.path)
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _scope(task_id=None, session_id=None) -> tuple[str | None, str | None]:
        """Validate optional scope values; empty values are not scopes."""
        normalized = []
        for name, value in (("task_id", task_id), ("session_id", session_id)):
            if value is None:
                normalized.append(None)
                continue
            if not isinstance(value, str) or not value.strip() or len(value) > 128:
                raise MemoryFlowError(f"{name} must be a nonempty string up to 128 characters")
            normalized.append(value.strip())
        return normalized[0], normalized[1]

    @staticmethod
    def _where(task_id=None, session_id=None) -> tuple[str, list]:
        clauses = []
        params: list = []
        if task_id is not None:
            clauses.append("task_id=?")
            params.append(task_id)
        if session_id is not None:
            clauses.append("session_id=?")
            params.append(session_id)
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    def capture(self, content: str, task_id=None, session_id=None) -> dict:
        if not isinstance(content, str) or not content.strip() or len(content) > 32768:
            raise MemoryFlowError("context content must contain 1 to 32768 characters")
        task_id, session_id = self._scope(task_id, session_id)
        block_id = uuid.uuid4().hex
        with self._connect() as db:
            db.execute(
                "INSERT INTO blocks (id,tier,content,sources,created_at,task_id,session_id,char_count) "
                "VALUES (?,0,?,'[]',?,?,?,?)",
                (block_id, content, datetime.now(timezone.utc).isoformat(), task_id, session_id, len(content)),
            )
        return {"id": block_id, "tier": 0, "task_id": task_id, "session_id": session_id}

    def compress(self, source_ids: list[str], summary: str, task_id=None, session_id=None) -> dict:
        if not isinstance(source_ids, list) or not 1 <= len(source_ids) <= 100:
            raise MemoryFlowError("provide 1 to 100 source block IDs")
        if len(set(source_ids)) != len(source_ids) or any(
                not isinstance(item, str) or len(item) != 32 for item in source_ids):
            raise MemoryFlowError("source block IDs must be unique IDs")
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 32768:
            raise MemoryFlowError("summary must contain 1 to 32768 characters")
        requested_task, requested_session = self._scope(task_id, session_id)
        with self._connect() as db:
            rows = db.execute(
                f"SELECT id, tier, task_id, session_id FROM blocks "
                f"WHERE id IN ({','.join('?' for _ in source_ids)})",
                source_ids,
            ).fetchall()
            if len(rows) != len(source_ids) or len({tier for _, tier, _, _ in rows}) != 1:
                raise MemoryFlowError("all source blocks must exist at the same tier")
            scopes = {(r[2], r[3]) for r in rows}
            if requested_task is not None or requested_session is not None:
                target = (requested_task, requested_session)
                if any(scope != target for scope in scopes):
                    raise MemoryFlowError("source blocks belong to another task or session scope")
            else:
                if len(scopes) != 1:
                    raise MemoryFlowError("cannot compress blocks from different task or session scopes")
                target = scopes.pop()
            tier = rows[0][1] + 1
            if tier > 3:
                raise MemoryFlowError("context archive supports tiers 0 through 3")
            block_id = uuid.uuid4().hex
            db.execute(
                "INSERT INTO blocks (id,tier,content,sources,created_at,task_id,session_id,char_count) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (block_id, tier, summary, json.dumps(source_ids),
                 datetime.now(timezone.utc).isoformat(), target[0], target[1], len(summary)),
            )
        return {"id": block_id, "tier": tier, "source_ids": source_ids,
                "task_id": target[0], "session_id": target[1]}

    def search(self, query: str, limit: int = 20, task_id=None, session_id=None) -> list[dict]:
        if not isinstance(query, str) or not query.strip() or len(query) > 200:
            raise MemoryFlowError("search query must contain 1 to 200 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise MemoryFlowError("limit must be between 1 and 50")
        task_id, session_id = self._scope(task_id, session_id)
        where, params = self._where(task_id, session_id)
        needle = query.casefold()
        matches = []
        with self._connect() as db:
            rows = db.execute(
                f"SELECT id, tier, content, sources, task_id, session_id FROM blocks"
                f"{where} ORDER BY created_at DESC", params,
            )
            for block_id, tier, content, sources, b_task, b_session in rows:
                if needle in content.casefold():
                    matches.append({"id": block_id, "tier": tier, "content": content,
                                    "source_ids": json.loads(sources),
                                    "task_id": b_task, "session_id": b_session})
                    if len(matches) == limit:
                        break
        return matches

    def expand(self, block_id: str, recursive: bool = False, task_id=None, session_id=None) -> dict:
        if not isinstance(block_id, str) or len(block_id) != 32:
            raise MemoryFlowError("invalid context block ID")
        requested_task, requested_session = self._scope(task_id, session_id)
        remaining = _MAX_EXPANSION

        def load(db, current_id, scope):
            nonlocal remaining
            if remaining == 0:
                raise MemoryFlowError("context expansion exceeds 100 blocks")
            remaining -= 1
            row = db.execute(
                "SELECT tier, content, sources, task_id, session_id FROM blocks WHERE id=?",
                (current_id,),
            ).fetchone()
            if row is None:
                raise MemoryFlowError("context block not found")
            tier, content, sources, b_task, b_session = row
            if (b_task, b_session) != scope:
                raise MemoryFlowError("context block belongs to another task or session scope")
            source_ids = json.loads(sources)
            result = {"id": current_id, "tier": tier, "content": content,
                      "source_ids": source_ids, "task_id": b_task, "session_id": b_session}
            if recursive:
                result["sources"] = [load(db, source_id, scope) for source_id in source_ids]
            return result

        with self._connect() as db:
            head = db.execute(
                "SELECT task_id, session_id FROM blocks WHERE id=?", (block_id,)
            ).fetchone()
            if head is None:
                raise MemoryFlowError("context block not found")
            scope = (requested_task, requested_session) if (
                requested_task is not None or requested_session is not None) else (head[0], head[1])
            return load(db, block_id, scope)

    def status(self, task_id=None, session_id=None) -> dict:
        """Block counts and character totals; token count is never inferred.

        Character counts are not tokens. `token_quality` is always "unknown"
        and this method never calls a model.
        """
        task_id, session_id = self._scope(task_id, session_id)
        where, params = self._where(task_id, session_id)
        tier_counts = {tier: 0 for tier in TIERS}
        sources: set[str] = set()
        total_chars = 0
        total_blocks = 0
        with self._connect() as db:
            # Python len also counts characters after an embedded NUL in legacy text.
            db.create_function("legacy_chars", 1, len)
            rows = db.execute(f"SELECT tier, COALESCE(char_count,legacy_chars(content)), sources FROM blocks{where}", params)
            for tier, chars, raw_sources in rows:
                total_blocks += 1
                if tier in tier_counts:
                    tier_counts[tier] += 1
                total_chars += chars
                sources.update(s for s in json.loads(raw_sources) if isinstance(s, str))
        return {
            "project": str(self.root),
            "task_id": task_id,
            "session_id": session_id,
            "tier_counts": tier_counts,
            "total_blocks": total_blocks,
            "sources": sorted(sources),
            "total_chars": total_chars,
            "token_quality": "unknown",
        }
