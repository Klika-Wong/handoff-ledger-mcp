"""Project-local, bounded collaboration. Only an explicit CLI run may start model hosts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import time
import uuid

from . import artifact_verifier, hosts, schedules, team_protocol as protocol, token_budget
from .peer_context import digest, encoded

TURN_TIMEOUT = 600  # Conservative wall-clock reservation age limit, not process-liveness detection.


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS teams(
        id TEXT PRIMARY KEY, board TEXT NOT NULL, manual INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS team_turns(
        run TEXT, revision INTEGER, actor TEXT, phase TEXT, status TEXT, answer TEXT,
        started REAL, ended REAL, chars INTEGER, PRIMARY KEY(run,revision,actor))""")
    artifact_verifier.initialize(db)


def roster_config(roster):
    if not isinstance(roster, list) or not 2 <= len(roster) <= 6:
        raise ValueError("roster must contain 2..6 peers")
    seen = set()
    result = []
    for peer in roster:
        protocol.exact(peer, "id", "host", "model")
        if (not isinstance(peer["id"], str) or not protocol.PEER_ID.fullmatch(peer["id"])
                or peer["id"] in seen):
            raise ValueError("peer IDs must be unique lowercase identifiers (1..48 characters)")
        if (peer["host"] not in ("codex", "antigravity") or not isinstance(peer["model"], str)
                or not hosts._MODEL.fullmatch(peer["model"])):
            raise ValueError("each peer needs a supported host and exact model")
        seen.add(peer["id"])
        result.append(dict(peer))
    return result


def config(
    ex,
    goal,
    calls,
    chars,
    manual,
    models=None,
    *,
    roster=None,
    tokens=None,
    token_output_reserve=None,
):
    protocol.start(goal)
    if type(calls) is not int or not 1 <= calls <= 40 or type(chars) is not int or not 1 <= chars <= 4000000:
        raise ValueError("calls must be 1..40 and chars 1..4000000")
    if tokens is not None:
        if manual:
            raise ValueError("tokens budget applies only to automatic team runs")
        if type(tokens) is not int or not 1 <= tokens <= token_budget.MAX_TOKEN_LIMIT:
            raise ValueError(f"tokens must be 1..{token_budget.MAX_TOKEN_LIMIT}")
    if token_output_reserve is not None:
        if tokens is None:
            raise ValueError("token_output_reserve requires tokens")
        if (type(token_output_reserve) is not int
                or not 0 <= token_output_reserve <= token_budget.MAX_OUTPUT_RESERVE):
            raise ValueError(f"token_output_reserve must be 0..{token_budget.MAX_OUTPUT_RESERVE}")
    token_suffix = (
        ["tokens-v1", tokens, token_budget.DEFAULT_OUTPUT_RESERVE if token_output_reserve is None else token_output_reserve]
        if tokens is not None
        else []
    )
    if roster is not None:
        roster = roster_config(roster)
        if models is not None:
            raise ValueError("use roster models instead of legacy host models")
        return digest([str(ex.database), goal, calls, chars, manual, "roster-v1", roster, *token_suffix])
    if (not isinstance(models, dict) or set(models) != set(protocol.PEERS)
            or not all(isinstance(v, str) and hosts._MODEL.fullmatch(v) for v in models.values())):
        raise ValueError("two exact host models required")
    return digest([str(ex.database), goal, calls, chars, manual, models, *token_suffix])


def create(
    ex,
    goal,
    calls,
    chars,
    models=None,
    *,
    manual=False,
    roster=None,
    tokens=None,
    token_output_reserve=None,
):
    key = config(
        ex, goal, calls, chars, manual, models,
        roster=roster, tokens=tokens, token_output_reserve=token_output_reserve,
    )
    roster = roster_config(roster) if roster is not None else None
    board = dict(protocol.start(goal, roster), models=(
        {p["id"]: p["model"] for p in roster} if roster else models if not manual else {}))
    ident = uuid.uuid4().hex
    reserve = (
        token_budget.DEFAULT_OUTPUT_RESERVE
        if token_output_reserve is None
        else token_output_reserve
    )
    with ex.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO teams VALUES(?,?,?)", (ident, encoded(board), manual))
        db.execute(
            """INSERT INTO schedules(
                id,fingerprint,state,expires,calls,chars,token_limit,token_output_reserve
            ) VALUES(?,?,?,?,?,?,?,?)""",
            (ident, key, "active", time.time() + 86400, calls, chars, tokens, reserve),
        )
    return ident


