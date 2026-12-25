"""Bounded local topic subscriptions. Only an operator-owned listener invokes a host."""
from __future__ import annotations

from contextlib import contextmanager
import time
import uuid

from . import schedules, token_budget
from .agent_memory import binding
from .integrity import task_scope


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS peer_listeners(
        topic TEXT, agent TEXT, model TEXT NOT NULL, owner TEXT NOT NULL,
        expires REAL NOT NULL, follow_up INTEGER NOT NULL,
        PRIMARY KEY(topic, agent))""")
    db.execute("""CREATE TABLE IF NOT EXISTS peer_deliveries(
        topic TEXT, agent TEXT, revision INTEGER, depth INTEGER NOT NULL,
        status TEXT NOT NULL, owner TEXT NOT NULL, reply INTEGER, returned INTEGER DEFAULT 0,
        PRIMARY KEY(topic, agent, revision))""")
    if "returned" not in {r[1] for r in db.execute("PRAGMA table_info(peer_deliveries)")}:
        db.execute("ALTER TABLE peer_deliveries ADD COLUMN returned INTEGER DEFAULT 0")
    if "plan" not in {r[1] for r in db.execute("PRAGMA table_info(peer_listeners)")}:
        db.execute("ALTER TABLE peer_listeners ADD COLUMN plan TEXT")
    schedules.initialize(db)
    db.execute("CREATE INDEX IF NOT EXISTS peer_owner_state ON peer_deliveries(owner,status,revision)")


def _eligible(db, topic):
    # Formal work and operator-directed topics retain their own approval flow.
    return not db.execute("SELECT 1 FROM tasks WHERE id=?", (topic,)).fetchone()


def publish(db, topic, author, revision, depth=0):
    """Enqueue as part of the checkpoint transaction. Replies can travel one hop."""
    if depth > 1:
        return
    schedules.enqueue(db, topic, author, revision, depth)
    db.execute("""INSERT INTO peer_deliveries(topic,agent,revision,depth,status,owner)
        SELECT topic,agent,?,?,'queued',owner FROM peer_listeners
        WHERE plan IS NULL AND topic=? AND expires>? AND agent<>? AND (?=0 OR follow_up=1)""",
        (revision, depth, topic, time.time(), author.split(":", 1)[0], depth))


def presence(exchange, topic=None):
    """No private worker handles, commands or message bodies in discovery."""
    with exchange.connect() as db:
        listeners = db.execute("""SELECT topic,agent,model,follow_up FROM peer_listeners
            WHERE expires>? AND (? IS NULL OR topic=?) ORDER BY topic,agent LIMIT 100""",
            (time.time(), topic, topic))
        peers = [dict(row) for row in listeners]
        recent = db.execute("""SELECT d.topic,d.agent,d.revision,d.depth,
            CASE WHEN d.plan IS NOT NULL AND d.status IN ('queued','staged','running') AND EXISTS
                (SELECT 1 FROM schedules s WHERE s.id=d.plan AND s.expires<=?) THEN 'expired'
                WHEN (d.status='running' OR (d.status='queued' AND d.plan IS NULL)) AND NOT EXISTS
                (SELECT 1 FROM peer_listeners l WHERE l.owner=d.owner AND l.expires>?)
                THEN CASE WHEN d.status='running' THEN 'uncertain' ELSE 'cancelled' END
                ELSE d.status END AS status,d.reply,d.returned,d.input_chars
            FROM peer_deliveries d WHERE (? IS NULL OR d.topic=?) ORDER BY d.rowid DESC LIMIT 30""",
            (time.time(), time.time(), topic, topic))
        subscriptions = db.execute("""SELECT r.topic,r.agent,r.quota,r.used,s.state,s.expires,
            s.calls-s.used AS remaining_calls,s.chars-s.spent AS remaining_chars,
            s.token_limit,
            CASE WHEN s.token_limit IS NULL THEN NULL
                 ELSE s.token_limit-s.token_spent-s.token_reserved END AS remaining_tokens,
            s.pause_reason
            FROM routes r JOIN schedules s ON r.plan=s.id
            WHERE s.state IN ('active','paused') AND s.expires>? AND (? IS NULL OR r.topic=?)
            ORDER BY r.topic,r.agent LIMIT 100""", (time.time(), topic, topic))
        return {"online": peers, "recent": [dict(row) for row in recent],
                "subscriptions": [dict(row) for row in subscriptions]}


def complete(db, delivery, topic, agent, revision, sources):
    """Fence a late result and acknowledge it atomically with its new revision."""
    from .peer_context import digest, memory_block
    owner, base, depth, mode, expected = delivery
    if digest(memory_block(sources, topic, mode)) != expected:
        raise ValueError("shared memory changed during inference")
    changed = db.execute("""UPDATE peer_deliveries SET status='done',draft=NULL,reply=?
        WHERE topic=? AND agent=? AND revision=? AND depth=? AND owner=? AND status='staged'
        AND (plan IS NULL OR EXISTS (SELECT 1 FROM schedules s WHERE s.id=plan
            AND s.state='active' AND s.expires>?))
        AND EXISTS (SELECT 1 FROM peer_listeners WHERE topic=? AND agent=? AND owner=? AND expires>?)""",
        (revision, topic, agent, base, depth, owner, time.time(), topic, agent, owner, time.time()))
    if changed.rowcount != 1 or not _eligible(db, topic):
        raise ValueError("expired delivery or task changed")


class Listener:
    """One foreground worker per project, topic and agent. Never execute stored commands."""
    def __init__(self, exchange, topic, agent, model, *, follow_up=False, ttl=60, plan=None, context="head"):
        binding(agent)
        task_scope(topic)
        if not agent or not model or len(model) > 128 or not 5 <= ttl <= 3600:
            raise ValueError("provide an agent, model and lease of 5..3600 seconds")
        self.exchange, self.topic, self.agent = exchange, topic, agent
        self.model, self.ttl = model, ttl
        self.plan, self.context = plan, context
        self.follow_up = bool(follow_up)
        self.owner = uuid.uuid4().hex
        self.key = (topic, agent)

    @contextmanager
    def _write(self):
        with self.exchange.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def __enter__(self):
        from .directions import read
        with self._write() as db:
            now = time.time()
            current = db.execute("SELECT expires FROM peer_listeners WHERE topic=? AND agent=?",
                                 self.key).fetchone()
            if current and current["expires"] > now:
                raise ValueError("listener already active for this agent and topic")
            if not _eligible(db, self.topic) or read(db, self.topic):
                raise ValueError("automatic listeners require an undirected ad-hoc topic")
            route = db.execute("""SELECT r.plan FROM routes r JOIN schedules s ON s.id=r.plan
                WHERE topic=? AND agent=? AND s.state IN ('active','paused') AND s.expires>?""",
                (*self.key, now)).fetchone()
            if (route[0] if route else None) != self.plan:
                raise ValueError("route approval mismatch")
            db.execute("""UPDATE peer_deliveries SET status='uncertain'
                WHERE topic=? AND agent=? AND status='running'""", self.key)
            token_budget.mark_uncertain_for_route(db, *self.key)
            db.execute("""UPDATE peer_deliveries SET status='cancelled'
                WHERE topic=? AND agent=? AND plan IS NULL AND status='queued'""", self.key)
            db.execute("""UPDATE peer_deliveries SET owner=? WHERE topic=? AND agent=? AND plan=?
                AND status IN ('queued','staged')""", (self.owner, *self.key, self.plan))
            db.execute("""INSERT OR REPLACE INTO peer_listeners
                (topic,agent,model,owner,expires,follow_up,plan) VALUES (?,?,?,?,?,?,?)""",
                (*self.key, self.model, self.owner, now + self.ttl, self.follow_up, self.plan))
        return self

    def __exit__(self, *_):
        with self._write() as db:
            db.execute("""UPDATE peer_deliveries SET status=CASE WHEN status='running'
                THEN 'uncertain' ELSE 'cancelled' END WHERE owner=? AND
                (status='running' OR (plan IS NULL AND status='queued'))""", (self.owner,))
            token_budget.mark_uncertain_for_owner(db, self.owner)
            db.execute("DELETE FROM peer_listeners WHERE owner=?", (self.owner,))

    def renew(self, db):
        now = time.time()
        if not db.execute("""UPDATE peer_listeners SET expires=?
                WHERE topic=? AND agent=? AND owner=? AND expires>?""",
                (now + self.ttl, *self.key, self.owner, now)).rowcount:
            raise ValueError("listener lease expired")
        if self.plan:
            db.execute("""UPDATE schedules SET expires=? WHERE id=? AND transient=1 AND expires>?
                          AND state IN ('active','paused')""", (now + self.ttl, self.plan, now))

    def _claim(self):
        from .directions import read
        with self._write() as db:
            self.renew(db)
            if self.plan and schedules.details(db, self.plan)["state"] != "active":
                return None
            if not _eligible(db, self.topic) or read(db, self.topic):
                db.execute("""UPDATE peer_deliveries SET status='blocked' WHERE owner=?
                    AND status IN ('queued','staged')""", (self.owner,))
                return None
            if db.execute("SELECT 1 FROM peer_deliveries WHERE owner=? AND status='running'",
                          (self.owner,)).fetchone():
                return None
            db.execute("""UPDATE peer_deliveries SET status='superseded'
                WHERE owner=? AND status IN ('queued','staged') AND revision<>(
                SELECT revision FROM task_handoffs WHERE task_id=?)""", (self.owner, self.topic))
            row = db.execute("""SELECT revision,depth,draft,status,context_hash FROM peer_deliveries
                WHERE owner=? AND status IN ('staged','queued') ORDER BY revision DESC LIMIT 1""",
                (self.owner,)).fetchone()
            if not row:
                return None
            return row

    def _reserve(self, revision, size, context_hash, est_input_tokens=None):
        from .directions import read
        from .integrity import snapshot
        from .peer_context import digest, memory_block
        with snapshot(self.exchange, self.context != "head", None,
                      include_pins=True) as sources, self._write() as db:
            self.renew(db)
            if self.plan and schedules.details(db, self.plan)["state"] != "active":
                return False
            if digest(memory_block(sources, self.topic, self.context)) != context_hash:
                raise ValueError("shared memory changed before dispatch")
            if read(db, self.topic) or not _eligible(db, self.topic):
                return False
            if not db.execute("""SELECT 1 FROM peer_deliveries
                    WHERE owner=? AND revision=? AND status='queued' AND revision=(
                    SELECT revision FROM task_handoffs WHERE task_id=?)""",
                    (self.owner, revision, self.topic)).fetchone():
                return False
            est_in = est_input_tokens if est_input_tokens is not None else max(1, (size + 3) // 4)
            if self.plan:
                outcome = schedules.reserve_dispatch(
                    db,
                    self.plan,
                    *self.key,
                    size,
                    revision=revision,
                    model=self.model,
                    est_input_tokens=est_in,
                )
                if outcome == "paused":
                    return False
                if outcome != "reserved":
                    db.execute("""UPDATE peer_deliveries SET status='budget',input_chars=?,context_hash=?
                        WHERE owner=? AND revision=? AND status='queued'""",
                        (size, context_hash, self.owner, revision))
                    return False
            else:
                token_budget.record_reservation(
                    db,
                    plan="",
                    topic=self.topic,
                    agent=self.agent,
                    revision=revision,
                    model=self.model,
                    reserved_tokens=token_budget.reservation_tokens(est_in),
                    est_input_tokens=est_in,
                )
            if not db.execute("""UPDATE peer_deliveries SET status='running',input_chars=?,context_hash=?
                    WHERE owner=? AND revision=? AND status='queued' AND revision=(
                    SELECT revision FROM task_handoffs WHERE task_id=?)""",
                    (size, context_hash, self.owner, revision, self.topic)).rowcount:
                raise ValueError("delivery state changed during reservation")
            return True

    def _stage(self, revision, reply, *, usage=None):
        from .exchange import validated
        reply = validated(reply, 1200).strip()
        with self._write() as db:
            if db.execute("SELECT 1 FROM tasks WHERE claim IS NOT NULL AND instr(?,claim)>0",
                          (reply,)).fetchone():
                raise ValueError("task claim in response")
            if not db.execute("""UPDATE peer_deliveries SET returned=1,draft=?,status='staged'
                WHERE owner=? AND revision=? AND status='running'""",
                (reply, self.owner, revision)).rowcount:
                raise ValueError("late or revoked response")
            token_budget.reconcile(
                db,
                self.plan or "",
                self.topic,
                self.agent,
                revision,
                reply_text=reply,
                raw_usage=usage,
            )
        return reply

    def _reserve_more(self, revision, size, context_hash):
        """Charge each continuation before dispatch, under the original approval."""
        from .directions import read
        from .integrity import snapshot
        from .peer_context import MAX_TOTAL_INPUT_CHARS, digest, memory_block
        with snapshot(self.exchange, self.context != "head", None,
                      include_pins=True) as sources, self._write() as db:
            self.renew(db)
            if digest(memory_block(sources, self.topic, self.context)) != context_hash:
                raise ValueError("shared memory changed before context continuation")
            if read(db, self.topic) or not _eligible(db, self.topic):
                raise ValueError("topic outside approved scope")
            changed = db.execute("""UPDATE peer_deliveries SET input_chars=input_chars+?
                WHERE owner=? AND revision=? AND status='running' AND input_chars+?<=?
                AND revision=(SELECT revision FROM task_handoffs WHERE task_id=?)""",
                (size, self.owner, revision, size, MAX_TOTAL_INPUT_CHARS, self.topic))
            if not changed.rowcount:
                raise ValueError("stale delivery or total input limit exceeded")
            if self.plan and not schedules.reserve(db, self.plan, *self.key, size):
                raise ValueError("context continuation budget exhausted or approval inactive")

    def _respond(self, respond, packet, revision, memory_hash, initial_chars):
        from .exchange import validated
        from .peer_context import MAX_TOTAL_INPUT_CHARS, OmittedContextReader, encoded
        # The model supplies only a reference and slice parameters, never scope,
        # context mode, freshness guards or a replacement budget.
        extra = packet.get("context", {})
        refs = {item["ref"]: item for key in (
            "omitted_memory_refs", "omitted_project_refs", "omitted_history_refs"
        ) for item in extra.get(key, [])}
        reader = None
        while True:
            answer = respond(packet)
            if not isinstance(answer, dict):
                return answer
            if set(answer) != {"read_omitted"} or not isinstance(answer["read_omitted"], dict):
                raise ValueError("expected summary or one read_omitted request")
            request = answer["read_omitted"]
            if (not {"ref"} <= set(request) <= {"ref", "cursor", "size", "query"}
                    or not isinstance(request["ref"], str) or request["ref"] not in refs):
                raise ValueError("omitted reference outside the delivered context")
            if reader is None:
                reader = OmittedContextReader(
                    self.exchange, self.topic, mode=self.context, expected_revision=revision,
                    expected_context_hash=memory_hash, initial_input_chars=initial_chars)
            source = refs[request["ref"]]
            page = reader.read(**request, expected_seq=source.get("seq"))
            # Hosts are stateless: repeated packet data and previous pages count
            # again on every invocation, not just the new slice.
            packet = dict(packet, omitted_reads=[*packet.get("omitted_reads", []), page])
            data = validated(encoded(packet), MAX_TOTAL_INPUT_CHARS)
            size = len(data)
            reader.charge_input(size - page["returned_chars"])
            self._reserve_more(revision, size, memory_hash)

    def step(self, respond, *, prepare=None):
        from .exchange import validated
        from .peer_context import HISTORY_KEYS, MAX_TOTAL_INPUT_CHARS, context, digest, encoded
        row = self._claim()
        if not row:
            return None
        revision, depth = row["revision"], row["depth"]
        delivery = self.owner, revision, depth
        key = self.owner, revision
        acquired = False
        try:
            if row["status"] == "queued":
                note = self.exchange.task_handoff(self.topic)
                if (note["revision"] != revision or note.get("direction") or note["mode"] != "ad-hoc"
                        or note["progress"].get("question")):
                    raise ValueError("topic changed or requires operator review")
                packet = {k: note[k] for k in ("task_id", "revision", "author", "summary", "progress")}
                packet.update(agent=self.agent, model=self.model, depth=depth)
                extra = context(self.exchange, self.topic, revision, self.context)
                if extra:
                    packet["context"] = extra
                data = validated(encoded(packet), MAX_TOTAL_INPUT_CHARS)
                memory_hash = digest({k: v for k, v in extra.items() if k not in HISTORY_KEYS})
                if prepare:
                    respond = prepare()
                acquired = self._reserve(
                    revision, len(data), memory_hash,
                    est_input_tokens=token_budget.estimate_tokens(data),
                )
                if not acquired:
                    return None
                raw_reply = self._respond(respond, packet, revision, memory_hash, len(data))
                if isinstance(raw_reply, token_budget.ReplyWithUsage):
                    reply = self._stage(revision, raw_reply.summary, usage=raw_reply.usage)
                else:
                    reply = self._stage(revision, raw_reply)
            else:
                reply = validated(row["draft"], 1200)
                memory_hash = row["context_hash"]
            if self.plan:
                with self.exchange.connect() as db:
                    if schedules.details(db, self.plan)["state"] != "active":
                        return None
            saved = self.exchange.task_handoff(self.topic, reply, revision,
                                               author=self.agent, files=[], append=True,
                                               _delivery=delivery + (self.context, memory_hash))
            return dict(topic=self.topic, agent=self.agent, model=self.model,
                        received=revision, reply=saved["revision"], depth=depth,
                        recovered=row["status"] == "staged")
        except Exception as exc:
            with self._write() as db:
                if acquired:
                    db.execute("""UPDATE peer_deliveries SET status='uncertain'
                        WHERE owner=? AND revision=? AND status='running'""", key)
                    token_budget.mark_uncertain(db, self.plan or "", self.topic, self.agent, revision)
                elif row["status"] == "queued":
                    db.execute("""UPDATE peer_deliveries SET status='blocked'
                        WHERE owner=? AND revision=? AND status='queued'""", key)
                if isinstance(exc, ValueError):
                    db.execute("""UPDATE peer_deliveries SET status=CASE WHEN plan IS NULL
                        THEN 'uncertain' ELSE 'conflict' END WHERE owner=? AND revision=?
                        AND status='staged' AND (plan IS NULL OR EXISTS (
                        SELECT 1 FROM schedules s WHERE s.id=plan AND s.state='active'))""", key)
            raise

    def run(self, respond, *, limit=1, idle=60, interval=0.5, emit=None):
        if type(limit) is not int or not 1 <= limit <= 100 or not 1 <= idle <= 86400:
            raise ValueError("limit must be 1..100 and idle must be 1..86400 seconds")
        if not 0.05 <= interval < self.ttl / 2:
            raise ValueError("invalid poll interval")
        deadline = time.monotonic() + idle
        results = []
        while len(results) < limit and time.monotonic() < deadline:
            item = self.step(respond)
            if item is None:
                time.sleep(interval)
                continue
            results.append(item)
            if emit:
                emit(item)
            deadline = time.monotonic() + idle
        return results


def watch(exchange, topic, revision=0, seq=0, idle=60):
    """Local JSON-line notifications. Readers persist positions outside the project."""
    from .memory_flow import MemoryFlow
    from .paths import safe_subdir

    scope = task_scope(topic)
    if min(revision, seq) < 0 or not 1 <= idle <= 86400:
        raise ValueError("negative cursor or idle outside 1..86400")
    memory = None
    previous = None
    root = safe_subdir(exchange.project, exchange.memory_dir_name)
    deadline = time.monotonic() + idle
    while time.monotonic() < deadline:
        with exchange.connect() as db:
            updates = db.execute("""SELECT revision,author FROM handoff_history
                WHERE task_id=? AND revision>? ORDER BY revision LIMIT 50""",
                (topic, revision)).fetchall()
        for row in updates:
            revision = row["revision"]
            yield dict(event="handoff", topic=topic, author=row["author"], revision=revision)
        if memory is None and (root / "events").is_dir():
            memory = MemoryFlow(str(exchange.project), memory_dir=exchange.memory_dir_name)
        events = []
        if memory:
            events = memory.events_after(scope, seq)
            for item in events:
                seq = item["seq"]
                yield dict(event="memory", topic=topic, **item)
        state = presence(exchange, topic)
        if state != previous or updates or events:
            if state != previous:
                yield dict(event="listeners", topic=topic, **state)
                previous = state
            deadline = time.monotonic() + idle
        if len(updates) < 50 and len(events) < 50:
            time.sleep(0.5)
