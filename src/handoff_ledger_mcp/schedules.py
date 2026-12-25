"""Operator-approved local schedules. Database contents never supply launch instructions."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import time
import uuid

from . import directions, hosts, token_budget
from .integrity import task_scope


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS schedules(
        id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, state TEXT NOT NULL,
        expires REAL NOT NULL, calls INTEGER NOT NULL, chars INTEGER NOT NULL,
        used INTEGER DEFAULT 0, spent INTEGER DEFAULT 0)""")
    if "transient" not in {row[1] for row in db.execute("PRAGMA table_info(schedules)")}:
        db.execute("ALTER TABLE schedules ADD COLUMN transient INTEGER DEFAULT 0")
    db.execute("""CREATE TABLE IF NOT EXISTS routes(
        plan TEXT, topic TEXT, agent TEXT, follow_up INTEGER, quota INTEGER, used INTEGER DEFAULT 0,
        PRIMARY KEY(plan,topic,agent))""")
    db.execute("CREATE INDEX IF NOT EXISTS subscribed ON routes(topic,agent)")
    columns = {row[1] for row in db.execute("PRAGMA table_info(peer_deliveries)")}
    for column in ("plan TEXT", "draft TEXT", "input_chars INTEGER", "context_hash TEXT"):
        if column.split()[0] not in columns:
            db.execute("ALTER TABLE peer_deliveries ADD COLUMN " + column)
    db.execute("CREATE INDEX IF NOT EXISTS schedule_jobs ON peer_deliveries(plan,status)")
    token_budget.initialize(db)


