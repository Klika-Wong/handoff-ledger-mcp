"""Opt-in per-task token accounting and shared dispatch budget.

Only dispatches managed by this ledger are recorded. Independent host calls,
manual CLI/UI sessions, and external retries outside the ledger cannot be
observed. Local estimates use a named heuristic and are not exact billing.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

ESTIMATOR = "utf8_bytes_div_4_ceil"
DEFAULT_OUTPUT_RESERVE = 400
MAX_TOKEN_LIMIT = 100_000_000
MAX_OUTPUT_RESERVE = 100_000

_USAGE_KEYS = {
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cached_input_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "cached_included_in_input",
}

OBSERVABILITY_LIMITS = (
    "Only topic-listener and automatic team dispatches managed through this ledger are recorded; manual team turns are not included.",
    "Independent host calls, manual CLI/IDE sessions, and external retries outside the ledger cannot be observed.",
    "When provider token counters are missing or a dispatch outcome is uncertain, exact provider billing is unknown.",
    "Local estimates cover task JSON and validated summary text, excluding host instructions, operator briefs and hidden output.",
    "Bundled Codex and Antigravity adapters record provider token counters when emitted by the local CLI and fall back to local estimates otherwise.",
)


@dataclass(frozen=True)
class ReplyWithUsage:
    """Optional structured return value for responders that report provider token usage."""

    summary: str
    usage: dict[str, Any] | None = None


@dataclass(frozen=True)
class TeamReplyWithUsage:
    """Optional structured return value for team responders that report provider token usage."""

    answer: dict[str, Any]
    usage: dict[str, Any] | None = None


def initialize(db) -> None:
    """Apply additive schema migrations for token accounting and opt-in caps."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(schedules)")}
    for column in (
        "token_limit INTEGER",
        f"token_output_reserve INTEGER DEFAULT {DEFAULT_OUTPUT_RESERVE}",
        "token_spent INTEGER DEFAULT 0",
        "token_reserved INTEGER DEFAULT 0",
        "pause_reason TEXT",
    ):
        if column.split()[0] not in columns:
            db.execute("ALTER TABLE schedules ADD COLUMN " + column)
    db.execute(
        """CREATE TABLE IF NOT EXISTS token_usage(
            plan TEXT NOT NULL,
            topic TEXT NOT NULL,
            agent TEXT NOT NULL,
            revision INTEGER NOT NULL,
            model TEXT NOT NULL,
            status TEXT NOT NULL,
            reserved_tokens INTEGER NOT NULL,
            charged_tokens INTEGER NOT NULL,
            estimator TEXT NOT NULL,
            est_input_tokens INTEGER NOT NULL,
            est_output_tokens INTEGER,
            provider_input_tokens INTEGER,
            provider_output_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_write_tokens INTEGER,
            reasoning_tokens INTEGER,
            cached_included_in_input INTEGER NOT NULL DEFAULT 0,
            reconciliation_source TEXT NOT NULL,
            reconciled_at REAL,
            created_at REAL NOT NULL,
            PRIMARY KEY(plan, topic, agent, revision)
        )"""
    )
    usage_columns = {row[1] for row in db.execute("PRAGMA table_info(token_usage)")}
    if "reasoning_tokens" not in usage_columns:
        db.execute("ALTER TABLE token_usage ADD COLUMN reasoning_tokens INTEGER")
    db.execute("CREATE INDEX IF NOT EXISTS token_usage_topic ON token_usage(topic, agent)")
    db.execute("CREATE INDEX IF NOT EXISTS token_usage_plan ON token_usage(plan, topic, agent)")


