"""Bounded local topic subscriptions. Only an operator-owned listener invokes a host."""
from __future__ import annotations

from contextlib import contextmanager
import time
import uuid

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
    db.execute("CREATE INDEX IF NOT EXISTS peer_owner_state ON peer_deliveries(owner,status,revision)")


def _eligible(db, topic):
    # Formal work and operator-directed topics retain their own approval flow.
    return not db.execute("SELECT 1 FROM tasks WHERE id=?", (topic,)).fetchone()


def publish(db, topic, author, revision, depth=0):
    """Enqueue as part of the checkpoint transaction. Replies can travel one hop."""
    if depth > 1:
        return
    db.execute("""INSERT INTO peer_deliveries(topic,agent,revision,depth,status,owner)
        SELECT topic,agent,?,?,'queued',owner FROM peer_listeners
        WHERE topic=? AND expires>? AND agent<>? AND (?=0 OR follow_up=1)""",
        (revision, depth, topic, time.time(), author.split(":", 1)[0], depth))


def presence(exchange, topic=None):
    """No private worker handles, commands or message bodies in discovery."""
    with exchange.connect() as db:
        listeners = db.execute("""SELECT topic,agent,model,follow_up FROM peer_listeners
            WHERE expires>? AND (? IS NULL OR topic=?) ORDER BY topic,agent LIMIT 100""",
            (time.time(), topic, topic))
        peers = [dict(row) for row in listeners]
        recent = db.execute("""SELECT d.topic,d.agent,d.revision,d.depth,
            CASE WHEN d.status IN ('running','queued') AND NOT EXISTS
                (SELECT 1 FROM peer_listeners l WHERE l.owner=d.owner AND l.expires>?)
                THEN CASE WHEN d.status='running' THEN 'uncertain' ELSE 'cancelled' END
                ELSE d.status END AS status,d.reply,d.returned
            FROM peer_deliveries d WHERE (? IS NULL OR d.topic=?) ORDER BY d.rowid DESC LIMIT 30""",
            (time.time(), topic, topic))
        return {"online": peers, "recent": [dict(row) for row in recent]}


def complete(db, delivery, topic, agent, revision):
    """Fence a late result and acknowledge it atomically with its new revision."""
    owner, base, depth = delivery
    changed = db.execute("""UPDATE peer_deliveries SET status='done',reply=?
        WHERE topic=? AND agent=? AND revision=? AND depth=? AND owner=? AND status='running'
        AND EXISTS (SELECT 1 FROM peer_listeners WHERE topic=? AND agent=? AND owner=? AND expires>?)""",
        (revision, topic, agent, base, depth, owner, topic, agent, owner, time.time()))
    if changed.rowcount != 1 or not _eligible(db, topic):
        raise ValueError("expired delivery or task changed")


class Listener:
    """One foreground worker per project, topic and agent. Never execute stored commands."""
    def __init__(self, exchange, topic, agent, model, *, follow_up=False, ttl=60):
        binding(agent)
        task_scope(topic)
        if not agent or not model or len(model) > 128 or not 5 <= ttl <= 3600:
            raise ValueError("provide an agent, model and lease of 5..3600 seconds")
        self.exchange, self.topic, self.agent = exchange, topic, agent
        self.model, self.ttl = model, ttl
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
            # A previous process might have reached the provider. Never resubmit blindly.
            db.execute("""UPDATE peer_deliveries SET status=CASE WHEN status='running'
                THEN 'uncertain' ELSE 'cancelled' END WHERE topic=? AND agent=?
                AND status IN ('queued','running')""", self.key)
            db.execute("INSERT OR REPLACE INTO peer_listeners VALUES (?,?,?,?,?,?)",
                       (*self.key, self.model, self.owner, now + self.ttl, self.follow_up))
        return self

    def __exit__(self, *_):
        with self._write() as db:
            db.execute("""UPDATE peer_deliveries SET status=CASE WHEN status='running'
                THEN 'uncertain' ELSE 'cancelled' END WHERE owner=? AND status IN ('queued','running')""",
                       (self.owner,))
            db.execute("DELETE FROM peer_listeners WHERE owner=?", (self.owner,))

    def _claim(self):
        from .directions import read
        with self._write() as db:
            now = time.time()
            if not _eligible(db, self.topic) or read(db, self.topic):
                raise ValueError("task now requires an operator")
            lease = db.execute("""UPDATE peer_listeners SET expires=?
                WHERE topic=? AND agent=? AND owner=? AND expires>?""",
                (now + self.ttl, *self.key, self.owner, now))
            if lease.rowcount != 1:
                raise ValueError("listener lease expired")
            if db.execute("SELECT 1 FROM peer_deliveries WHERE owner=? AND status='running'",
                          (self.owner,)).fetchone():
                return None
            row = db.execute("""SELECT revision,depth FROM peer_deliveries
                WHERE owner=? AND status='queued' ORDER BY revision DESC LIMIT 1""",
                (self.owner,)).fetchone()
            if row is None:
                return None
            revision = row["revision"]
            head = db.execute("SELECT revision FROM task_handoffs WHERE task_id=?", (self.topic,)).fetchone()
            db.execute("""UPDATE peer_deliveries SET status='superseded'
                WHERE owner=? AND status='queued' AND revision<?""", (self.owner, head["revision"]))
            if revision != head["revision"]:
                return None
            db.execute("""UPDATE peer_deliveries SET status='running'
                WHERE owner=? AND revision=? AND status='queued'""", (self.owner, revision))
            return self.owner, revision, row["depth"]

    def step(self, respond):
        delivery = self._claim()
        if not delivery:
            return None
        _, revision, depth = delivery
        try:
            note = self.exchange.task_handoff(self.topic)
            if (note["revision"] != revision or note.get("direction") or note["mode"] != "ad-hoc"
                    or note["progress"].get("question")):
                raise ValueError("topic changed or requires operator review")
            packet = {k: note[k] for k in ("task_id", "revision", "author", "summary", "progress")}
            packet.update(agent=self.agent, model=self.model, depth=depth)
            reply = respond(packet)
            with self._write() as db:
                db.execute("UPDATE peer_deliveries SET returned=1 WHERE owner=? AND revision=?",
                           (self.owner, revision))
            if not isinstance(reply, str) or not reply.strip() or len(reply) > 1200:
                raise ValueError("expected a nonempty response of at most 1200 characters")
            saved = self.exchange.task_handoff(self.topic, reply.strip(), revision,
                                               author=self.agent, files=[], append=True,
                                               _delivery=delivery)
            return dict(topic=self.topic, agent=self.agent, model=self.model,
                        received=revision, reply=saved["revision"], depth=depth)
        except BaseException:
            with self._write() as db:
                db.execute("""UPDATE peer_deliveries SET status='uncertain'
                    WHERE owner=? AND revision=? AND status='running'""", (self.owner, revision))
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
