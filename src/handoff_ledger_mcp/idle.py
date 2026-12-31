"""Idle stdio connections retain a small controller, never an SDK per dormant chat.

Only the two handshake frames can be replayed. No tool arguments, conversation
bodies, credentials or transport state are written to disk by this controller.
"""
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import site
import sys
from threading import Lock, Thread
from time import monotonic

IDLE = 60
CHECK = 45
_READY = b"LEDGER/1\n"
_STATE = b"LEDGER/STATE "
_SETTLED = b"LEDGER/SETTLED "


def _encode(value):
    return json.dumps(value, separators=(",", ":"), default=str).encode() + b"\n"


def _packet(line):
    try:
        obj = json.loads(line)
        if isinstance(obj, dict) and obj.get("jsonrpc") == "2.0":
            return obj
    except (ValueError, RecursionError):
        pass
    return {}


class _WorkerPipe:
    """Adapt only the private controller pipe, never a public SDK connection."""
    @staticmethod
    def recv_bytes():
        return sys.stdin.buffer.readline()

    @staticmethod
    def send_bytes(frame):
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()


def _worker():
    # Read a private bootstrap frame before handing the original pipe to the SDK.
    from .runtime import _load_worker
    Exchange, serve = _load_worker()
    config = json.loads(sys.stdin.buffer.readline())
    exchange = Exchange(**config["project"])
    sys.stdout.buffer.write(_READY)
    sys.stdout.buffer.flush()
    state = {}
    from .runtime import _Streams
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as control:
        serve(exchange, **config["options"], _resume=config["resume"], _save=state,
              _streams=_Streams(_WorkerPipe()))
        control.write(_STATE + _encode(state))