def estimate_tokens(text: str) -> int:
    """Deterministic local token estimate (utf8_bytes_div_4_ceil); never exact billing."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    if not text:
        return 0
    return (len(text.encode("utf-8")) + 3) // 4


def reservation_tokens(est_input_tokens: int, output_reserve: int = DEFAULT_OUTPUT_RESERVE) -> int:
    if type(est_input_tokens) is not int or est_input_tokens < 0:
        raise ValueError("invalid estimated input tokens")
    if type(output_reserve) is not int or not 0 <= output_reserve <= MAX_OUTPUT_RESERVE:
        raise ValueError(f"token_output_reserve must be 0..{MAX_OUTPUT_RESERVE}")
    return max(1, est_input_tokens) + output_reserve


def _opt_nonneg_int(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer or null")
    return value


def normalize_usage(raw_usage: dict[str, Any] | None) -> dict[str, Any]:
    """Validate provider-reported token counters, preserving unknown (None) vs zero (0)."""
    if raw_usage is None:
        return {
            "input_tokens": None,
            "output_tokens": None,
            "cache_read_tokens": None,
            "cache_write_tokens": None,
            "reasoning_tokens": None,
            "cached_included_in_input": False,
        }
    if not isinstance(raw_usage, dict):
        raise ValueError("usage must be a dict or null")
    extra = set(raw_usage) - _USAGE_KEYS
    if extra:
        raise ValueError("unknown usage fields")

    inp = _opt_nonneg_int(raw_usage.get("input_tokens"), "input_tokens")
    out = _opt_nonneg_int(raw_usage.get("output_tokens"), "output_tokens")
    cache_read = _opt_nonneg_int(raw_usage.get("cache_read_tokens"), "cache_read_tokens")
    cached_in = _opt_nonneg_int(raw_usage.get("cached_input_tokens"), "cached_input_tokens")
    cache_write = _opt_nonneg_int(raw_usage.get("cache_write_tokens"), "cache_write_tokens")
    reasoning = _opt_nonneg_int(raw_usage.get("reasoning_tokens"), "reasoning_tokens")

    if cache_read is not None and cached_in is not None and cache_read != cached_in:
        raise ValueError("conflicting cache_read_tokens and cached_input_tokens")
    resolved_cache_read = cache_read if cache_read is not None else cached_in

    if "cached_included_in_input" in raw_usage:
        if type(raw_usage["cached_included_in_input"]) is not bool:
            raise ValueError("cached_included_in_input must be a boolean")
        included = raw_usage["cached_included_in_input"]
    else:
        # OpenAI/Codex-style `cached_input_tokens` is a subset of `input_tokens`;
        # separate `cache_read_tokens` defaults to disjoint unless explicitly flagged.
        included = cached_in is not None

    if included and inp is not None and resolved_cache_read is not None and resolved_cache_read > inp:
        raise ValueError("cached input tokens cannot exceed input_tokens when included")

    return {
        "input_tokens": inp,
        "output_tokens": out,
        "cache_read_tokens": resolved_cache_read,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": reasoning,
        "cached_included_in_input": included,
    }


def _provider_total(
    inp: int | None,
    out: int | None,
    cache_read: int | None,
    cache_write: int | None,
    cached_included: bool,
) -> int | None:
    """Compute provider total without double-counting cached tokens."""
    if inp is None or out is None:
        return None
    total = inp + out
    if cache_read is not None and not cached_included:
        total += cache_read
    if cache_write is not None:
        total += cache_write
    return total


def _budget_charge(
    est_in: int,
    est_out: int,
    norm: dict[str, Any],
) -> tuple[int, str]:
    """Choose settled charge and source label for one completed dispatch."""
    inp = norm["input_tokens"]
    out = norm["output_tokens"]
    cache_read = norm["cache_read_tokens"]
    cache_write = norm["cache_write_tokens"]
    reasoning = norm["reasoning_tokens"]
    included = norm["cached_included_in_input"]

    total = _provider_total(inp, out, cache_read, cache_write, included)
    if total is not None:
        return total, "provider"
    charged_input = inp if inp is not None else est_in
    if cache_read is not None:
        # A measured subset is a lower bound when its input total is missing.
        charged_input = max(charged_input, cache_read) if included else charged_input + cache_read
    charged_output = out if out is not None else est_out
    if out is None and reasoning is not None:
        charged_output = max(charged_output, reasoning)
    charged = charged_input + charged_output
    if cache_write is not None:
        charged += cache_write
    source = "partial_estimate" if any(
        value is not None for value in (inp, out, cache_read, cache_write, reasoning)
    ) else "estimated"
    return charged, source


def record_reservation(
    db,
    *,
    plan: str,
    topic: str,
    agent: str,
    revision: int,
    model: str,
    reserved_tokens: int,
    est_input_tokens: int,
) -> None:
    """Persist one pre-dispatch reservation inside the caller's write transaction."""
    db.execute(
        """INSERT INTO token_usage(
            plan, topic, agent, revision, model, status, reserved_tokens, charged_tokens,
            estimator, est_input_tokens, reconciliation_source, created_at
        ) VALUES(?,?,?,?,?,'reserved',?,?,?,?,'reserved',?)""",
        (
            plan,
            topic,
            agent,
            revision,
            model,
            reserved_tokens,
            reserved_tokens,
            ESTIMATOR,
            est_input_tokens,
            time.time(),
        ),
    )


