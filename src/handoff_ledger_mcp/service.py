"""Opt-in, operator-managed background lifecycle for approved local peer schedules.

Installation and autostart are strictly opt-in: package installation, MCP
initialization, and ordinary CLI commands never register services or modify
startup entries. Launch parameters live in operator-owned files outside SQLite;
database contents never supply executables or commands.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from xml.sax.saxutils import escape as xml_escape

from . import schedules
from .exchange import Exchange
from .memory_flow import _unlinked
from .paths import is_link, normalize_system_prefix, resolve_home

_SERVICE_NAME = re.compile(r"[a-z][a-z0-9_-]{0,47}")
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)
_PLATFORMS = ("linux", "macos", "windows")
_MAX_PLAN_BYTES = 256000
_DETACHED_PROCS: list[subprocess.Popen] = []


def _reap_detached() -> None:
    _DETACHED_PROCS[:] = [proc for proc in _DETACHED_PROCS if proc.poll() is None]


def detect_platform(override: str | None = None) -> str:
    if override is not None:
        if override not in _PLATFORMS:
            raise ValueError(f"unsupported platform: {override}")
        return override
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    raise ValueError(f"unsupported platform: {sys.platform}")


def validate_service_name(name: str) -> str:
    if not isinstance(name, str) or not _SERVICE_NAME.fullmatch(name) or name in _WINDOWS_RESERVED:
        raise ValueError(
            "service name must start with a lowercase letter, use [a-z0-9_-] (1-48 chars), "
            "and avoid reserved device names"
        )
    return name


def services_root(home: str | Path | None = None) -> Path:
    root = resolve_home(home) / "services"
    _unlinked(root)
    return root


def _service_dir(name: str, home: str | Path | None = None) -> Path:
    validate_service_name(name)
    directory = services_root(home) / name
    _unlinked(directory)
    return directory


def _read_plan_file(plan_path: str | Path) -> tuple[Path, dict, str]:
    path = normalize_system_prefix(Path(plan_path).expanduser().absolute())
    _unlinked(path)
    if not path.is_file():
        raise ValueError(f"plan file not found: {path}")
    with path.open("r", encoding="utf-8-sig") as stream:
        raw = stream.read(_MAX_PLAN_BYTES + 1)
    if len(raw) > _MAX_PLAN_BYTES:
        raise ValueError("plan too large")
    plan = json.loads(raw)
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return path, plan, digest


def _atomic_write_json(path: Path, payload: dict) -> None:
    _unlinked(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    _unlinked(path)
    if not path.is_file():
        raise ValueError(f"missing service file: {path.name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"invalid JSON object in {path.name}")
    return data


def _try_lock_handle(handle) -> bool:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_handle(handle) -> None:
    if sys.platform == "win32":
        import msvcrt

        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


@contextmanager
def _exclusive_runner_lock(lock_path: Path):
    """Kernel-backed single-worker lock. Released automatically on crash or host reboot."""
    _unlinked(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if not lock_path.exists():
        lock_path.write_bytes(b"0")
    handle = lock_path.open("r+b")
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"0")
            handle.flush()
        if not _try_lock_handle(handle):
            raise ValueError("service worker is already running")
        yield handle
    finally:
        _unlock_handle(handle)
        handle.close()


def _is_locked(lock_path: Path) -> bool:
    if not lock_path.exists() or is_link(lock_path):
        return False
    try:
        handle = lock_path.open("r+b")
    except OSError:
        return True
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"0")
            handle.flush()
        acquired = _try_lock_handle(handle)
        if acquired:
            _unlock_handle(handle)
            return False
        return True
    finally:
        handle.close()


def _terminate_pid(pid: int) -> None:
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
        except OSError:
            pass
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


def _runner_argv(manifest: dict, home: str | Path | None = None) -> list[str]:
    argv = [
        manifest["python"],
        "-m",
        "handoff_ledger_mcp",
        "--project",
        manifest["project"],
        "--exchange-dir",
        manifest["exchange_dir"],
        "--memory-dir",
        manifest["memory_dir"],
    ]
    resolved_home = str(resolve_home(home or manifest.get("home")))
    argv += ["--home", resolved_home, "service", "run", "--name", manifest["name"]]
    return argv


def _default_unit_dir(platform: str, home: str | Path | None = None) -> Path:
    if platform == "linux":
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
        return normalize_system_prefix((base / "systemd" / "user").absolute())
    if platform == "macos":
        return normalize_system_prefix((Path.home() / "Library" / "LaunchAgents").absolute())
    return services_root(home) / "autostart"


def _unit_filename(name: str, platform: str) -> str:
    if platform == "linux":
        return f"handoff-ledger-{name}.service"
    if platform == "macos":
        return f"io.github.klika-wong.handoff-ledger.{name}.plist"
    return f"handoff-ledger-{name}.xml"


def render_unit(manifest: dict, *, log_path: Path, platform: str) -> tuple[str, dict[str, str]]:
    """Render an operator-inspectable service unit and explicit enable/disable/remove commands."""
    name = manifest["name"]
    argv = _runner_argv(manifest)
    project = manifest["project"]
    if platform == "linux":
        exec_start = " ".join(shlex.quote(part) for part in argv)
        unit_name = _unit_filename(name, "linux")
        content = (
            "[Unit]\n"
            f"Description=Handoff Ledger background schedule ({name})\n"
            "After=network.target\n\n"
            "[Service]\n"
            "Type=simple\n"
            f"WorkingDirectory={project}\n"
            f"ExecStart={exec_start}\n"
            "Restart=on-failure\n"
            "RestartSec=5\n\n"
            "[Install]\n"
            "WantedBy=default.target\n"
        )
        commands = {
            "enable": f"systemctl --user daemon-reload && systemctl --user enable --now {unit_name}",
            "disable": f"systemctl --user disable --now {unit_name}",
            "remove": f"systemctl --user disable --now {unit_name} && hl service remove --name {name}",
        }
        return content, commands

    if platform == "macos":
        label = f"io.github.klika-wong.handoff-ledger.{name}"
        plist_obj = {
            "Label": label,
            "ProgramArguments": argv,
            "WorkingDirectory": project,
            "RunAtLoad": bool(manifest.get("autostart")),
            "KeepAlive": {"SuccessfulExit": False},
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        }
        content = plistlib.dumps(plist_obj, fmt=plistlib.FMT_XML, sort_keys=True).decode("utf-8")
        unit_target = str(Path(manifest["unit_path"])) if manifest.get("unit_path") else _unit_filename(name, "macos")
        commands = {
            "enable": f"launchctl bootstrap gui/$(id -u) {shlex.quote(unit_target)}",
            "disable": f"launchctl bootout gui/$(id -u)/{label}",
            "remove": f"launchctl bootout gui/$(id -u)/{label} && hl service remove --name {name}",
        }
        return content, commands

    # Windows Task Scheduler XML (importable with schtasks /Create /XML).
    task_name = f"HandoffLedger\\{name}"
    args_str = subprocess.list2cmdline(argv[1:])
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        "  <RegistrationInfo>\n"
        f"    <Description>{xml_escape(f'Handoff Ledger background schedule ({name})')}</Description>\n"
        "  </RegistrationInfo>\n"
        "  <Triggers>\n"
        "    <LogonTrigger>\n"
        f"      <Enabled>{'true' if manifest.get('autostart') else 'false'}</Enabled>\n"
        "    </LogonTrigger>\n"
        "  </Triggers>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <RestartOnFailure>\n"
        "      <Interval>PT1M</Interval>\n"
        f"      <Count>{int(manifest.get('restarts', 3))}</Count>\n"
        "    </RestartOnFailure>\n"
        "    <Enabled>true</Enabled>\n"
        "  </Settings>\n"
        "  <Actions Context=\"Author\">\n"
        "    <Exec>\n"
        f"      <Command>{xml_escape(argv[0])}</Command>\n"
        f"      <Arguments>{xml_escape(args_str)}</Arguments>\n"
        f"      <WorkingDirectory>{xml_escape(project)}</WorkingDirectory>\n"
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )
    unit_target = str(Path(manifest["unit_path"])) if manifest.get("unit_path") else _unit_filename(name, "windows")
    commands = {
        "enable": f'schtasks /Create /TN "{task_name}" /XML "{unit_target}" /F',
        "disable": f'schtasks /Change /TN "{task_name}" /DISABLE',
        "remove": f'schtasks /Delete /TN "{task_name}" /F && hl service remove --name {name}',
    }
    return content, commands


def _exchange_from_manifest(manifest: dict) -> Exchange:
    return Exchange(
        manifest["project"],
        exchange_dir=manifest["exchange_dir"],
        memory_dir=manifest["memory_dir"],
    )


def _validate_ready(manifest: dict) -> tuple[Exchange, dict, dict]:
    """Re-verify project binding, plan hash, schedule state, budget, expiry, and uncertain fence."""
    ex = _exchange_from_manifest(manifest)
    plan_path, plan, digest = _read_plan_file(manifest["plan_path"])
    if digest != manifest["plan_sha256"]:
        raise ValueError("plan file changed since service installation; reinstall to approve changes")
    actual_fp = schedules.fingerprint(ex, plan)
    if actual_fp != manifest["fingerprint"]:
        raise ValueError("project binding or plan fingerprint mismatch")
    with ex.connect() as db:
        row = schedules.details(db, manifest["approval"])
        if row["fingerprint"] != actual_fp:
            raise ValueError("approval does not match installed plan")
        if row.get("transient"):
            raise ValueError("transient listen approvals cannot run as a background service")
    info = schedules.control(ex, manifest["approval"])
    state = info["state"]
    if state == "revoked":
        raise ValueError("approval is revoked; refusing to start background worker")
    if state == "expired":
        raise ValueError("approval has expired; refusing to start background worker")
    if state == "finished":
        raise ValueError("approval budget is finished; refusing to start background worker")
    if state not in ("active", "paused"):
        raise ValueError(f"approval is {state}; refusing to start background worker")
    if info["jobs"].get("uncertain"):
        raise ValueError("uncertain delivery exists; inspect host receipts before restarting")
    return ex, plan, info


def install(
    exchange: Exchange,
    *,
    name: str,
    plan_path: str | Path,
    approval: str,
    home: str | Path | None = None,
    idle: int | None = None,
    lease: int = 15,
    restarts: int = 3,
    autostart: bool = False,
    platform: str | None = None,
    unit_dir: str | Path | None = None,
    python_executable: str | None = None,
) -> dict:
    """Opt-in installation of an operator-managed background service record and OS unit file."""
    validate_service_name(name)
    plat = detect_platform(platform)
    if idle is not None and (type(idle) is not int or not 1 <= idle <= 86400):
        raise ValueError("idle must be 1..86400")
    if type(lease) is not int or not 5 <= lease <= 3600:
        raise ValueError("lease must be 5..3600")
    if type(restarts) is not int or not 0 <= restarts <= 10:
        raise ValueError("restarts must be 0..10")

    resolved_plan, plan, plan_sha256 = _read_plan_file(plan_path)
    fp = schedules.fingerprint(exchange, plan)
    with exchange.connect() as db:
        row = schedules.details(db, approval)
        if row["fingerprint"] != fp:
            raise ValueError("approval does not match plan or project")
        if row.get("transient"):
            raise ValueError("transient listen approvals cannot be installed as a service")
        if row["state"] not in ("active", "paused"):
            raise ValueError(f"cannot install service for {row['state']} approval")

    root = services_root(home)
    directory = root / name
    _unlinked(directory)
    if directory.exists():
        raise ValueError(f"service '{name}' is already installed")
    # Refuse two installed services targeting the same approval under this home.
    if root.exists():
        for existing in sorted(root.iterdir()):
            manifest_file = existing / "manifest.json"
            if existing.is_dir() and not is_link(existing) and manifest_file.is_file():
                try:
                    other = _read_json(manifest_file)
                except (ValueError, OSError):
                    continue
                if other.get("approval") == approval and other.get("project") == str(exchange.project):
                    raise ValueError(
                        f"approval {approval[:8]} is already bound to service '{other.get('name')}'"
                    )

    resolved_home = resolve_home(home)
    log_path = directory / "service.log"
    staged_unit_dir = directory / "units"
    unit_name = _unit_filename(name, plat)
    autostart_path: Path | None = None
    if autostart:
        target_dir = (
            normalize_system_prefix(Path(unit_dir).expanduser().absolute())
            if unit_dir is not None
            else _default_unit_dir(plat, resolved_home)
        )
        _unlinked(target_dir)
        autostart_path = target_dir / unit_name
        _unlinked(autostart_path)

    manifest = {
        "schema_version": 1,
        "name": name,
        "home": str(resolved_home),
        "project": str(exchange.project),
        "exchange_dir": exchange.directory.relative_to(exchange.project).as_posix(),
        "memory_dir": exchange.memory_dir_name,
        "approval": approval,
        "plan_path": str(resolved_plan),
        "plan_sha256": plan_sha256,
        "fingerprint": fp,
        "python": str(Path(python_executable or sys.executable).absolute()),
        "idle": idle,
        "lease": lease,
        "restarts": restarts,
        "platform": plat,
        "autostart": bool(autostart),
        "staged_unit_path": str(staged_unit_dir / unit_name),
        "unit_path": str(autostart_path) if autostart_path else None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    unit_content, commands = render_unit(manifest, log_path=log_path, platform=plat)
    directory.mkdir(parents=True, exist_ok=False)
    staged_unit_dir.mkdir(parents=True, exist_ok=True)
    staged_file = staged_unit_dir / unit_name
    _unlinked(staged_file)
    staged_file.write_text(unit_content, encoding="utf-8", newline="\n")
    if autostart_path is not None:
        autostart_path.parent.mkdir(parents=True, exist_ok=True)
        autostart_path.write_text(unit_content, encoding="utf-8", newline="\n")
    _atomic_write_json(directory / "manifest.json", manifest)

    return dict(
        status(name, home=resolved_home),
        unit_commands=commands,
    )


def _load_manifest(name: str, home: str | Path | None = None) -> tuple[Path, dict]:
    directory = _service_dir(name, home)
    if not directory.is_dir():
        raise ValueError(f"unknown service: {name}")
    return directory, _read_json(directory / "manifest.json")


def status(name: str, *, home: str | Path | None = None) -> dict:
    """Return non-sensitive service status, liveness, project binding, and live schedule budget."""
    directory, manifest = _load_manifest(name, home)
    lock_path = directory / "runner.lock"
    state_path = directory / "state.json"
    running = _is_locked(lock_path)
    runtime = _read_json(state_path) if state_path.is_file() and not is_link(state_path) else {}
    recorded_pid = runtime.get("pid")
    stale_pid = bool(recorded_pid and not running)

    plan_matches = False
    try:
        _, _, digest = _read_plan_file(manifest["plan_path"])
        plan_matches = digest == manifest["plan_sha256"]
    except (ValueError, OSError):
        plan_matches = False

    schedule_info: dict | None = None
    schedule_error: str | None = None
    try:
        ex = _exchange_from_manifest(manifest)
        raw = schedules.control(ex, manifest["approval"])
        schedule_info = {
            "state": raw["state"],
            "expires": raw["expires"],
            "calls": raw["calls"],
            "used": raw["used"],
            "remaining_calls": max(0, raw["calls"] - raw["used"]),
            "chars": raw["chars"],
            "spent": raw["spent"],
            "remaining_chars": max(0, raw["chars"] - raw["spent"]),
            "routes": raw["routes"],
            "jobs": raw["jobs"],
        }
    except (ValueError, OSError) as exc:
        schedule_error = str(exc)

    unit_path = manifest.get("unit_path")
    return {
        "name": manifest["name"],
        "installed": True,
        "running": running,
        "pid": recorded_pid if running else None,
        "stale_pid": stale_pid,
        "project": manifest["project"],
        "approval": manifest["approval"],
        "platform": manifest["platform"],
        "autostart": bool(manifest.get("autostart")),
        "staged_unit_path": manifest.get("staged_unit_path"),
        "unit_path": unit_path,
        "unit_exists": bool(unit_path and Path(unit_path).is_file()),
        "plan_matches": plan_matches,
        "lease": manifest["lease"],
        "restarts": manifest["restarts"],
        "idle": manifest.get("idle"),
        "schedule": schedule_info,
        **({"schedule_error": schedule_error} if schedule_error else {}),
    }


def list_services(*, home: str | Path | None = None) -> list[dict]:
    root = services_root(home)
    if not root.is_dir():
        return []
    items = []
    for entry in sorted(root.iterdir()):
        if entry.is_dir() and not is_link(entry) and (entry / "manifest.json").is_file():
            items.append(status(entry.name, home=home))
    return items


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _wait_for_lease_fence(ex: Exchange, ident: str, lease: int, stop) -> bool:
    """Wait for an abandoned lease to expire without stealing a live worker's lease."""
    deadline = time.monotonic() + lease + 2
    while True:
        if stop():
            return False
        with ex.connect() as db:
            until = db.execute(
                "SELECT max(expires) FROM peer_listeners WHERE plan=?", (ident,)
            ).fetchone()[0]
        if not until or until <= time.time():
            return True
        if schedules.control(ex, ident)["state"] not in ("active", "paused"):
            return False
        if time.monotonic() > deadline:
            raise ValueError("listener already active for this approval")
        time.sleep(0.25)


