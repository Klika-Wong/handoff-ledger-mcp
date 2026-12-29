"""Opt-in, per-task background recovery. Only the operator can arm a job."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

from . import automatic, balance, code_route, hosts, instant, service
from .exchange import Exchange
from .memory_flow import _unlinked
from .paths import resolve_home, resolve_project_root

_TOPIC = re.compile(r"code-[0-9a-f]{16}")
_FIRST = 60
_UNKNOWN = 900
_MAX_ROUNDS = 6
_MAX_WAIT = 24 * 3600


def _folder(topic):
    if not _TOPIC.fullmatch(topic):
        raise ValueError("expected a code topic")
    folder = resolve_home() / "code-recovery" / topic
    _unlinked(folder)
    return folder


def _load(folder):
    job = service._read_json(folder / "state.json")
    if job["topic"] != folder.name:
        raise ValueError("recovery topic mismatch")
    return job


def _store(folder, job, state):
    job.update(state=state, updated=int(time.time()))
    service._atomic_write_json(folder / "state.json", job)


def _cancelled(folder, job):
    return (folder / (job["id"] + ".cancel")).exists()


def _seal(note):
    # The project database cannot change the authorized request or file set.
    payload = [note[k] for k in ("revision", "fingerprint", "progress", "checks", "summary", "author")]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _spawn(folder):
    args = [sys.executable, "-I", "-B", "-m", "handoff_ledger_mcp.recovery", folder.name]
    options = {"start_new_session": True}
    if os.name == "nt":
        options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
    env = hosts._env()
    env["HANDOFF_LEDGER_HOME"] = str(folder.parent.parent)
    proc = subprocess.Popen(args, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=env, **options)
    service._reap_detached()
    service._DETACHED_PROCS.append(proc)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if service._is_locked(folder / "runner.lock"):
            return
        if proc.poll() is not None:
            break
        time.sleep(.1)
    raise ValueError("worker did not start, check hl recovery status " + folder.name)


def enqueue(ex, topic, args, note, specs):
    folder = _folder(topic)
    if folder.resolve().is_relative_to(ex.project):
        raise ValueError("keep HANDOFF_LEDGER_HOME outside the project")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = int(time.time())
    job = dict(id=uuid4().hex, reconnect=True, project=str(ex.project), topic=topic, revision=note["revision"],
               seal=_seal(note), goal=args.goal, exchange=ex.exchange_dir_name, memory=ex.memory_dir_name,
               no_memory=args.no_memory, window_kib=args.window_kib, relay=args.relay,
               pinned=bool(args.file), candidates=list(dict.fromkeys(specs)), polls=0, runs=0,
               next_check=now + _FIRST, next_unknown=now + _UNKNOWN, deadline=now + _MAX_WAIT)
    with service._exclusive_runner_lock(folder / "runner.lock"):
        if (folder / "state.json").exists() and _load(folder)["state"] in ("waiting", "running"):
            raise ValueError("recovery already registered for " + topic)
        _store(folder, job, "waiting")
    _spawn(folder)
    print(f"WAITING  {topic}  |  hl recovery status {topic}  |  hl recovery cancel {topic}", flush=True)
    # Distinct from a completed, passing run.
    return 2


def _snapshot(job):
    project = Path(job["project"])
    if not project.is_absolute() or project.resolve(strict=True) != project:
        raise ValueError("project moved")
    ex = Exchange(project, exchange_dir=job["exchange"], memory_dir=job["memory"])
    topic = job["topic"]
    note = ex.task_handoff(topic)
    if note["revision"] != job["revision"] or _seal(note) != job["seal"]:
        raise ValueError("checkpoint changed")
    args = argparse.Namespace(goal=job["goal"], take_over=topic, suite=None, file=[], test=[],
                              no_memory=job["no_memory"], window_kib=job["window_kib"], relay=job["relay"],
                              yes=True, auto_resume=False)
    args.resume_pinned = job["pinned"]
    sources, tests, state, policy = automatic._inputs(project, args, args.goal, ex, topic)
    scope = automatic._scope(sources, tests, policy)
    automatic._guard(ex, topic, scope, state, note["revision"])
    return ex, args, note, scope, sources, tests, state, policy


def _tick(folder, job):
    def check():
        if _cancelled(folder, job):
            raise ValueError("recovery cancelled")

    check()
    # Bound retries across restarts, including repeated positive quota indications.
    job.setdefault("deadline", job["updated"] + _MAX_WAIT)
    if job["runs"] >= _MAX_ROUNDS or time.time() >= job["deadline"]:
        job["reason"] = "round_limit" if job["runs"] >= _MAX_ROUNDS else "wait_expired"
        _store(folder, job, "needs-review")
        return
    job["polls"] += 1
    unknown_due = time.time() >= job["next_unknown"]
    ready = list(balance.ready(Path(job["project"]), job["candidates"], unknown_due))
    check()
    if unknown_due:
        job["next_unknown"] = int(time.time()) + min(3600, _UNKNOWN * 2 ** min(2, job["runs"]))
    if time.time() >= job["deadline"]:
        job["reason"] = "wait_expired"
        _store(folder, job, "needs-review")
        return
    if ready:
        if len(ready) != len(set(ready)) or not set(ready) <= set(job["candidates"]):
            raise ValueError("unexpected candidate")
        ex, args, note, scope, sources, tests, state, policy = _snapshot(job)
        route = code_route.Plan(ex.project, args, retry=ready)
        job.update(runs=job["runs"] + 1, selected=ready)
        _store(folder, job, "running")
        check()
        result = automatic._work(ex, job["topic"], args.goal, scope, sources, tests, state, note,
                                 route, args, policy, check=check)
        note = ex.task_handoff(job["topic"])
        automatic._guard(ex, job["topic"], note["progress"]["decisions"], state, route.final_revision)
        job.update(revision=note["revision"], seal=_seal(note))
        if result == 0:
            if not note["checks"] or any(c["exit_code"] != 0 for c in note["checks"]):
                raise ValueError("missing passing checks")
            job.update(passed_by=route.last, results=[c["result"] for c in note["checks"]])
            _store(folder, job, "passed")
            return
        check()
        job["candidates"] = [s for s in job["candidates"] if s not in ready or s in route.depleted]
        if not job["candidates"]:
            _store(folder, job, "needs-review")
            return
    # Bound both usage queries and unsupported-client retries, even on stale positive readings.
    delay = min(900, _FIRST * 2 ** min(job["polls"], 4))
    if all(instant._choice(s)[0] not in ("antigravity", "codex") for s in job["candidates"]):
        job["next_check"] = job["next_unknown"]
    else:
        job["next_check"] = int(time.time()) + delay
    if job["runs"] >= _MAX_ROUNDS:
        job["reason"] = "round_limit"
        _store(folder, job, "needs-review")
        return
    job["next_check"] = min(job["deadline"], job["next_check"])
    _store(folder, job, "waiting")


def worker(topic):
    folder = _folder(topic)
    with service._exclusive_runner_lock(folder / "runner.lock"):
        job = _load(folder)
        if job["state"] != "waiting":
            return
        try:
            while job["state"] == "waiting":
                if _cancelled(folder, job):
                    _store(folder, job, "cancelled")
                    return
                remaining = job["next_check"] - time.time()
                if remaining > 0:
                    time.sleep(min(5, remaining))
                    continue
                _tick(folder, job)
        except Exception as exc:
            # Never persist prompts, fragments, tracebacks or provider errors in the status.
            job["reason"] = type(exc).__name__
            _store(folder, job, "cancelled" if _cancelled(folder, job) else "needs-review")


def reconnect(exchange):
    """Revive only previously armed jobs, never retry an uncertain model request."""
    parent = resolve_home() / "code-recovery"
    if not parent.is_dir() or parent.resolve().is_relative_to(exchange.project):
        return
    _unlinked(parent)
    for path in parent.glob("code-*"):
        if not _TOPIC.fullmatch(path.name):
            continue
        try:
            folder = _folder(path.name)
            job = _load(folder)
            if (job.get("reconnect") is not True or job["project"] != str(exchange.project)
                    or job["exchange"] != exchange.exchange_dir_name or job["memory"] != exchange.memory_dir_name
                    or job["state"] not in ("waiting", "running") or service._is_locked(folder / "runner.lock")):
                continue
            with service._exclusive_runner_lock(folder / "launch.lock"):
                with service._exclusive_runner_lock(folder / "runner.lock"):
                    current = _load(folder)
                    if current != job or _cancelled(folder, job):
                        continue
                    if job["state"] == "running" or time.time() >= job["deadline"]:
                        job["reason"] = "interrupted_in_flight" if job["state"] == "running" else "wait_expired"
                        _store(folder, job, "needs-review")
                        continue
                    note = exchange.task_handoff(job["topic"])
                    if note["revision"] != job["revision"] or _seal(note) != job["seal"]:
                        job["reason"] = "checkpoint_changed"
                        _store(folder, job, "needs-review")
                        continue
                _spawn(folder)
        except (OSError, ValueError, KeyError, TypeError):
            continue  # Races or malformed jobs must not disable the MCP connection.


def control(project, action, topic=None):
    root = resolve_project_root(project).resolve(strict=True)
    if action in ("list", "revive"):
        if topic:
            raise ValueError("list and revive apply to this project")
        parent = resolve_home() / "code-recovery"
        _unlinked(parent)
        folders = [_folder(p.name) for p in parent.glob("code-*") if _TOPIC.fullmatch(p.name)]
    else:
        folders = [_folder(topic or "")]
    for folder in folders:
        job = _load(folder)
        if Path(job["project"]) != root:
            if topic:
                raise ValueError("wrong project")
            continue
        locked = service._is_locked(folder / "runner.lock")
        if action == "cancel" and job["state"] in ("waiting", "running"):
            marker = folder / (job["id"] + ".cancel")
            _unlinked(marker)
            marker.touch()
            if not locked:
                with service._exclusive_runner_lock(folder / "runner.lock"):
                    current = _load(folder)
                    if current["id"] == job["id"] and current["state"] in ("waiting", "running"):
                        _store(folder, current, "cancelled")
        if action in ("restart", "revive") and not locked and job["state"] == "running":
            # A dead worker may have already submitted. Never replay an uncertain call.
            with service._exclusive_runner_lock(folder / "runner.lock"):
                current = _load(folder)
                if current["id"] == job["id"] and current["state"] == "running":
                    current["reason"] = "interrupted_in_flight"
                    _store(folder, current, "cancelled" if _cancelled(folder, current) else "needs-review")
        if action in ("restart", "revive") and not locked and job["state"] == "waiting":
            if not _cancelled(folder, job):
                _spawn(folder)
        job = _load(folder)
        print(json.dumps({k: job.get(k) for k in ("topic", "state", "revision", "candidates",
                        "polls", "runs", "deadline", "selected", "passed_by", "results", "reason")} |
                         {"active": service._is_locked(folder / "runner.lock"),
                          "cancel_requested": _cancelled(folder, job),
                          "next_check": job["next_check"] if job["state"] == "waiting" else None}))
    return 0


if __name__ == "__main__":
    worker(sys.argv[1])

