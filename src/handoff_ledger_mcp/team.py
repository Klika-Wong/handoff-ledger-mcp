"""Project-local, bounded collaboration. Only an explicit CLI run may start model hosts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import time
import uuid

from . import artifact_verifier, hosts, schedules, team_protocol as protocol
from .peer_context import digest, encoded


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS teams(
        id TEXT PRIMARY KEY, board TEXT NOT NULL, manual INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS team_turns(
        run TEXT, revision INTEGER, actor TEXT, phase TEXT, status TEXT, answer TEXT,
        started REAL, ended REAL, chars INTEGER, PRIMARY KEY(run,revision,actor))""")
    artifact_verifier.initialize(db)


def config(ex, goal, calls, chars, manual, models):
    protocol.start(goal)
    if type(calls) is not int or not 1 <= calls <= 40 or type(chars) is not int or not 1 <= chars <= 4000000:
        raise ValueError("calls must be 1..40 and chars 1..4000000")
    if set(models) != set(protocol.PEERS) or not all(hosts._MODEL.fullmatch(v) for v in models.values()):
        raise ValueError("two exact host models required")
    return digest([str(ex.database), goal, calls, chars, manual, models])


def create(ex, goal, calls, chars, models, *, manual=False):
    key = config(ex, goal, calls, chars, manual, models)
    board = dict(protocol.start(goal), models=models if not manual else {})
    ident = uuid.uuid4().hex
    with ex.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO teams VALUES(?,?,?)", (ident, encoded(board), manual))
        db.execute("""INSERT INTO schedules(id,fingerprint,state,expires,calls,chars)
                   VALUES(?,?,?,?,?,?)""", (ident, key, "active", time.time()+86400, calls, chars))
    return ident


def _load(db, ident):
    row = db.execute("SELECT * FROM teams WHERE id=?", (ident,)).fetchone()
    if not row:
        raise ValueError("unknown team run")
    return json.loads(row["board"]), bool(row["manual"]), schedules.details(db, ident)


def _turns(db, ident, rev):
    return {r["actor"]: r for r in db.execute(
        "SELECT * FROM team_turns WHERE run=? AND revision=?", (ident, rev))}


def read(ex, ident, actor=None, revision=None):
    with ex.connect() as db:
        db.execute("BEGIN")
        board, manual, quota = _load(db, ident)
        quota.pop("fingerprint")
        turns = _turns(db, ident, board["revision"])
        available = [a for a in protocol.pending(board) if a not in turns]
        log = [dict(r) for r in db.execute("""SELECT revision,actor,phase,status,started,ended,chars
            FROM team_turns WHERE run=? ORDER BY revision,actor""", (ident,))]
        result = dict(run=ident, board=board, manual=manual, budget=quota, turns=log,
                      pending=available, acceptance="peer review only",
                      independent_verification=artifact_verifier.summary(db, ident, board))
        if revision is not None:
            if type(revision) is not int or not 0 < revision < board["revision"]:
                raise ValueError("expected an already published round")
            result["past_answers"] = {a: json.loads(r["answer"])
                                      for a, r in _turns(db, ident, revision).items()}
        if manual and actor in available and quota["state"] == "active":
            result["turn"] = protocol.prompt(board, actor)
            result["format"] = protocol.SCHEMAS[board["phase"]]
        return result


def recent(ex):
    with ex.connect() as db:
        return [dict(row) for row in db.execute("""SELECT t.id,t.manual,
            CASE WHEN s.expires<=? AND s.state IN ('active','paused') THEN 'expired'
                 ELSE s.state END AS state,s.used,s.calls FROM teams t JOIN schedules s ON t.id=s.id
            ORDER BY t.rowid DESC LIMIT 20""", (time.time(),))]


def _publish(db, ident, board):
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


def _record(db, ident, board, actor, answer):
    protocol.check(board, actor, answer)
    if not db.execute("""UPDATE team_turns SET status='staged',answer=?,ended=?
            WHERE run=? AND revision=? AND actor=? AND status='running'""",
            (encoded(answer), time.time(), ident, board["revision"], actor)).rowcount:
        raise ValueError("stale or duplicate turn")


def _size(board, actor):
    return len(encoded(protocol.prompt(board, actor)))


def _reserve(db, ident, board, actor):
    size = _size(board, actor)
    if not schedules.charge(db, ident, size):
        raise ValueError("budget exhausted or inactive")
    db.execute("""INSERT INTO team_turns(run,revision,actor,phase,status,started,chars)
        VALUES(?,?,?,?,'running',?,?)""", (ident, board["revision"], actor, board["phase"], time.time(), size))


def submit(ex, ident, actor, revision, answer):
    """Bound external agents may only contribute to explicitly manual projects."""
    with ex.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        board, manual, quota = _load(db, ident)
        if (not manual or quota["state"] != "active" or type(revision) is not int
                or revision != board["revision"] or actor in _turns(db, ident, revision)):
            raise ValueError("manual turn unavailable")
        protocol.check(board, actor, answer)
        _reserve(db, ident, board, actor)
        _record(db, ident, board, actor, answer)
        published = _publish(db, ident, board)
        return dict(published=published, revision=board["revision"], phase=board["phase"])


def _invoke(ex, ident, board, actor, respond):
    try:
        with ex.connect() as db:
            if schedules.details(db, ident)["state"] != "active":
                raise ValueError("approval changed before launch")
        answer = respond(protocol.prompt(board, actor), protocol.SCHEMAS[board["phase"]])
        with ex.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if schedules.details(db, ident)["state"] not in ("active", "paused"):
                raise ValueError("approval expired or revoked")
            _record(db, ident, board, actor, answer)
    except Exception:
        with ex.connect() as db:
            db.execute("""UPDATE team_turns SET status='uncertain',ended=?
                WHERE run=? AND revision=? AND actor=? AND status='running'""",
                (time.time(), ident, board["revision"], actor))
        raise


def run(ex, ident, goal, calls, chars, models, *, factory=hosts.team_responder, emit=None):
    """Resume only with the same operator-approved inputs. Never resubmit an uncertain call."""
    key = config(ex, goal, calls, chars, False, models)
    clients = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        while True:
            with ex.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                board, manual, quota = _load(db, ident)
                if manual or key != quota["fingerprint"] or board["goal"] != goal or board["models"] != models:
                    raise ValueError("operator inputs differ from approval")
                if quota["state"] != "active":
                    break
                rows = _turns(db, ident, board["revision"])
                if rows:
                    if _publish(db, ident, board):
                        continue
                    # Another process owns this round, or the provider outcome is unknown.
                    break
                actors = protocol.pending(board)
                if (quota["used"] + len(actors) > quota["calls"] or
                        quota["spent"] + sum(_size(board, a) for a in actors) > quota["chars"]):
                    db.execute("UPDATE schedules SET state='budget' WHERE id=?", (ident,))
                    break
                if all(a in clients for a in actors):
                    for actor in actors:
                        _reserve(db, ident, board, actor)
                    dispatch = True
                else:
                    dispatch = False
            if not dispatch:
                for actor in actors:
                    if actor not in clients:
                        clients[actor] = factory(ex.project, actor, models[actor])
                continue
            if emit:
                emit(dict(run=ident, revision=board["revision"], phase=board["phase"], agents=actors))
            jobs = [pool.submit(_invoke, ex, ident, board, a, clients[a]) for a in actors]
            for job in jobs:
                job.result()
    return read(ex, ident)