def _load(db, ident):
    row = db.execute("SELECT * FROM teams WHERE id=?", (ident,)).fetchone()
    if not row:
        raise ValueError("unknown team run")
    return json.loads(row["board"]), bool(row["manual"]), schedules.details(db, ident)


def _turns(db, ident, rev):
    return {r["actor"]: r for r in db.execute(
        "SELECT * FROM team_turns WHERE run=? AND revision=?", (ident, rev))}


def _bound_actor(board, actor, host):
    """Resolve the bound identity in the board's transaction; aliases apply only to rosters."""
    if host is not None:
        if "roster" not in board:
            return host  # Legacy peers remain the original --agent, never a roster alias.
        peer = next((p for p in board["roster"] if p["id"] == actor), None)
        if peer is None or peer["host"] != host:
            raise ValueError("bound peer/host does not match the frozen roster")
    return actor


def read(ex, ident, actor=None, revision=None, *, host=None):
    with ex.connect() as db:
        db.execute("BEGIN")
        board, manual, quota = _load(db, ident)
        actor = _bound_actor(board, actor, host)
        quota.pop("fingerprint")
        limit = quota.get("token_limit")
        quota["token_remaining"] = (
            None if limit is None else limit - quota["token_spent"] - quota["token_reserved"]
        )
        turns = _turns(db, ident, board["revision"])
        available = [a for a in protocol.pending(board) if a not in turns]
        log = [dict(r) for r in db.execute("""SELECT revision,actor,phase,status,started,ended,chars
            FROM team_turns WHERE run=? ORDER BY revision,actor""", (ident,))]
        result = dict(run=ident, board=board, manual=manual, budget=quota, turns=log,
                      pending=available, acceptance="peer review only",
                      independent_verification=artifact_verifier.summary(db, ident, board))
        if "roster" in board:
            result["turn_timeout_seconds"] = TURN_TIMEOUT
            result["blocked"] = [a for a, row in turns.items() if row["status"] in ("running", "uncertain")]
            if board["phase"] == "needs_operator":
                result["interrupted_answers"] = {a: json.loads(r["answer"]) for a, r in turns.items()
                                                 if r["answer"] and r["status"] != "done"}
        if revision is not None:
            if type(revision) is not int or not 0 < revision < board["revision"]:
                raise ValueError("expected an already published round")
            result["past_answers"] = {a: json.loads(r["answer"])
                                      for a, r in _turns(db, ident, revision).items()}
        if manual and actor in available and quota["state"] == "active":
            result["turn"] = protocol.prompt(board, actor)
            result["format"] = protocol.schema(board)
        return result


def recent(ex):
    with ex.connect() as db:
        return [dict(row) for row in db.execute("""SELECT t.id,t.manual,
            CASE WHEN s.expires<=? AND s.state IN ('active','paused') THEN 'expired'
                 ELSE s.state END AS state,s.used,s.calls FROM teams t JOIN schedules s ON t.id=s.id
            ORDER BY t.rowid DESC LIMIT 20""", (time.time(),))]


