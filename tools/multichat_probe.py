"""Measure installed stdio controllers and distinct workers on macOS or Windows.

Install psutil in the driver and both test environments. Supply an absolute path to the
Python in each clean wheel environment. The only test-only operation is an
out-of-band controller frame for idle(0) and PID discovery. Production clients
do not gain a command, flag, or tool.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import platform
from queue import Queue
import statistics
import subprocess
import tempfile
from threading import Thread
from time import monotonic, sleep

import psutil


# Only the separate memory pass includes this sampler. macOS may deny
# task_for_pid for a different process even when it is our own child.
SAMPLER = """
import json, os, threading, time
from pathlib import Path
import psutil
def sample():
    request = Path.home() / (str(os.getpid()) + ".request")
    output = request.with_suffix(".result")
    while True:
        time.sleep(.03)
        if request.exists():
            request.unlink()
            mem = psutil.Process().memory_full_info()
            tmp = request.with_suffix(".part")
            tmp.write_text(json.dumps([mem.uss, mem.rss]))
            tmp.replace(output)
threading.Thread(target=sample, daemon=True).start()
"""
MEMORY_BOOT = r"""
import subprocess
launch = subprocess.Popen
def measured_launch(argv, *args, **kwargs):
    if isinstance(argv, list) and argv[1:4] == ["-I", "-B", "-c"] and "handoff_ledger_mcp" in argv[4]:
        argv = list(argv)
        argv[4] = sampler + "\n" + argv[4]
    return launch(argv, *args, **kwargs)
subprocess.Popen = measured_launch
exec(sampler)
"""


CONTROLLER = """
import json, sys
from handoff_ledger_mcp.idle import Link
try:
    from handoff_ledger_mcp.launcher import mcp_main
except ModuleNotFoundError as exc:
    if exc.name != "handoff_ledger_mcp.launcher":
        raise
    from handoff_ledger_mcp.cli import mcp_main
forward = Link.forward
def probe(self, raw):
    if raw in (b'@suspend\\n', b'@pid\\n'):
        if raw == b'@suspend\\n' and not self.idle(0):
            raise RuntimeError('controller still busy')
        frame = {'id': 'probe', 'result': self.process.pid if self.process else None}
        self.output.write((json.dumps(frame) + '\\n').encode())
        self.output.flush()
        return
    forward(self, raw)