class Link:
    def __init__(self, exchange, options, output, *, single_stdio=False):
        self.single_stdio = single_stdio
        self.exchange = exchange
        self.options = options
        self.output = output
        self.process = None
        self.thread = None
        self.snapshot = None
        self.hello = self.initialized = None
        self.handshake_ok = False
        self.lock = Lock()
        self.inflight = set()
        self.pinned = False
        self.stateless = False
        self.on_ready = None
        self.last = monotonic()
        self.list_id = None
        self.catalog = None

    def _notify_ready(self):
        # Under self.lock, once per controller, including across worker suspension.
        if self.on_ready and (self.stateless or (self.handshake_ok and self.initialized)):
            callback, self.on_ready = self.on_ready, None
            callback()

    def start(self):
        ex = self.exchange
        project = dict(project=str(ex.project), exchange_dir=ex.exchange_dir_name, memory_dir=ex.memory_dir_name)
        config = dict(project=project, options=self.options, resume=self.snapshot)
        from .runtime import _job_owner, connect
        # One stdio Link per launcher. In a Windows job, the owner PID
        # already prevents any other launcher from sharing this host.
        # Embedded Links in a single process can still share as before.
        private = self.single_stdio and _job_owner() is not None
        proc = None if private else connect(config)
        if proc is None or not proc.ready():
            # A transient failure is safe to retry only before forwarding any client frame.
            for attempt in range(2):
                proc = None
                try:
                    proc = self._dedicated(config)
                    if proc.stdout.readline().rstrip() == _READY.rstrip():
                        break
                except OSError:
                    pass
                if proc is not None:
                    self._discard(proc)
                if attempt:
                    raise RuntimeError("Ledger worker startup failed twice")
        # Never retry a handshake or business frame after this point.
        self.process = proc
        self._attach(proc)

    def _dedicated(self, config):
        # User installs may depend on the original per-user site. Never prepend cwd.
        code = ("import sys,site;"
                "site.addsitedir(sys.argv[2]) if sys.argv[2] else None;"
                "sys.path.insert(0,sys.argv[1]);"
                "from handoff_ledger_mcp.idle import _worker;_worker()")
        user_site = site.getusersitepackages() if site.ENABLE_USER_SITE else ""
        root = str(Path(__file__).resolve().parents[1])
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", code, root, user_site if user_site in sys.path else ""],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            proc.stdin.write(_encode(config))
            proc.stdin.flush()
        except (OSError, ValueError):
            self._discard(proc)
            raise
        return proc

    @staticmethod
    def _discard(proc):
        from contextlib import suppress
        for stream in (proc.stdin, proc.stdout):
            with suppress(OSError):
                stream.close()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def _attach(self, proc):
        if self.snapshot is not None and self.hello:
            proc.stdin.write(self.hello)
            proc.stdin.flush()
            reply = _packet(proc.stdout.readline())
            if "result" not in reply or reply.get("id") != _packet(self.hello)["id"]:
                raise RuntimeError("MCP handshake could not resume")
            proc.stdin.write(self.initialized)
            proc.stdin.flush()
        self.snapshot = None
        self.thread = Thread(target=self._responses, args=(proc,), daemon=True)
        self.thread.start()

    def _responses(self, proc):
        for raw in proc.stdout:
            if raw.startswith(_STATE):
                self.snapshot = json.loads(raw[len(_STATE):])
                return
            if raw.startswith(_SETTLED):
                # A cancelled SDK request finished with no JSON-RPC response.
                # Never release an active call just because cancellation was requested.
                key = json.loads(raw[len(_SETTLED):])
                with self.lock:
                    self.inflight.discard(key)
                    if key == self.list_id:
                        self.list_id = self.catalog = None
                    self.last = monotonic()
                continue
            message = _packet(raw)
            with self.lock:
                if self.hello is None and "result" in message and "id" in message:
                    # The newer SDK can accept per-request envelopes with no handshake.
                    key = message["id"]
                    if type(key) in (int, str) and key in self.inflight:
                        self.stateless = True
                        self._notify_ready()
                if message.get("method") == "notifications/tools/list_changed":
                    self.list_id = self.catalog = None
                if self.list_id is not None and message.get("id") == self.list_id:
                    self.list_id = None
                    result = message.get("result")
                    if isinstance(result, dict) and len(raw) <= 65536:
                        self.catalog = result
                if self.hello and not self.handshake_ok and message.get("id") == self.hello_id:
                    self.handshake_ok = "result" in message
                    if not self.handshake_ok:
                        self.pinned = True
                    else:
                        self._notify_ready()
                if not message or ("method" in message and "id" in message):
                    self.pinned = True
                elif "id" in message:
                    if type(message["id"]) in (int, str):
                        self.inflight.discard(message["id"])
                    else:
                        self.pinned = True
                    self.last = monotonic()
            self.output.write(raw)
            self.output.flush()
            del raw, message

    def forward(self, raw):
        message = _packet(raw)
        method = message.get("method")
        if (self.initialized and self.handshake_ok and not self.pinned and not self.inflight
                and type(message.get("id")) in (int, str) and message.get("params") in (None, {})
                and (method == "ping" or (method == "tools/list" and self.catalog is not None))):
            self.output.write(_encode(dict(jsonrpc="2.0", id=message["id"],
                                           result={} if method == "ping" else self.catalog)))
            self.output.flush()
            return
        if self.process is None:
            self.start()
        with self.lock:
            self.last = monotonic()
            if not message or not isinstance(method, str):
                self.pinned = True
            if method == "tools/list" and message.get("params") in (None, {}) and not self.inflight:
                self.list_id = message.get("id")
            elif method == "tools/call":
                self.list_id = self.catalog = None
            if method == "initialize":
                if self.hello or self.stateless or len(raw) > 65536 or "id" not in message:
                    self.pinned = True
                else:
                    self.hello = raw
                    self.hello_id = message["id"]
            elif method == "notifications/initialized" and self.hello and "id" not in message:
                if not self.initialized and len(raw) <= 4096:
                    self.initialized = raw
                    self._notify_ready()
            if "id" in message:
                key = message["id"]
                if type(key) not in (int, str) or key in self.inflight:
                    self.pinned = True
                elif not self.pinned:
                    self.inflight.add(key)
        self.process.stdin.write(raw)
        self.process.stdin.flush()

    def idle(self, seconds=IDLE):
        with self.lock:
            ready = (self.initialized and self.handshake_ok) or self.stateless
            if (not self.process or self.pinned or self.inflight or not ready
                    or monotonic() - self.last < seconds):
                return False
        self.close()
        if self.snapshot is None:
            raise RuntimeError("Ledger could not suspend this connection")
        return True

    def close(self):
        proc, self.process = self.process, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        finally:
            if self.thread:
                self.thread.join()
                self.thread = None
            proc.stdout.close()
            if proc.wait():
                raise RuntimeError("Ledger worker exited unexpectedly")

    def observe(self):
        if self.snapshot and self.snapshot.get("watching"):
            from .activity import observe_safely
            from .launcher import Project
            if isinstance(self.exchange, Project):
                self.exchange = self.exchange.for_watch()
            observe_safely(self.exchange, self.snapshot["watching"])


def serve(exchange, *, idle_seconds=IDLE, sync_memory=None, **options):
    # A bounded queue applies backpressure. No SDK imports on the idle side.
    incoming = Queue(maxsize=2)

    def read():
        try:
            with os.fdopen(os.dup(sys.stdin.fileno()), "rb") as pipe:
                for line in pipe:
                    incoming.put(line)
                    del line
        finally:
            incoming.put(None)

    collector = None
    if sync_memory:
        from .collect import Collector
        collector = Collector(exchange.project, exchange.memory_dir_name, sync_memory)
    link = Link(exchange, options, sys.stdout.buffer, single_stdio=True)
    if collector:
        link.on_ready = collector.thread.start
    Thread(target=read, daemon=True).start()
    deadline = monotonic() + CHECK
    try:
        while True:
            try:
                packet = incoming.get(timeout=max(.05, min(5, deadline-monotonic())))
            except Empty:
                if link.process and link.process.poll() is not None:
                    raise RuntimeError("Ledger worker disconnected")
                link.idle(idle_seconds)
                if monotonic() >= deadline:
                    link.observe()
                    deadline = monotonic() + CHECK
                continue
            if packet is None:
                break
            link.forward(packet)
            del packet
            if monotonic() >= deadline:
                link.idle(idle_seconds)
                link.observe()
                deadline = monotonic() + CHECK
    finally:
        if collector:
            with link.lock:
                link.on_ready = None
            collector.close()
        if link.process:
            proc = link.process
            link.close()
            if os.name == "nt" and hasattr(proc, "wait_for_host_exit"):
                proc.wait_for_host_exit()
        else:
            link.observe()