def draft_task(
    ex,
    run_id: str,
    files: list[str],
    acceptance: list[str],
    *,
    title: str | None = None,
    goal: str | None = None,
    tasks: list[str] | None = None,
    actor: str = "maintainer",
) -> dict:
    """Operator CLI only: create a draft formal task linked to a peer_reviewed team run.

    Never edits working-tree files, never approves scope, and never claims the task.
    """
    snapshot = read(ex, run_id)
    board = snapshot["board"]
    if board.get("phase") != "peer_reviewed":
        raise ValueError("team run must be peer_reviewed before creating a draft task")
    work_map = board.get("work") or {}
    if not work_map:
        raise ValueError("team run has no published artifacts")
    if tasks is not None:
        if not isinstance(tasks, list) or not tasks:
            raise ValueError("provide at least one deliverable task ID")
        selected = list(dict.fromkeys(tasks))
        missing = [k for k in selected if k not in work_map]
        if missing:
            raise ValueError("unknown team deliverable: " + ", ".join(missing))
    else:
        selected = sorted(work_map)

    verif_summary = snapshot.get("independent_verification") or {}
    artifacts = []
    for key in selected:
        item = work_map[key]
        verif = verif_summary.get(key) or {}
        artifacts.append(
            {
                "task": key,
                "version": item["version"],
                "digest": item["digest"],
                "artifact_sha256": hashlib.sha256(item["artifact"].encode("utf-8")).hexdigest(),
                "verification_receipt_id": verif.get("id"),
                "verification_status_at_draft": verif.get("status", "not_run"),
                "verification_verifier": verif.get("verifier"),
            }
        )

    provenance = {
        "run_id": run_id,
        "board_revision": board["revision"],
        "phase": board["phase"],
        "contract": str(board.get("contract", ""))[:500],
        "artifacts": artifacts,
    }
    draft_title = title if title is not None else f"Team draft: {board['goal']}"[:160]
    if goal is None:
        lines = [
            f"Derived from peer-reviewed team run {run_id} (revision {board['revision']}).",
            f"Team goal: {board['goal']}",
        ]
        if board.get("contract"):
            lines.append(f"Contract: {board['contract']}")
        lines.append("Linked artifacts:")
        for art in artifacts:
            receipt_note = art["verification_receipt_id"] or "none"
            lines.append(
                f"- {art['task']} v{art['version']} digest={art['digest']} "
                f"(receipt={receipt_note}, status={art['verification_status_at_draft']})"
            )
        draft_goal = "\n".join(lines)[:8000]
    else:
        draft_goal = goal
    return ex.propose_task(
        draft_title,
        draft_goal,
        files,
        acceptance,
        author=actor,
        team_provenance=provenance,
    )


def provenance_status(ex, team_provenance: dict | None) -> dict | None:
    """Read-only live provenance and verification receipt status for a team-drafted task."""
    if not isinstance(team_provenance, dict) or not team_provenance.get("run_id"):
        return None
    run_id = team_provenance["run_id"]
    warnings: list[str] = []
    board = None
    try:
        with ex.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT board FROM teams WHERE id=?", (run_id,)).fetchone()
            if row is not None:
                board = json.loads(row["board"])
    except Exception:
        board = None
    if board is None:
        warnings.append("linked_team_run_missing")

    live_artifacts = []
    for art in team_provenance.get("artifacts") or []:
        task_key = art.get("task")
        receipt_id = art.get("verification_receipt_id")
        artifact_changed = False
        if board is not None:
            current = (board.get("work") or {}).get(task_key)
            if (
                not isinstance(current, dict)
                or current.get("version") != art.get("version")
                or current.get("digest") != art.get("digest")
            ):
                artifact_changed = True
                if "linked_artifact_changed" not in warnings:
                    warnings.append("linked_artifact_changed")

        live_status = "not_run"
        live_reason = "not_authorized"
        revoked = False
        stale = artifact_changed
        if receipt_id:
            try:
                receipt = artifact_verifier.read(ex, receipt_id)
                live_status = receipt["status"]
                live_reason = receipt["effective_reason"]
                revoked = receipt.get("revoked_at") is not None or live_reason == "revoked"
                stale = stale or bool(receipt.get("stale"))
                if revoked and "linked_verification_revoked" not in warnings:
                    warnings.append("linked_verification_revoked")
                elif receipt.get("cancelled_at") is not None and live_status != "verified":
                    if "linked_verification_cancelled" not in warnings:
                        warnings.append("linked_verification_cancelled")
                elif receipt.get("stale") and "linked_artifact_changed" not in warnings:
                    warnings.append("linked_artifact_changed")
            except ValueError:
                live_status = "not_run"
                live_reason = "receipt_missing"
                if "linked_verification_missing" not in warnings:
                    warnings.append("linked_verification_missing")

        live_artifacts.append(
            {
                "task": task_key,
                "version": art.get("version"),
                "digest": art.get("digest"),
                "artifact_sha256": art.get("artifact_sha256"),
                "verification_receipt_id": receipt_id,
                "verification_status": live_status,
                "effective_reason": live_reason,
                "revoked": revoked,
                "stale": stale,
            }
        )

    return {
        "run_id": run_id,
        "board_revision": team_provenance.get("board_revision"),
        "phase": board.get("phase") if board else team_provenance.get("phase"),
        "artifacts": live_artifacts,
        "warnings": warnings,
    }