def reconcile(
    db,
    plan: str,
    topic: str,
    agent: str,
    revision: int,
    *,
    reply_text: str = "",
    raw_usage: dict[str, Any] | None = None,
) -> bool:
    """Reconcile a reserved dispatch at most once. Caller holds the write transaction."""
    norm = normalize_usage(raw_usage)
    est_out = estimate_tokens(reply_text)
    row = db.execute(
        """SELECT status, reserved_tokens, est_input_tokens
           FROM token_usage
           WHERE plan=? AND topic=? AND agent=? AND revision=?""",
        (plan, topic, agent, revision),
    ).fetchone()
    if not row or row["status"] != "reserved":
        return False

    charged, source = _budget_charge(row["est_input_tokens"], est_out, norm)
    updated = db.execute(
        """UPDATE token_usage
           SET status='reconciled',
               charged_tokens=?,
               est_output_tokens=?,
               provider_input_tokens=?,
               provider_output_tokens=?,
               cache_read_tokens=?,
               cache_write_tokens=?,
               reasoning_tokens=?,
               cached_included_in_input=?,
               reconciliation_source=?,
               reconciled_at=?
           WHERE plan=? AND topic=? AND agent=? AND revision=? AND status='reserved'""",
        (
            charged,
            est_out,
            norm["input_tokens"],
            norm["output_tokens"],
            norm["cache_read_tokens"],
            norm["cache_write_tokens"],
            norm["reasoning_tokens"],
            int(norm["cached_included_in_input"]),
            source,
            time.time(),
            plan,
            topic,
            agent,
            revision,
        ),
    ).rowcount
    if updated != 1:
        return False
    if plan:
        db.execute(
            """UPDATE schedules
               SET token_reserved = MAX(0, token_reserved - ?),
                   token_spent = token_spent + ?
               WHERE id=?""",
            (row["reserved_tokens"], charged, plan),
        )
    return True


def reconcile_dispatch(
    ex,
    plan: str,
    topic: str,
    agent: str,
    revision: int,
    *,
    reply_text: str = "",
    raw_usage: dict[str, Any] | None = None,
) -> bool:
    """Transactional helper for reconciling a reserved dispatch once."""
    with ex.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        return reconcile(
            db,
            plan,
            topic,
            agent,
            revision,
            reply_text=reply_text,
            raw_usage=raw_usage,
        )


def _lock_uncertain_rows(db, rows) -> int:
    """Convert reserved rows to uncertain, keeping their reserved tokens charged."""
    now = time.time()
    count = 0
    for row in rows:
        changed = db.execute(
            """UPDATE token_usage
               SET status='uncertain',
                   charged_tokens=reserved_tokens,
                   reconciliation_source='uncertain',
                   reconciled_at=?
               WHERE plan=? AND topic=? AND agent=? AND revision=? AND status='reserved'""",
            (now, row["plan"], row["topic"], row["agent"], row["revision"]),
        ).rowcount
        if changed != 1:
            continue
        count += 1
        if row["plan"]:
            db.execute(
                """UPDATE schedules
                   SET token_reserved = MAX(0, token_reserved - ?),
                       token_spent = token_spent + ?
                   WHERE id=?""",
                (row["reserved_tokens"], row["reserved_tokens"], row["plan"]),
            )
    return count


def mark_uncertain(db, plan: str, topic: str, agent: str, revision: int) -> int:
    """Keep reserved budget charged when a dispatch outcome is unknown."""
    rows = db.execute(
        """SELECT plan, topic, agent, revision, reserved_tokens
           FROM token_usage
           WHERE plan=? AND topic=? AND agent=? AND revision=? AND status='reserved'""",
        (plan, topic, agent, revision),
    ).fetchall()
    return _lock_uncertain_rows(db, rows)


