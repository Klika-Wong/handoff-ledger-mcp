"""Inspect current private bytes on Windows or RSS on Linux after a controlled MCP workload."""
import asyncio
import ctypes
import gc
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from handoff_ledger_mcp.auto_session import startup_catalog
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.server import build_server


def memory():
    if sys.platform == "win32":
        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32),
                        ("values", ctypes.c_size_t * 9)]
        info = Counters()
        info.cb = ctypes.sizeof(info)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(info), info.cb):
            raise OSError("process counters unavailable")
        return info.values[8]
    if sys.platform.startswith("linux"):
        return int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    return None


async def sample(bound):
    with tempfile.TemporaryDirectory() as tmp:
        ex = Exchange(Path(tmp).resolve())
        options = {"home": tmp} if bound else {}
        server = build_server(ex, client="codex", profile=startup_catalog(ex, **options), **options)
        initial = len(await server.list_tools())
        gc.collect()
        cold = memory()
        if hasattr(server, "loaded"):
            for intent in ("team", "archive", "private notes", "memory", "formal", "sources", "continue"):
                await server.call_tool("task_resume", {"intent": intent})
                await server.list_tools()
        gc.collect()
        print(json.dumps(dict(initial=initial, retained=len(getattr(server, "loaded", range(initial))),
                              cold=cold, idle=memory())), flush=True)
        sys.stdin.readline()


def run(bound):
    procs = [subprocess.Popen([sys.executable, __file__, bound], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) for _ in range(4)]
    try:
        results = [json.loads(p.stdout.readline()) for p in procs]
        print(bound, results)
    finally:
        for proc in procs:
            proc.stdin.close()
            proc.wait(timeout=30)
            proc.stdout.close()
    assert all(p.returncode == 0 for p in procs)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        asyncio.run(sample(sys.argv[1] == "bound"))
    else:
        for setting in ("ordinary", "bound"):
            run(setting)