def _publish(db, ident, board):
    if not protocol.pending(board):
        return False
    rows = _turns(db, ident, board["revision"])
    if not all(a in rows and rows[a]["status"] == "staged" for a in protocol.pending(board)):
        return False
    revision = board["revision"]
    protocol.advance(board, {a: json.loads(row["answer"]) for a, row in rows.items()})
    db.execute("UPDATE teams SET board=? WHERE id=?", (encoded(board), ident))
    db.execute("UPDATE team_turns SET status='done' WHERE run=? AND revision=?", (ident, revision))
    if not protocol.pending(board):
        db.execute("UPDATE schedules SET state='finished' WHERE id=?", (ident,))
    return True


def _record(db, ident, board, actor, answer, *, usage=None, reconcile_tokens=False):
    current, _, _ = _load(db, ident)
    if current["revision"] != board["revision"] or current["phase"] != board["phase"]:
        raise ValueError("turn interrupted or no longer current")
    protocol.check(board, actor, answer)
    if not db.execute("""UPDATE team_turns SET status='staged',answer=?,ended=?
            WHERE run=? AND revision=? AND actor=? AND status='running'""",
            (encoded(answer), time.time(), ident, board["revision"], actor)).rowcount:
        raise ValueError("stale or duplicate turn")
    if reconcile_tokens:
        token_budget.reconcile(
            db,
            ident,
            f"team:{ident}",
            actor,
            board["revision"],
            reply_text=encoded(answer),
            raw_usage=usage,
        )


def _prompt_text(board, actor):
    return encoded(protocol.prompt(board, actor))


def _size(board, actor):
    return len(_prompt_text(board, actor))


def _reserve(
    db,
    ident,
    board,
    actor,
    *,
    record_tokens=False,
    model="",
    output_reserve=token_budget.DEFAULT_OUTPUT_RESERVE,
):
    prompt_text = _prompt_text(board, actor)
    size = len(prompt_text)
    if not schedules.charge(db, ident, size):
        raise ValueError("budget exhausted or inactive")
    db.execute("""INSERT INTO team_turns(run,revision,actor,phase,status,started,chars)
        VALUES(?,?,?,?,'running',?,?)""", (ident, board["revision"], actor, board["phase"], time.time(), size))
    if record_tokens:
        est_in = token_budget.estimate_tokens(prompt_text)
        reservation = token_budget.reservation_tokens(est_in, output_reserve)
        token_budget.record_reservation(
            db,
            plan=ident,
            topic=f"team:{ident}",
            agent=actor,
            revision=board["revision"],
            model=model,
            reserved_tokens=reservation,
            est_input_tokens=est_in,
        )
        db.execute(
            "UPDATE schedules SET token_reserved=token_reserved+? WHERE id=?",
            (reservation, ident),
        )