def fingerprint(ex, plan):
    from .exchange import validated
    required = {"calls", "chars", "ttl", "parallel", "routes"}
    optional = {"tokens", "token_output_reserve"}
    if not isinstance(plan, dict) or not required <= set(plan) or set(plan) - (required | optional):
        raise ValueError("expected calls, chars, ttl, parallel and routes")
    for name, low, high in (("calls", 1, 100), ("chars", 1, 12000000),
                            ("ttl", 5, 604800), ("parallel", 1, 8)):
        if type(plan[name]) is not int or not low <= plan[name] <= high:
            raise ValueError(f"{name} must be {low}..{high}")
    if "tokens" in plan:
        if type(plan["tokens"]) is not int or not 1 <= plan["tokens"] <= token_budget.MAX_TOKEN_LIMIT:
            raise ValueError(f"tokens must be 1..{token_budget.MAX_TOKEN_LIMIT}")
    if "token_output_reserve" in plan:
        if "tokens" not in plan:
            raise ValueError("token_output_reserve requires tokens")
        if (type(plan["token_output_reserve"]) is not int
                or not 0 <= plan["token_output_reserve"] <= token_budget.MAX_OUTPUT_RESERVE):
            raise ValueError(f"token_output_reserve must be 0..{token_budget.MAX_OUTPUT_RESERVE}")
    routes = plan["routes"]
    if not isinstance(routes, list) or not 1 <= len(routes) <= 32:
        raise ValueError("provide 1..32 routes")
    seen = set()
    for r in routes:
        if not isinstance(r, dict) or set(r) != {
                "topic", "host", "model", "brief", "limit", "follow_up", "context"}:
            raise ValueError("invalid route fields")
        task_scope(r["topic"])
        validated(r["brief"], 2000)
        validated(r["topic"], 64)
        key = r["topic"], r["host"]
        if (r["host"] not in ("antigravity", "codex") or not isinstance(r["model"], str)
                or not hosts._MODEL.fullmatch(r["model"]) or type(r["follow_up"]) is not bool
                or type(r["limit"]) is not int or not 1 <= r["limit"] <= 100
                or r["context"] not in ("head", "task", "shared") or key in seen):
            raise ValueError("invalid or repeated topic/host route")
        seen.add(key)
    data = json.dumps([str(ex.database), ex.memory_dir_name, plan], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def authorize(ex, plan, *, transient=False):
    from .peers import _eligible
    digest = fingerprint(ex, plan)
    ident = uuid.uuid4().hex
    with ex.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        # A one-shot listener has no offline replay contract. Its lease is its lifetime.
        db.execute("""UPDATE schedules SET state='expired' WHERE transient=1 AND expires<=?
                      AND state IN ('active','paused')""", (now,))
        for r in plan["routes"]:
            topic, host = r["topic"], r["host"]
            if directions.read(db, topic) or not _eligible(db, topic):
                raise ValueError("only undirected ad-hoc topics allowed")
            if db.execute("""SELECT 1 FROM routes r JOIN schedules s ON r.plan=s.id
                    WHERE r.topic=? AND r.agent=? AND s.state IN ('active','paused') AND s.expires>?
                    UNION ALL SELECT 1 FROM peer_listeners WHERE topic=? AND agent=? AND expires>?""",
                          (topic, host, now, topic, host, now)).fetchone():
                raise ValueError("route already approved or listening")
            db.execute("INSERT INTO routes(plan,topic,agent,follow_up,quota) VALUES(?,?,?,?,?)",
                       (ident, topic, host, r["follow_up"], r["limit"]))
        db.execute("""INSERT INTO schedules(
                       id,fingerprint,state,expires,calls,chars,transient,token_limit,token_output_reserve)
                   VALUES(?,?,?,?,?,?,?,?,?)""", (
                   ident, digest, "active", now + (15 if transient else plan["ttl"]),
                   plan["calls"], plan["chars"], transient, plan.get("tokens"),
                   plan.get("token_output_reserve", token_budget.DEFAULT_OUTPUT_RESERVE)))
    return ident


def details(db, ident):
    row = db.execute("SELECT * FROM schedules WHERE id=?", (ident,)).fetchone()
    if not row:
        raise ValueError("unknown approval")
    data = dict(row)
    if data["expires"] <= time.time() and data["state"] in ("active", "paused"):
        data["state"] = "expired"
    return data


def control(ex, ident, action="status", *, add_tokens=None):
    with ex.connect() as db:
        if action != "status":
            db.execute("BEGIN IMMEDIATE")
            info = details(db, ident)
            state = info["state"]
            if action == "add-tokens":
                if state not in ("active", "paused"):
                    raise ValueError("invalid approval transition")
                if info["token_limit"] is None:
                    raise ValueError("approval has no token budget")
                if type(add_tokens) is not int or not 1 <= add_tokens <= token_budget.MAX_TOKEN_LIMIT:
                    raise ValueError(f"add_tokens must be 1..{token_budget.MAX_TOKEN_LIMIT}")
                if info["token_limit"] + add_tokens > token_budget.MAX_TOKEN_LIMIT:
                    raise ValueError(f"token_limit cannot exceed {token_budget.MAX_TOKEN_LIMIT}")
                db.execute("UPDATE schedules SET token_limit=token_limit+? WHERE id=?", (add_tokens, ident))
            else:
                if add_tokens is not None:
                    raise ValueError("add_tokens is only valid with add-tokens")
                changes = {"pause": ("active", "paused"), "resume": ("paused", "active"),
                           "revoke": (state, "revoked")}
                if action not in changes or changes[action][0] != state:
                    raise ValueError("invalid approval transition")
                if action == "pause":
                    db.execute("UPDATE schedules SET state='paused', pause_reason=? WHERE id=?",
                               ("paused by operator", ident))
                elif action == "resume":
                    db.execute("UPDATE schedules SET state='active', pause_reason=NULL WHERE id=?", (ident,))
                else:
                    db.execute("UPDATE schedules SET state='revoked' WHERE id=?", (ident,))
                    db.execute("""UPDATE peer_deliveries SET status=CASE WHEN status='running'
                        THEN 'uncertain' ELSE 'cancelled' END, draft=NULL WHERE plan=?
                        AND status IN ('queued','running','staged')""", (ident,))
                    token_budget.mark_uncertain_for_plan(db, ident)
        elif add_tokens is not None:
            raise ValueError("add_tokens is only valid with add-tokens")
        result = details(db, ident)
        result.pop("fingerprint")
        limit = result.get("token_limit")
        result["token_remaining"] = (
            None if limit is None else limit - result["token_spent"] - result["token_reserved"]
        )
        result["routes"] = [dict(r) for r in db.execute(
            "SELECT topic,agent,quota,used FROM routes WHERE plan=?", (ident,))]
        result["jobs"] = dict(db.execute(
            "SELECT status,count(*) FROM peer_deliveries WHERE plan=? GROUP BY status", (ident,)))
        return result


def increase_tokens(ex, ident, add_tokens):
    """Operator-only allowance top-up for an active or paused approval."""
    return control(ex, ident, "add-tokens", add_tokens=add_tokens)


def enqueue(db, topic, author, revision, depth):
    """A durable subscription queues new events even while its process is down."""
    db.execute("""INSERT INTO peer_deliveries(topic,agent,revision,depth,status,owner,plan)
        SELECT r.topic,r.agent,?,?,'queued',coalesce(l.owner,''),s.id
        FROM routes r JOIN schedules s ON r.plan=s.id
        LEFT JOIN peer_listeners l ON l.topic=r.topic AND l.agent=r.agent AND l.plan=r.plan
        WHERE r.topic=? AND r.agent<>? AND (?=0 OR r.follow_up=1)
        AND (s.transient=0 OR l.expires>?) AND s.state IN ('active','paused')
        AND s.expires>? AND r.used<r.quota AND s.used<s.calls""",
        (revision, depth, topic, author.split(":", 1)[0], depth, time.time(), time.time()))


def charge(db, ident, size):
    """Shared project-local call and character caps. Caller holds the write transaction."""
    return db.execute("""UPDATE schedules SET used=used+1,spent=spent+?
            WHERE id=? AND state='active' AND expires>? AND used<calls AND spent+?<=chars""",
                      (size, ident, time.time(), size)).rowcount == 1


def reserve_dispatch(db, ident, topic, host, size, *, revision=None, model="", est_input_tokens=None):
    """Serialize call, char, route and opt-in token caps before handing off to any provider."""
    info = details(db, ident)
    if info["state"] != "active":
        return "budget"
    if not db.execute("SELECT 1 FROM routes WHERE plan=? AND topic=? AND agent=? AND used<quota",
                      (ident, topic, host)).fetchone():
        return "budget"
    if info["used"] >= info["calls"] or info["spent"] + size > info["chars"]:
        return "budget"
    est_in = est_input_tokens if est_input_tokens is not None else max(1, (size + 3) // 4)
    output_reserve = (
        info["token_output_reserve"]
        if info.get("token_output_reserve") is not None
        else token_budget.DEFAULT_OUTPUT_RESERVE
    )
    reservation = token_budget.reservation_tokens(est_in, output_reserve)
    if info["token_limit"] is not None:
        remaining = info["token_limit"] - info["token_spent"] - info["token_reserved"]
        if reservation > remaining:
            reason = (
                f"token allowance exceeded before dispatch ({topic}/{host}): "
                f"estimated reservation {reservation} tokens (input={est_in}, output_reserve={output_reserve}) "
                f"> remaining {remaining} of {info['token_limit']} "
                f"(spent={info['token_spent']}, reserved={info['token_reserved']}, "
                f"estimator={token_budget.ESTIMATOR})"
            )
            db.execute(
                "UPDATE schedules SET state='paused', pause_reason=? WHERE id=? AND state='active'",
                (reason, ident),
            )
            return "paused"
    if not charge(db, ident, size):
        return "budget"
    if not db.execute("""UPDATE routes SET used=used+1 WHERE plan=? AND topic=?
            AND agent=? AND used<quota""", (ident, topic, host)).rowcount:
        raise ValueError("route exhausted")
    if revision is not None or info["token_limit"] is not None:
        db.execute("UPDATE schedules SET token_reserved=token_reserved+? WHERE id=?", (reservation, ident))
    if revision is not None:
        token_budget.record_reservation(
            db,
            plan=ident,
            topic=topic,
            agent=host,
            revision=revision,
            model=model,
            reserved_tokens=reservation,
            est_input_tokens=est_in,
        )
    return "reserved"


def reserve(db, ident, topic, host, size):
    """Serialize the shared cap and route cap before handing off to any provider."""
    return reserve_dispatch(db, ident, topic, host, size) == "reserved"


def supervise(ex, plan, ident, *, factory=hosts.responder, emit=None, idle=None, lease=15, stop=None):
    """Run under a service manager or in a terminal. Restart with the same plan and approval."""
    from .peers import Listener
    with ex.connect() as db:
        info = details(db, ident)
        if info["fingerprint"] != fingerprint(ex, plan) or info["state"] not in ("active", "paused"):
            raise ValueError("inactive approval or plan changed")
    if idle is not None and not 1 <= idle <= 86400:
        raise ValueError("invalid idle timeout")
    running = {}
    failures = {}
    workers = {}
    errors = []
    with ExitStack() as stack:
        for r in plan["routes"]:
            worker = stack.enter_context(Listener(ex, r["topic"], r["host"], r["model"],
                follow_up=r["follow_up"], ttl=lease, plan=ident, context=r["context"]))
            workers[worker] = r
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=plan["parallel"]))
        if emit:
            emit(dict(listening=[w.topic for w in workers], approval=ident))
        last = heartbeat = time.monotonic()
        notified_pause = None
        while True:
            now = time.monotonic()
            if now - heartbeat >= lease / 3:
                with ex.connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    for w in workers:
                        w.renew(db)
                heartbeat = now
            for worker, future in list(running.items()):
                if not future.done():
                    continue
                del running[worker]
                last = now
                try:
                    item = future.result()
                except Exception as exc:
                    failures[worker] = failures.get(worker, 0) + 1
                    errors.append(dict(topic=worker.topic, host=worker.agent, error=type(exc).__name__))
                    if emit:
                        emit(errors[-1])
                else:
                    if emit and item:
                        emit(item)
            stopping = bool(stop and stop())
            state = control(ex, ident)
            if state["state"] == "paused" and state["pause_reason"] and state["pause_reason"] != notified_pause:
                notified_pause = state["pause_reason"]
                if emit:
                    emit(dict(event="paused", approval=ident, reason=state["pause_reason"]))
            elif state["state"] == "active":
                notified_pause = None
            if state["state"] not in ("active", "paused"):
                break
            if stopping and not running:
                break
            if not running and idle and now - last >= idle:
                break
            if state["state"] == "active" and not stopping:
                with ex.connect() as db:
                    pending = list(db.execute("""SELECT topic,agent FROM peer_deliveries
                        WHERE plan=? AND status IN ('queued','staged')
                        ORDER BY status='staged' DESC,rowid""", (ident,)))
                for row in pending:
                    if len(running) >= plan["parallel"]:
                        break
                    worker = next((w for w in workers if w.key == tuple(row)), None)
                    if worker and worker not in running and failures.get(worker, 0) < 2:
                        route = workers[worker]
                        def prepare(route=route):
                            return factory(ex.project, route["host"], route["model"], route["brief"])
                        running[worker] = pool.submit(worker.step, None, prepare=prepare)
                if pending and not running:
                    break  # Repeated storage failure. Keep staged replies for explicit recovery.
                if not running and not pending:
                    finished = (state["used"] >= state["calls"] or state["spent"] >= state["chars"]
                                or all(r["used"] >= r["quota"] for r in state["routes"]))
                    if finished:
                        with ex.connect() as db:
                            db.execute("UPDATE schedules SET state='finished' WHERE id=? AND state='active'",
                                       (ident,))
                        break
                    if errors or any(state["jobs"].get(k) for k in ("uncertain", "budget", "blocked", "conflict")):
                        break
            time.sleep(0.25)
    result = control(ex, ident)
    result["errors"] = errors
    return result