def run_service(
    name: str,
    *,
    home: str | Path | None = None,
    factory=None,
    use_guard: bool = True,
    emit=None,
) -> dict:
    """Foreground service entrypoint executed by `start` and external OS service managers."""
    directory, manifest = _load_manifest(name, home)
    lock_path = directory / "runner.lock"
    state_path = directory / "state.json"
    stop_path = directory / "stop.flag"
    _unlinked(stop_path)

    with _exclusive_runner_lock(lock_path):
        ex, plan, _ = _validate_ready(manifest)
        run_id = uuid.uuid4().hex
        if stop_path.exists():
            stop_path.unlink(missing_ok=True)
        _atomic_write_json(
            state_path,
            {
                "pid": os.getpid(),
                "run_id": run_id,
                "started_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        signalled = {"stop": False}
        previous_handlers: dict[int, object] = {}

        def _handle_stop(*_):
            signalled["stop"] = True
            try:
                stop_path.write_text(run_id, encoding="utf-8")
            except OSError:
                pass

        for sig_name in ("SIGTERM", "SIGINT"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    previous_handlers[sig] = signal.getsignal(sig)
                    signal.signal(sig, _handle_stop)
                except ValueError:
                    pass  # Non-main thread in embedded test callers.

        try:
            if use_guard and factory is None:
                result = schedules.guard(
                    ex,
                    plan,
                    manifest["approval"],
                    idle=manifest.get("idle"),
                    restarts=manifest["restarts"],
                    lease=manifest["lease"],
                    wait_lease=True,
                    stop_file=stop_path,
                )
            else:
                stop_fn = lambda: signalled["stop"] or stop_path.exists()
                if not _wait_for_lease_fence(ex, manifest["approval"], manifest["lease"], stop_fn):
                    return dict(schedules.control(ex, manifest["approval"]), errors=[])
                kwargs = dict(
                    idle=manifest.get("idle"),
                    lease=manifest["lease"],
                    emit=emit,
                    stop=stop_fn,
                )
                if factory is not None:
                    kwargs["factory"] = factory
                result = schedules.supervise(ex, plan, manifest["approval"], **kwargs)
            return result
        finally:
            for sig, prev in previous_handlers.items():
                try:
                    signal.signal(sig, prev)
                except ValueError:
                    pass
            _atomic_write_json(
                state_path,
                {
                    "pid": None,
                    "run_id": run_id,
                    "stopped_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            stop_path.unlink(missing_ok=True)


def start(name: str, *, home: str | Path | None = None, wait_seconds: float = 5.0) -> dict:
    """Spawn the installed service in a detached background process after preflight validation."""
    directory, manifest = _load_manifest(name, home)
    lock_path = directory / "runner.lock"
    state_path = directory / "state.json"
    stop_path = directory / "stop.flag"
    if _is_locked(lock_path):
        raise ValueError(f"service '{name}' is already running")
    _validate_ready(manifest)
    _unlinked(stop_path)
    stop_path.unlink(missing_ok=True)

    argv = _runner_argv(manifest, home=home)
    log_path = directory / "service.log"
    _unlinked(log_path)
    kwargs: dict = {
        "cwd": manifest["project"],
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True

    with log_path.open("a", encoding="utf-8") as log_stream:
        kwargs["stdout"] = log_stream
        kwargs["stderr"] = subprocess.STDOUT
        proc = subprocess.Popen(argv, **kwargs)
    _reap_detached()
    _DETACHED_PROCS.append(proc)

    deadline = time.monotonic() + max(0.5, float(wait_seconds))
    while time.monotonic() < deadline:
        if _is_locked(lock_path) and state_path.is_file():
            try:
                if _read_json(state_path).get("pid") == proc.pid:
                    break
            except (ValueError, OSError):
                pass
        code = proc.poll()
        if code is not None:
            _reap_detached()
            if code == 0:
                break  # Completed its remaining work cleanly immediately on start.
            raise ValueError(f"background service exited with code {code}; check {log_path}")
        time.sleep(0.1)
    return status(name, home=home)


def stop(name: str, *, home: str | Path | None = None, timeout: float = 8.0) -> dict:
    """Gracefully stop a running background service without revoking its approval."""
    directory, _ = _load_manifest(name, home)
    lock_path = directory / "runner.lock"
    state_path = directory / "state.json"
    stop_path = directory / "stop.flag"
    _unlinked(stop_path)
    if not _is_locked(lock_path):
        stop_path.unlink(missing_ok=True)
        return dict(status(name, home=home), stopped=False)

    recorded_pid = None
    if state_path.is_file() and not is_link(state_path):
        try:
            recorded_pid = _read_json(state_path).get("pid")
        except (ValueError, OSError):
            recorded_pid = None

    stop_path.write_text("stop", encoding="utf-8")
    deadline = time.monotonic() + max(1.0, float(timeout))
    while time.monotonic() < deadline:
        if not _is_locked(lock_path):
            break
        time.sleep(0.1)

    if _is_locked(lock_path) and isinstance(recorded_pid, int):
        _terminate_pid(recorded_pid)
        term_deadline = time.monotonic() + 3.0
        while time.monotonic() < term_deadline and _is_locked(lock_path):
            time.sleep(0.1)

    if isinstance(recorded_pid, int):
        exit_deadline = time.monotonic() + 2.0
        while time.monotonic() < exit_deadline and _pid_alive(recorded_pid):
            time.sleep(0.05)

    _reap_detached()
    stop_path.unlink(missing_ok=True)
    if _is_locked(lock_path):
        raise ValueError(f"service '{name}' did not stop within {timeout}s")
    return dict(status(name, home=home), stopped=True)


def restart(
    name: str,
    *,
    home: str | Path | None = None,
    timeout: float = 8.0,
    wait_seconds: float = 5.0,
) -> dict:
    """Stop (if running), re-validate approval/plan, and start a fresh background worker."""
    stop(name, home=home, timeout=timeout)
    return start(name, home=home, wait_seconds=wait_seconds)


def disable(name: str, *, home: str | Path | None = None) -> dict:
    """Remove any opt-in autostart unit file while keeping the installed service record."""
    directory, manifest = _load_manifest(name, home)
    unit_path = manifest.get("unit_path")
    removed_unit = False
    if unit_path:
        target = Path(unit_path)
        _unlinked(target)
        if target.is_file():
            target.unlink()
            removed_unit = True
    manifest["autostart"] = False
    manifest["unit_path"] = None
    _atomic_write_json(directory / "manifest.json", manifest)
    return dict(status(name, home=home), disabled=True, unit_removed=removed_unit)


def remove(
    name: str,
    *,
    home: str | Path | None = None,
    revoke: bool = False,
    timeout: float = 8.0,
) -> dict:
    """Stop the service, remove autostart unit and service files; optionally revoke approval."""
    directory, manifest = _load_manifest(name, home)
    stop_result = stop(name, home=home, timeout=timeout)
    unit_removed = False
    unit_path = manifest.get("unit_path")
    if unit_path:
        target = Path(unit_path)
        _unlinked(target)
        if target.is_file():
            target.unlink()
            unit_removed = True
    revoked = False
    if revoke:
        ex = _exchange_from_manifest(manifest)
        info = schedules.control(ex, manifest["approval"])
        if info["state"] in ("active", "paused"):
            schedules.control(ex, manifest["approval"], "revoke")
            revoked = True
    for attempt in range(10):
        try:
            shutil.rmtree(directory)
            break
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)
    return {
        "name": name,
        "removed": True,
        "stopped": bool(stop_result.get("stopped")),
        "unit_removed": unit_removed,
        "revoked": revoked,
        "project": manifest["project"],
        "approval": manifest["approval"],
    }