def mark_uncertain_for_route(db, topic: str, agent: str) -> int:
    """Lock all in-flight reservations for a route whose worker exited or crashed."""
    rows = db.execute(
        """SELECT plan, topic, agent, revision, reserved_tokens
           FROM token_usage
           WHERE topic=? AND agent=? AND status='reserved'""",
        (topic, agent),
    ).fetchall()
    return _lock_uncertain_rows(db, rows)


def mark_uncertain_for_owner(db, owner: str) -> int:
    """Fence only the exiting worker, not a successor that acquired its expired lease."""
    rows = db.execute(
        """SELECT t.plan, t.topic, t.agent, t.revision, t.reserved_tokens
           FROM token_usage t JOIN peer_deliveries d
             ON d.topic=t.topic AND d.agent=t.agent AND d.revision=t.revision
             AND coalesce(d.plan,'')=t.plan
           WHERE d.owner=? AND t.status='reserved'""",
        (owner,),
    ).fetchall()
    return _lock_uncertain_rows(db, rows)


def mark_uncertain_for_plan(db, plan: str) -> int:
    """Lock all in-flight reservations for a revoked plan so budget is never restored."""
    rows = db.execute(
        """SELECT plan, topic, agent, revision, reserved_tokens
           FROM token_usage
           WHERE plan=? AND status='reserved'""",
        (plan,),
    ).fetchall()
    return _lock_uncertain_rows(db, rows)


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    dispatches = len(rows)
    reconciled = sum(1 for r in rows if r["status"] == "reconciled")
    in_flight = sum(1 for r in rows if r["status"] == "reserved")
    uncertain = sum(1 for r in rows if r["status"] == "uncertain")
    uncertain_reserved = sum(r["reserved_tokens"] for r in rows if r["status"] == "uncertain")
    budget_charged = sum(r["charged_tokens"] for r in rows if r["status"] in ("reconciled", "uncertain"))
    budget_reserved = sum(r["reserved_tokens"] for r in rows if r["status"] == "reserved")

    p_in: int | None = None
    p_non_cached_in: int | None = None
    p_out: int | None = None
    p_cache_read: int | None = None
    p_cache_write: int | None = None
    p_reasoning: int | None = None
    p_total: int | None = None
    measured_in = 0
    measured_out = 0
    complete_provider = 0

    est_in = 0
    est_out: int | None = None
    estimated_outputs = 0
    estimated_only = 0

    for row in rows:
        est_in += row["est_input_tokens"]
        if row["est_output_tokens"] is not None:
            estimated_outputs += 1
            est_out = (est_out or 0) + row["est_output_tokens"]
        if row["reconciliation_source"] in ("estimated", "partial_estimate"):
            estimated_only += 1

        inp = row["provider_input_tokens"]
        out = row["provider_output_tokens"]
        cache_read = row["cache_read_tokens"]
        cache_write = row["cache_write_tokens"]
        reasoning = row.get("reasoning_tokens")
        included = bool(row["cached_included_in_input"])

        if inp is not None:
            measured_in += 1
            p_in = (p_in or 0) + inp
            non_cached = inp - cache_read if (included and cache_read is not None) else inp
            p_non_cached_in = (p_non_cached_in or 0) + non_cached
        if out is not None:
            measured_out += 1
            p_out = (p_out or 0) + out
        if cache_read is not None:
            p_cache_read = (p_cache_read or 0) + cache_read
        if cache_write is not None:
            p_cache_write = (p_cache_write or 0) + cache_write
        if reasoning is not None:
            p_reasoning = (p_reasoning or 0) + reasoning

        row_total = _provider_total(inp, out, cache_read, cache_write, included)
        if row_total is not None:
            complete_provider += 1
            p_total = (p_total or 0) + row_total

    if dispatches == 0:
        p_in = p_non_cached_in = p_out = p_total = 0
        est_out = 0
        partial = False
    else:
        partial = complete_provider < dispatches

    return {
        "dispatches": dispatches,
        "reconciled": reconciled,
        "in_flight": in_flight,
        "uncertain": uncertain,
        "uncertain_reserved_tokens": uncertain_reserved,
        "budget_charged_tokens": budget_charged,
        "budget_reserved_tokens": budget_reserved,
        "provider_reported": {
            "input_tokens": p_in,
            "non_cached_input_tokens": p_non_cached_in,
            "output_tokens": p_out,
            "cache_read_tokens": p_cache_read,
            "cache_write_tokens": p_cache_write,
            "reasoning_tokens": p_reasoning,
            "total_tokens": p_total,
            "measured_input_dispatches": measured_in,
            "unknown_input_dispatches": dispatches - measured_in,
            "measured_output_dispatches": measured_out,
            "unknown_output_dispatches": dispatches - measured_out,
            "complete_dispatches": complete_provider,
            "partial": partial,
        },
        "local_estimates": {
            "estimator": ESTIMATOR,
            "input_scope": "task_json_only",
            "output_scope": "validated_summary_only",
            "input_tokens": est_in,
            "output_tokens": est_out,
            "total_tokens": est_in + (est_out or 0) if estimated_outputs == dispatches else None,
            "estimated_output_dispatches": estimated_outputs,
            "unknown_output_dispatches": dispatches - estimated_outputs,
            "partial": estimated_outputs < dispatches,
            "estimated_only_dispatches": estimated_only,
        },
    }