def _child(ex, plan, ident, idle, lease=15, stop_file=None):
    def emit(event):
        print(json.dumps(event, ensure_ascii=False), flush=True)
    stop = (lambda: Path(stop_file).exists()) if stop_file else None
    result = supervise(ex, plan, ident, idle=idle, lease=lease, emit=emit, stop=stop)
    raise SystemExit(2 if result["errors"] else 0)


def guard(ex, plan, ident, *, idle=None, restarts=3, child=_child, lease=15, wait_lease=False,
          stop_file=None):
    """Isolate worker crashes. Keep the original approval and wait for the lease fence."""
    import multiprocessing
    if type(restarts) is not int or not 0 <= restarts <= 10:
        raise ValueError("restarts must be 0..10")
    if type(lease) is not int or not 5 <= lease <= 3600:
        raise ValueError("lease must be 5..3600")
    with ex.connect() as db:
        if details(db, ident)["fingerprint"] != fingerprint(ex, plan):
            raise ValueError("plan changed")
    stop_path = Path(stop_file) if stop_file else None
    ctx = multiprocessing.get_context("spawn")
    errors = []
    attempt = 0
    for attempt in range(restarts + 1):
        if stop_path and stop_path.exists():
            break
        if control(ex, ident)["state"] not in ("active", "paused"):
            break
        if attempt or wait_lease:
            # The old process may have died with an active lease. Do not steal it.
            deadline = time.monotonic() + lease + 2
            while True:
                if stop_path and stop_path.exists():
                    return dict(control(ex, ident), restarts=attempt, errors=errors)
                with ex.connect() as db:
                    until = db.execute("SELECT max(expires) FROM peer_listeners WHERE plan=?",
                                       (ident,)).fetchone()[0]
                if not until or until <= time.time():
                    break
                if control(ex, ident)["state"] not in ("active", "paused"):
                    return dict(control(ex, ident), restarts=attempt, errors=errors)
                if time.monotonic() > deadline:
                    raise ValueError("listener already active for this approval")
                time.sleep(0.25)
        child_args = (
            (ex, plan, ident, idle, lease, str(stop_path) if stop_path else None)
            if child is _child
            else (ex, plan, ident, idle)
        )
        process = ctx.Process(target=child, args=child_args)
        process.start()
        try:
            if stop_path is None:
                process.join()
            else:
                grace_until = None
                while process.is_alive():
                    process.join(0.25)
                    if stop_path.exists():
                        if grace_until is None:
                            grace_until = time.monotonic() + 5.0
                        elif time.monotonic() >= grace_until:
                            process.terminate()
                            process.join(2.0)
                            break
        except BaseException:
            if process.is_alive():
                process.terminate()
                process.join()
            raise
        if stop_path and stop_path.exists():
            break
        if process.exitcode == 2:
            errors.append("worker error")
        if process.exitcode in (0, 2):
            break
        if attempt == restarts:
            raise ValueError("worker restart limit reached")
    return dict(control(ex, ident), restarts=attempt, errors=errors)