Link.forward = probe
raise SystemExit(mcp_main())
"""


class Client:
    def __init__(self, python, root, number, sampling):
        self.folder = root.parent
        prelude = "sampler = " + repr(SAMPLER) + "\n" + MEMORY_BOOT if sampling else ""
        self.name = f"probe{number}"
        self.seq = 0
        self.frames = Queue()
        env = dict(PATH=os.defpath, HOME=str(root.parent), PYTHONUTF8="1")
        if os.name == "nt":
            env.update(SystemRoot=os.environ["SystemRoot"], USERPROFILE=str(root.parent),
                       PATH=os.environ["PATH"], TEMP=str(root.parent), TMP=str(root.parent))
            (root.parent / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
        started = self.spawn_start = monotonic()
        self.proc = subprocess.Popen(
            [python, "-c", prelude + CONTROLLER, "serve", "--agent", self.name],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=root,
            env=env,
        )
        self.timings = {"spawn_ms": round((monotonic() - started) * 1000, 3)}
        Thread(target=self.pump, daemon=True).start()

    def pump(self):
        for raw in self.proc.stdout:
            self.frames.put(raw)
        self.frames.put(None)

    def send(self, raw, key):
        self.proc.stdin.write(raw + b"\n")
        self.proc.stdin.flush()
        if key is None:
            return
        while True:
            raw = self.frames.get(timeout=30)
            if not raw:
                raise RuntimeError("controller disconnected")
            frame = json.loads(raw)
            if "id" not in frame:
                continue
            if frame["id"] != key or "error" in frame:
                raise RuntimeError("missing or mismatched response")
            return frame["result"]

    def request(self, method, params, notify=False):
        data = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self.seq += 1
            data["id"] = self.seq
        return self.send(json.dumps(data).encode(), data.get("id"))

    def start(self):
        start = monotonic()
        self.request("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                     clientInfo=dict(name="synthetic", version="1")))
        self.timings["initialize_ms"] = round((monotonic() - start) * 1000, 3)
        self.request("notifications/initialized", {}, notify=True)
        catalog_start = monotonic()
        if len(self.request("tools/list", {})["tools"]) != 4:
            raise AssertionError("unexpected initial catalog")
        self.timings["catalog_ms"] = round((monotonic() - catalog_start) * 1000, 3)
        tool_start = monotonic()
        self.business()
        self.timings["first_tool_ms"] = round((monotonic() - tool_start) * 1000, 3)
        self.timings["spawn_to_first_tool_ms"] = round((monotonic() - self.spawn_start) * 1000, 3)
        return dict(self.timings)

    def business(self):
        result = self.request("tools/call", dict(name="handoff_status", arguments={}))
        if result.get("isError") or result["structuredContent"]["identity"] != self.name:
            raise AssertionError("wrong response or identity")

    def worker(self):
        return self.send(b"@pid", "probe")

    def suspend(self):
        if self.send(b"@suspend", "probe") is not None:
            raise AssertionError("not suspended")

    def close(self):
        self.proc.stdin.close()
        try:
            if self.proc.wait(timeout=15):
                raise RuntimeError("unclean controller exit")
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
            raise
        finally:
            self.proc.stdout.close()


def stopped(workers):
    _, live = psutil.wait_procs(workers, timeout=8)
    if live:
        raise RuntimeError("worker still present after last disconnect")


def memory(clients):
    controllers = {c.proc.pid for c in clients}
    workers = {c.worker() for c in clients} - {None}
    samples = []
    pids = controllers | workers
    if os.name == "nt":
        # A Windows venv launcher forwards to another interpreter. Include
        # both, plus any console host, and count shared workers only once.
        for pid in controllers:
            pids.update(child.pid for child in psutil.Process(pid).children(recursive=True))
    for pid in pids:
        if os.name == "nt":
            mem = psutil.Process(pid).memory_full_info()
            samples.append([mem.uss, mem.rss, mem.private])
            continue
        request = clients[0].folder / f"{pid}.request"
        output = request.with_suffix(".result")
        request.touch()
        deadline = monotonic() + 5
        while not output.exists():
            if monotonic() > deadline:
                raise RuntimeError("missing memory sample")
            sleep(.01)
        samples.append(json.loads(output.read_text()))
        output.unlink()
    return dict(controllers=len(controllers), workers=len(workers),
                uss=sum(s[0] for s in samples), rss=sum(s[1] for s in samples),
                **({"private": sum(s[2] for s in samples), "processes": len(pids)} if os.name == "nt" else {}))


def measure(python, count, cycles):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp).resolve() / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q"], check=True, cwd=root)
        clients = []
        for n in range(count):
            client = Client(python, root, n, not cycles and os.name != "nt")
            stack.callback(client.close)
            clients.append(client)
        with ThreadPoolExecutor(max_workers=count) as pool:
            list(pool.map(Client.start, clients))
            for _ in range(3):
                list(pool.map(Client.business, clients))
        first = clients[0]
        result = {"active": memory(clients)} if not cycles else {}
        current = {c.worker() for c in clients}
        same_worker = len(current) == 1
        if not cycles:
            for client in clients:
                client.suspend()
            stopped([psutil.Process(pid) for pid in current if psutil.pid_exists(pid)])
            result["all_idle"] = memory(clients)
            return result
        if count <= 2:
            delays = []
            for _ in range(cycles):
                previous = psutil.Process(first.worker())
                first.suspend()
                if count == 1 or not same_worker:
                    stopped([previous])
                if count == 2:
                    clients[1].business()
                start = monotonic()
                first.business()
                delays.append(round((monotonic() - start) * 1000, 3))
                if count == 2 and same_worker and first.worker() != clients[1].worker():
                    raise AssertionError("warm worker changed")
            result["cold" if count == 1 else "sibling"] = dict(
                cycles=len(delays), median_ms=statistics.median(delays),
                p95_ms=sorted(delays)[math.ceil(.95 * len(delays))-1], samples_ms=delays)
        workers = [psutil.Process(pid) for pid in {c.worker() for c in clients}]
        stack.close()
        stopped(workers)
        return result


def launch_times(python, cycles):
    """New controller and new worker, through the first successful business reply."""
    samples = []
    for _ in range(cycles):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder).resolve() / "repo"
            root.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            start = monotonic()
            client = Client(python, root, 0, False)
            stack.callback(client.close)
            timing = client.start()
            timing["wall_ms"] = round((monotonic() - start) * 1000, 3)
            samples.append(timing)
            worker = psutil.Process(client.worker())
            stack.close()
            stopped([worker])
    def summary(key):
        values = [item[key] for item in samples]
        return {"median_ms": statistics.median(values),
                "p95_ms": sorted(values)[math.ceil(.95 * len(values))-1]}
    return dict(launch=dict(cycles=cycles, phases={key: summary(key) for key in samples[0]},
                            samples=samples))

def warm_times(python, cycles):
    """Measure repeated tool calls without exiting the worker."""
    samples = []
    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        root = Path(folder).resolve() / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        client = Client(python, root, 0, False)
        stack.callback(client.close)
        client.start()
        for _ in range(cycles):
            start = monotonic()
            client.business()
            samples.append(round((monotonic() - start) * 1000, 3))
        worker = psutil.Process(client.worker())
        stack.close()
        stopped([worker])
    return dict(cycles=len(samples), median_ms=statistics.median(samples),
                p95_ms=sorted(samples)[math.ceil(.95 * len(samples))-1], samples_ms=samples)


def idle_wake(python, idle_seconds):
    """Close the worker after real idle time, then measure the next business call."""
    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        root = Path(folder).resolve() / "repo"
        root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        client = Client(python, root, 0, False)
        stack.callback(client.close)
        client.start()
        first_worker = psutil.Process(client.worker())
        sleep(idle_seconds)
        if first_worker.is_running():
            raise AssertionError("worker did not exit after idle timeout")
        start = monotonic()
        client.business()
        elapsed = round((monotonic() - start) * 1000, 3)
        second_worker = psutil.Process(client.worker())
        stack.close()
        stopped([second_worker])
    return dict(idle_seconds=idle_seconds, old_worker_reaped=True,
                new_worker=second_worker != first_worker, wake_ms=elapsed)


def abba(pythons, cycles, idle_seconds=None):
    """Run the same probe A/B/B/A, keeping cold and warm measurements separate."""
    if len(pythons) != 2:
        raise ValueError("--abba requires exactly two Python interpreters")
    result = []
    for index in (0, 1, 1, 0):
        python = pythons[index].absolute()
        item = {"build_index": index, "cold": launch_times(python, cycles),
                "warm": warm_times(python, cycles)}
        if idle_seconds is not None:
            item["idle_wake"] = idle_wake(python, idle_seconds)
        result.append(item)
    return {"abba": result}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("python", type=Path, nargs="+")
    ap.add_argument("--cycles", default=20, type=int)
    ap.add_argument("--launch", action="store_true", help="Also measure new-client startup")
    ap.add_argument("--abba", action="store_true",
                    help="Run two wheel environments in A/B/B/A order")
    ap.add_argument("--idle-seconds", type=int, default=None,
                    help="After a real idle interval, require worker exit and measure wake-up")
    ap.add_argument("--report", type=Path, help="Write JSONL evidence to this temporary path")
    args = ap.parse_args()
    if args.cycles <= 0:
        ap.error("--cycles must be positive")
    if args.abba and len(args.python) != 2:
        ap.error("--abba requires exactly two Python interpreters")
    if args.idle_seconds is not None and args.idle_seconds <= 0:
        ap.error("--idle-seconds must be positive")

    if args.abba:
        record = {"platform": platform.platform(),
                  "builds": [
                      subprocess.check_output([p.absolute(), "-c",
                          "from importlib.metadata import version;import platform;"
                          "print(platform.python_version(), version('mcp'),version('handoff-ledger-mcp'))"],
                          text=True).strip()
                      for p in args.python]}
        record.update(abba(args.python, args.cycles, args.idle_seconds))
        line = json.dumps(record)
        print(line, flush=True)
        if args.report:
            args.report.write_text(line + "\n", encoding="utf-8")
    else:
        for i, interpreter in enumerate(args.python):
            version = subprocess.check_output([interpreter.absolute(), "-c",
                "from importlib.metadata import version;import platform;"
                "print(platform.python_version(), version('mcp'),version('handoff-ledger-mcp'))"],
                text=True).strip()
            record = {"build_index": i, "platform": platform.platform(),
                      "python_mcp_package": version}
            if args.launch:
                record["cold"] = launch_times(interpreter.absolute(), args.cycles)
                record["warm"] = warm_times(interpreter.absolute(), args.cycles)
            if args.idle_seconds is not None:
                record["idle_wake"] = idle_wake(interpreter.absolute(), args.idle_seconds)
            for count in (1, 2, 3):
                record.setdefault("baseline", []).append(measure(interpreter.absolute(), count, 0))
            for count in (1, 2):
                record.setdefault("restart", []).append(measure(interpreter.absolute(), count, args.cycles))
            line = json.dumps(record)
            print(line, flush=True)
            if args.report:
                with args.report.open("a", encoding="utf-8") as report:
                    report.write(line + "\n")
