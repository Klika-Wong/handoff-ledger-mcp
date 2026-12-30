"""Share SDK imports, never MCP sessions. Local pipes only, JSON frames only."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import site
import subprocess
import sys
from threading import Condition, Lock, Thread
from time import monotonic, sleep

from .idle import _READY, _SETTLED, _STATE, _encode
from .paths import is_link, normalize_system_prefix


def _environment():
    # Per-turn routing metadata must not leak to a sibling's subprocesses.
    ephemeral = {"CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_TOOL_CALL_ID"}
    return {k: v for k, v in os.environ.items() if k not in ephemeral}


def _job_owner():
    """A Windows launcher can reap a complete job when its client exits."""
    if os.name != "nt":
        return None
    import ctypes
    # A nested job's immediate flags cannot establish the lifetime of
    # its parents. Only share across controllers known to be outside jobs.
    in_job = ctypes.c_int()
    current = ctypes.c_void_p(-1)  # Windows current-process pseudo-handle
    if ctypes.windll.kernel32.IsProcessInJob(current, None, ctypes.byref(in_job)) and not in_job.value:
        return None
    return os.getpid()


def _scope(project):
    from . import __version__
    # Include the effective environment (including provider settings), but
    # never serialize it to the broker or write it to the runtime directory.
    values = [__version__, sys.executable, __file__, os.getcwd(), project, _job_owner(),
              site.ENABLE_USER_SITE, sorted(_environment().items())]
    return hashlib.sha256(_encode(values)).hexdigest()[:32]


def _directory():
    if os.name == "nt":
        base = Path.home() / "AppData" / "Local"
        if not base.is_dir():
            raise OSError("no private runtime directory")
        folder = base / "HandoffLedger-IPC"
    else:
        # On macOS /tmp is a system alias. Expand the full child path so
        # the startup lock can still reject every other symlink in its path.
        folder = normalize_system_prefix(Path("/tmp") / ("hl-ipc-" + str(os.geteuid())))
    folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if is_link(folder) or not folder.is_dir() or (
            os.name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)):
        raise OSError("unsafe runtime directory")
    return folder


def _address(folder, name):
    if len(name) != 32 or not all(c in "0123456789abcdef" for c in name):
        raise ValueError("invalid local endpoint")
    return "\\\\.\\pipe\\hl-" + name if os.name == "nt" else str(folder / name)


def _protect(data, scope, name, *, seal=False):
    # Unix sockets live inside an owner-only directory. On Windows use the
    # current user's DPAPI protection, bound to this unique pipe.
    if os.name != "nt":
        return None
    import win32crypt
    context = _encode([scope, name])
    try:
        if seal:
            return win32crypt.CryptProtectData(data, None, context, None, None, 1).hex()
        return win32crypt.CryptUnprotectData(bytes.fromhex(data), context, None, None, 1)[1]
    except Exception:
        raise ValueError("unavailable local pipe") from None


class _Writer:
    def __init__(self, pipe):
        self.pipe = pipe

    def write(self, data):
        self.pipe.send_bytes(data)

    def flush(self):
        pass

    def close(self):
        try:
            self.write(b"")
        except OSError:
            pass


class Channel:
    """Pipe adapter for Link. A broken live stream is never retried."""
    def __init__(self, pipe, pid):
        self.stdin = _Writer(pipe)
        self.stdout = self
        self.pipe = pipe
        self.pid = pid
        self.status = None

    def ready(self, timeout=5):
        """Only the bootstrap has been sent. No client request can be replayed."""
        try:
            if self.pipe.poll(timeout) and self.pipe.recv_bytes(32) == _READY:
                return True
        except (EOFError, OSError, ValueError):
            pass
        self.close()
        return False

    def readline(self):
        try:
            frame = self.pipe.recv_bytes()
        except (EOFError, OSError):
            self.status = 1
            return b""
        if frame.startswith(_STATE):
            self.status = 0
        return frame

    def __iter__(self):
        return iter(self.readline, b"")

    def close(self):
        self.pipe.close()

    def poll(self):
        return self.status

    def wait_for_host_exit(self):
        # On Windows an exiting shared host holds its original working directory
        # until process exit. Never terminate a host still serving a peer.
        import win32api
        import win32con
        import win32event
        try:
            handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, self.pid)
        except win32api.error:
            return  # Already stopped or inaccessible.
        try:
            win32event.WaitForSingleObject(handle, 1000)
        finally:
            handle.Close()

    def wait(self):
        return self.status if self.status is not None else 1


def _spawn(slot):
    user = site.getusersitepackages() if site.ENABLE_USER_SITE else ""
    root = str(Path(__file__).resolve().parents[1])
    code = ("import sys,site;"
            "site.addsitedir(sys.argv[2]) if sys.argv[2] else None;"
            "sys.path.insert(0,sys.argv[1]);"
            "from handoff_ledger_mcp.runtime import _host;_host(sys.argv[3])")
    proc = subprocess.Popen(
        [sys.executable, "-I", "-B", "-c", code, root, user if user in sys.path else "", slot.name],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=_environment(), close_fds=True, start_new_session=os.name != "nt",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    Thread(target=proc.wait, daemon=True).start()
    return proc


def _join(slot, config):
    from multiprocessing import AuthenticationError
    from multiprocessing.connection import Client

    try:
        if is_link(slot) or not slot.is_file():
            return None
        name, sealed, pid = json.loads(slot.read_bytes())
        pipe = Client(_address(slot.parent, name), authkey=_protect(sealed, slot.name, name))
        try:
            if pipe.poll(3) and pipe.recv_bytes(32) == b"open":
                pipe.send_bytes(_encode(config))
                return Channel(pipe, pid)
        except BaseException:
            pipe.close()
            raise
        pipe.close()
    except (OSError, EOFError, ValueError, TypeError, AuthenticationError):
        pass
    return None


def _remove_stale_socket(slot):
    """Called under the startup gate. Leave live, unknown and non-socket paths alone."""
    if os.name == "nt":
        return
    import socket
    import stat
    try:
        if is_link(slot):
            return
        entry = slot.read_bytes()
        name, _, pid = json.loads(entry)
        if type(pid) is not int or pid <= 0:
            return
        address = _address(slot.parent, name)
        endpoint = Path(address)
        info = endpoint.lstat()
        if info.st_uid != os.geteuid() or not stat.S_ISSOCK(info.st_mode):
            return
        try:
            os.kill(pid, 0)
            return
        except ProcessLookupError:
            pass
        with socket.socket(socket.AF_UNIX) as probe:
            probe.settimeout(.1)
            try:
                probe.connect(address)
                return
            except ConnectionRefusedError:
                pass
        if slot.read_bytes() == entry and os.path.samestat(info, endpoint.lstat()):
            endpoint.unlink()
    except (OSError, TypeError, ValueError, OverflowError):
        pass


def connect(config):
    """Fall back only during establishment, before handing over any requests."""
    try:
        slot = _directory() / _scope(config["project"])
        channel = _join(slot, config)
        if channel:
            return channel
        from .runner_lock import _exclusive_runner_lock
        until = monotonic() + 6
        # A bounded set of startup locks. Never hold one during user work.
        gate = slot.parent / (slot.name[0] + ".lock")
        while monotonic() < until:
            try:
                with _exclusive_runner_lock(gate):
                    channel = _join(slot, config)
                    if channel:
                        return channel
                    _remove_stale_socket(slot)
                    child = _spawn(slot)
                    while child.poll() is None and monotonic() < until:
                        sleep(.008)
                        if not slot.exists():
                            continue
                        channel = _join(slot, config)
                        if channel:
                            return channel
                    break
            except ValueError:
                sleep(.05)
    except (ImportError, OSError, ValueError, RuntimeError):
        pass
    return None


class _TrackedRequests:
    """Retain the SDK transport context and report silent settlement to this link only."""

    def __init__(self, stream, send):
        self.stream = stream
        self.send = send

    def __getattr__(self, key):
        return getattr(self.stream, key)

    async def __aenter__(self):
        await self.stream.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self.stream.__aexit__(*args)

    async def __aiter__(self):
        from mcp.shared.message import ServerMessageMetadata, SessionMessage
        from mcp_types import JSONRPCRequest

        async for item in self.stream:
            if (isinstance(item, SessionMessage) and item.metadata is None
                    and isinstance(item.message, JSONRPCRequest)):
                async def settled(key=item.message.id):
                    await self.send(_SETTLED + _encode(key))
                item.metadata = ServerMessageMetadata(on_request_unanswered=settled)
            yield item


class _Streams:
    """The SDK consumes explicit UTF-8 streams, never process-wide fd 0/1."""
    def __init__(self, pipe):
        self.pipe = pipe

    def track_requests(self, stream):
        from mcp.shared.message import ServerMessageMetadata
        # 1.x uses an older message representation and has no settlement hook.
        if not hasattr(ServerMessageMetadata, "on_request_unanswered"):
            return stream
        return _TrackedRequests(stream, self._send)

    def __aiter__(self):
        return self

    async def __anext__(self):
        import anyio
        try:
            line = await anyio.to_thread.run_sync(self.pipe.recv_bytes)
        except (EOFError, OSError):
            line = b""
        if not line:
            raise StopAsyncIteration
        return line.decode("utf-8", errors="replace")

    async def _send(self, frame):
        import anyio
        if not hasattr(self, "_write_lock"):
            self._write_lock = anyio.Lock()
        async with self._write_lock:
            await anyio.to_thread.run_sync(self.pipe.send_bytes, frame)

    async def write(self, text):
        await self._send(text.encode("utf-8"))

    async def flush(self):
        pass


_import_lock = Lock()
_worker_api = None


def _warm_transport():
    # The Windows SDK imports this stack after building the protocol models.
    # Overlap its file reads with model construction. Do not touch a project,
    # open a socket or create an SDK session on the helper thread.
    try:
        import sse_starlette  # noqa: F401
    except Exception:
        # Speculative only. The SDK owns dependency selection and errors.
        pass


def _start_transport_import():
    if os.name != "nt" or "sse_starlette" in sys.modules:
        return None
    thread = Thread(target=_warm_transport, name="ledger-transport-import")
    try:
        thread.start()
    except RuntimeError:
        # Thread quota or interpreter shutdown. Use normal serial imports.
        return None
    return thread


def _load_worker():
    # Only inside a fresh worker. Building the SDK schemas allocates many
    # long-lived objects. Avoid repeatedly scanning them during import.
    global _worker_api
    import gc
    with _import_lock:
        if _worker_api is not None:
            return _worker_api
        enabled = gc.isenabled()
        try:
            if enabled:
                gc.disable()
            preload = _start_transport_import()
            try:
                from .exchange import Exchange
                from .server import serve
            finally:
                if preload is not None:
                    preload.join()
            _worker_api = (Exchange, serve)
            return _worker_api
        finally:
            if enabled:
                gc.enable()


def _session(pipe):
    pipe.send_bytes(b"open")
    if not pipe.poll(5):
        return
    Exchange, serve = _load_worker()
    config = json.loads(pipe.recv_bytes())
    exchange = Exchange(**config["project"])
    state = {}
    pipe.send_bytes(_READY)
    serve(exchange, **config["options"], _resume=config["resume"], _save=state,
          _streams=_Streams(pipe))
    pipe.send_bytes(_STATE + _encode(state))


def _run(listener):
    guard = Condition()
    count = 0
    deadline = monotonic() + 10
    stopping = False

    def handle(pipe):
        nonlocal count, deadline
        try:
            with pipe:
                _session(pipe)
        finally:
            with guard:
                count -= 1
                if not count:
                    deadline = monotonic() + .25
                    guard.notify_all()

    def accept():
        nonlocal count
        from multiprocessing import AuthenticationError
        while True:
            try:
                pipe = listener.accept()
            except (AuthenticationError, EOFError, OSError):
                if stopping:
                    return
                continue
            with guard:
                if stopping:
                    pipe.close()
                    return
                count += 1
                Thread(target=handle, args=(pipe,), daemon=True).start()

    Thread(target=accept, daemon=True).start()
    with guard:
        while count or monotonic() < deadline:
            guard.wait(None if count else max(.01, deadline - monotonic()))
        stopping = True


def _host(scope):
    from multiprocessing.connection import Listener
    folder = _directory()
    slot = folder / scope
    name = os.urandom(16).hex()
    # A fresh, local-only multiprocessing bootstrap cookie. It is never a
    # client credential. Publish atomically under the owner's private directory.
    cookie = os.urandom(32) if os.name == 'nt' else None
    sealed = _protect(cookie, scope, name, seal=True)
    address = _address(folder, name)
    with Listener(address, backlog=16, authkey=cookie) as listener:
        if os.name != "nt":
            # Do not publish the slot if the socket cannot be restricted.
            os.chmod(address, 0o600)
        tmp = folder / (name + ".tmp")
        entry = _encode([name, sealed, os.getpid()])
        try:
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(entry)
            tmp.replace(slot)
            _run(listener)
        finally:
            tmp.unlink(missing_ok=True)
            if slot.exists() and slot.read_bytes() == entry:
                slot.unlink(missing_ok=True)