def report(
    ex,
    *,
    topic: str | None = None,
    approval: str | None = None,
    run: str | None = None,
) -> dict[str, Any]:
    """Build a task-level, team-run, and per-peer token usage report."""
    import json
    from . import schedules

    if run is not None and approval is not None and approval != run:
        raise ValueError("run and approval refer to different schedules")
    effective_plan = run if run is not None else approval

    clauses = []
    params: list[Any] = []
    if topic is not None:
        clauses.append("topic=?")
        params.append(topic)
    if effective_plan is not None:
        clauses.append("plan=?")
        params.append(effective_plan)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

    with ex.connect() as db:
        # Keep usage rows and schedule headroom on the same read snapshot.
        db.execute("BEGIN")
        team_meta = None
        if run is not None:
            trow = db.execute("SELECT id, board, manual FROM teams WHERE id=?", (run,)).fetchone()
            if trow is None:
                raise ValueError("unknown team run")
            board = json.loads(trow["board"])
            team_meta = {
                "run": run,
                "manual": bool(trow["manual"]),
                "phase": board.get("phase"),
                "revision": board.get("revision"),
            }
        rows = [
            dict(r)
            for r in db.execute(
                f"SELECT * FROM token_usage{where} ORDER BY created_at, topic, agent, revision",
                params,
            )
        ]
        budget = None
        if effective_plan is not None:
            info = schedules.details(db, effective_plan)
            limit = info["token_limit"]
            spent = info["token_spent"]
            reserved = info["token_reserved"]
            budget = {
                "approval": info["id"],
                "state": info["state"],
                "pause_reason": info["pause_reason"],
                "token_limit": limit,
                "token_output_reserve": info["token_output_reserve"],
                "token_spent": spent,
                "token_reserved": reserved,
                "token_remaining": None if limit is None else limit - spent - reserved,
                "calls_used": info["used"],
                "calls_limit": info["calls"],
                "chars_spent": info["spent"],
                "chars_limit": info["chars"],
            }

    by_peer: dict[str, list[dict[str, Any]]] = {}
    by_topic: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_peer.setdefault(row["agent"], []).append(row)
        by_topic.setdefault(row["topic"], []).append(row)

    scope: dict[str, Any] = {"topic": topic, "approval": approval}
    if run is not None:
        scope["run"] = run

    result: dict[str, Any] = {
        "scope": scope,
        "estimator": ESTIMATOR,
        "billing_disclaimer": (
            f"Local estimates use {ESTIMATOR} and are not exact provider billing. "
            "Provider-reported totals include only dispatches with actual host counters; "
            "unknown usage is reported as null rather than zero."
        ),
        "observability_limits": list(OBSERVABILITY_LIMITS),
        "task_totals": _aggregate(rows),
        "peers": {agent: _aggregate(items) for agent, items in sorted(by_peer.items())},
        "topics": {name: _aggregate(items) for name, items in sorted(by_topic.items())},
    }
    if budget is not None:
        result["budget"] = budget
    if team_meta is not None:
        result["team"] = team_meta
    return result