def submit(ex, ident, actor, revision, answer, *, host=None):
    """Bound external agents may only contribute to explicitly manual projects."""
    with ex.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        board, manual, quota = _load(db, ident)
        actor = _bound_actor(board, actor, host)
        if (not manual or quota["state"] != "active" or type(revision) is not int
                or revision != board["revision"] or actor in _turns(db, ident, revision)):
            raise ValueError("manual turn unavailable")
        protocol.check(board, actor, answer)
        _reserve(db, ident, board, actor)
        _record(db, ident, board, actor, answer)
        published = _publish(db, ident, board)
        return dict(published=published, revision=board["revision"], phase=board["phase"])


def _halt(db, ident, board, code, **detail):
    if board["phase"] not in ("peer_reviewed", "needs_operator"):
        protocol.escalate(board, code, **detail)
        db.execute("UPDATE teams SET board=? WHERE id=?", (encoded(board), ident))
        db.execute("UPDATE schedules SET state='finished' WHERE id=? AND state IN ('active','paused')", (ident,))
        db.execute("""UPDATE team_turns SET status='uncertain',ended=?
            WHERE run=? AND status='running'""", (time.time(), ident))
        token_budget.mark_uncertain_for_plan(db, ident)


def unavailable(ex, ident, actor, reason, *, leaving=False, host=None):
    """Explicit departure or operator report; never changes the approved roster or models."""
    protocol.validated(reason, 1500)
    with ex.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        board, manual, _ = _load(db, ident)
        if "roster" not in board or actor not in protocol.members(board):
            raise ValueError("peer is not in an opt-in roster")
        if leaving and not manual:
            raise ValueError("bound peers may leave only manual runs")
        _bound_actor(board, actor, host)
        if board["availability"][actor] != "joined":
            raise ValueError("peer already left or is unavailable")
        action = "left" if leaving else "unavailable"
        board["availability"][actor] = action
        board["membership"].append(dict(peer=actor, action=action, reason=reason, revision=board["revision"]))
        missing_review = board["phase"] == "review" and actor in protocol.pending(board)
        code = "missing_reviewer" if missing_review else "peer_" + action
        _halt(db, ident, board, code, peer=actor, reason=reason)
        db.execute("UPDATE teams SET board=? WHERE id=?", (encoded(board), ident))
    return read(ex, ident)


def _invoke(ex, ident, board, actor, respond):
    try:
        with ex.connect() as db:
            if schedules.details(db, ident)["state"] != "active":
                raise ValueError("approval changed before launch")
        raw = respond(protocol.prompt(board, actor), protocol.schema(board))
        if isinstance(raw, token_budget.TeamReplyWithUsage):
            answer, usage = raw.answer, raw.usage
        else:
            answer, usage = raw, None
        with ex.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if schedules.details(db, ident)["state"] not in ("active", "paused"):
                raise ValueError("approval expired or revoked")
            _record(db, ident, board, actor, answer, usage=usage, reconcile_tokens=True)
    except Exception:
        with ex.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE team_turns SET status='uncertain',ended=?
                WHERE run=? AND revision=? AND actor=? AND status='running'""",
                (time.time(), ident, board["revision"], actor))
            token_budget.mark_uncertain(db, ident, f"team:{ident}", actor, board["revision"])
            if "roster" in board:
                current, _, _ = _load(db, ident)
                _halt(db, ident, current, "uncertain_turn", peer=actor)
        raise


def run(
    ex,
    ident,
    goal,
    calls,
    chars,
    models=None,
    *,
    roster=None,
    tokens=None,
    token_output_reserve=None,
    factory=hosts.team_responder,
    emit=None,
):
    """Resume only with the same operator-approved inputs. Never resubmit an uncertain call."""
    key = config(
        ex, goal, calls, chars, False, models,
        roster=roster, tokens=tokens, token_output_reserve=token_output_reserve,
    )
    roster = roster_config(roster) if roster is not None else None
    expected_models = {p["id"]: p["model"] for p in roster} if roster else models
    endpoints = {p["id"]: p["host"] for p in roster} if roster else {a: a for a in protocol.PEERS}
    clients = {}
    with ThreadPoolExecutor(max_workers=len(endpoints)) as pool:
        while True:
            paused_event = None
            with ex.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                board, manual, quota = _load(db, ident)
                if (manual or key != quota["fingerprint"] or board["goal"] != goal
                        or board["models"] != expected_models or board.get("roster") != roster):
                    raise ValueError("operator inputs differ from approval")
                if quota["state"] != "active":
                    break
                rows = _turns(db, ident, board["revision"])
                if rows:
                    if _publish(db, ident, board):
                        continue
                    if roster:
                        # Age fences uncertain reservations conservatively, even if a host is still
                        # alive (or wall time jumped forward). Never infer death or replay a call.
                        blocked = [a for a, r in rows.items() if r["status"] == "uncertain"
                                   or r["status"] == "running" and r["started"] + TURN_TIMEOUT <= time.time()]
                        if blocked:
                            _halt(db, ident, board, "uncertain_turn", peers=blocked)
                    # Another process owns this round, or the provider outcome is unknown.
                    break
                actors = protocol.pending(board)
                if (quota["used"] + len(actors) > quota["calls"] or
                        quota["spent"] + sum(_size(board, a) for a in actors) > quota["chars"]):
                    db.execute("UPDATE schedules SET state='budget' WHERE id=?", (ident,))
                    break
                output_reserve = (
                    quota["token_output_reserve"]
                    if quota.get("token_output_reserve") is not None
                    else token_budget.DEFAULT_OUTPUT_RESERVE
                )
                round_reserve = sum(
                    token_budget.reservation_tokens(
                        token_budget.estimate_tokens(_prompt_text(board, a)),
                        output_reserve,
                    )
                    for a in actors
                )
                if quota["token_limit"] is not None:
                    remaining = quota["token_limit"] - quota["token_spent"] - quota["token_reserved"]
                    if round_reserve > remaining:
                        reason = (
                            f"token allowance exceeded before team round {board['revision']} ({board['phase']}): "
                            f"estimated round reservation {round_reserve} tokens "
                            f"(peers={len(actors)}, output_reserve={output_reserve}) "
                            f"> remaining {remaining} of {quota['token_limit']} "
                            f"(spent={quota['token_spent']}, reserved={quota['token_reserved']}, "
                            f"estimator={token_budget.ESTIMATOR})"
                        )
                        db.execute(
                            "UPDATE schedules SET state='paused', pause_reason=? WHERE id=? AND state='active'",
                            (reason, ident),
                        )
                        paused_event = dict(
                            event="paused",
                            run=ident,
                            revision=board["revision"],
                            phase=board["phase"],
                            pause_reason=reason,
                        )
                if paused_event is not None:
                    dispatch = False
                elif all(a in clients for a in actors):
                    for actor in actors:
                        _reserve(
                            db,
                            ident,
                            board,
                            actor,
                            record_tokens=True,
                            model=expected_models[actor],
                            output_reserve=output_reserve,
                        )
                    dispatch = True
                else:
                    dispatch = False
            if paused_event is not None:
                if emit:
                    emit(paused_event)
                break
            if not dispatch:
                for actor in actors:
                    if actor not in clients:
                        try:
                            clients[actor] = factory(ex.project, endpoints[actor], expected_models[actor])
                        except Exception:
                            if roster:
                                with ex.connect() as db:
                                    db.execute("BEGIN IMMEDIATE")
                                    current, _, approval = _load(db, ident)
                                    # Initialization owns no reservation. A stale failure cannot
                                    # terminate a newer round or a round reserved by another runner.
                                    if (approval["state"] == "active"
                                            and current["revision"] == board["revision"]
                                            and current["phase"] == board["phase"]
                                            and not _turns(db, ident, current["revision"])):
                                        _halt(db, ident, current, "host_unavailable", peer=actor)
                            raise
                continue
            if emit:
                emit(dict(run=ident, revision=board["revision"], phase=board["phase"], agents=actors))
            jobs = [pool.submit(_invoke, ex, ident, board, a, clients[a]) for a in actors]
            for job in jobs:
                job.result()
    return read(ex, ident)
