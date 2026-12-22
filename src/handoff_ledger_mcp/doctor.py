"""Local diagnostics. Only the disposable fixture receives writes."""

import asyncio
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from .paths import (
    resolve_exchange_dir,
    resolve_memory_dir,
    resolve_project_root,
    safe_subdir,
)


async def _probe(repo, agent, checks):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    # Pin the same package even when the CLI was run from a source checkout.
    params = StdioServerParameters(
        command=sys.executable,
        cwd=str(repo),
        args=[
            "-m",
            "handoff_ledger_mcp",
            "--project",
            str(repo),
            "--home",
            str(repo.parent / "home"),
            "--exchange-dir",
            ".handoff-ledger",
            "--memory-dir",
            ".handoff-ledger/memory",
            "serve",
            "--agent",
            agent,
        ],
        env={
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            def is_error(result):
                # MCP 2 uses snake_case attributes, MCP 1 uses the wire names.
                return result.is_error if hasattr(result, "is_error") else result.isError

            async def call(name, **args):
                result = await session.call_tool(name, args)
                if is_error(result):
                    raise RuntimeError(name)
                return (
                    getattr(result, "structured_content", None)
                    or getattr(result, "structuredContent", None)
                    or json.loads(result.content[0].text)
                )

            found = {tool.name for tool in (await session.list_tools()).tools}
            checks[agent + "_tools"] = {
                "task_resume",
                "context_window",
                "context_share",
                "project_brief",
                "task_handoff",
            } <= found
            status = await call("handoff_status")
            checks[agent + "_binding"] = (
                Path(status["project"]) == repo and status["agent"] == agent
            )
            if agent == "writer":
                saved = await call("task_handoff", summary="Demo change")
                checks["write"] = saved["revision"] == 1 and saved["receipt"]["verified"]
            else:
                note = await call("task_resume")
                checks["read"] = note["revision"] == 1 and note["author"] == "writer"
                checks["file_change"] = note["receipt"]["changed"] == ["sample.py"]
                stale = await session.call_tool("task_handoff", {"summary": "old", "revision": 0})
                checks["conflict"] = (
                    is_error(stale)
                    and "handoff conflict" in stale.content[0].text
                    and (await call("task_handoff"))["revision"] == 1
                )


def diagnose(project=None, exchange_dir=None, memory_dir=None):
    root = resolve_project_root(project)
    checks = {}
    result = dict(
        project=str(root),
        python=platform.python_version(),
        checks=checks,
        scope="Temporary local Git project, two MCP stdio processes. No model calls.",
        external_clients="not tested",
    )
    checks["project_directory"] = root.is_dir()
    checks["git"] = shutil.which("git") is not None
    result["git_project"] = (root / ".git").exists()
    for name, directory in (
        ("exchange", resolve_exchange_dir(exchange_dir)),
        ("memory", resolve_memory_dir(memory_dir)),
    ):
        target = safe_subdir(root, directory)
        result[name] = str(target)
        parent = target
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        checks[name + "_access_hint"] = parent.is_dir() and os.access(parent, os.W_OK)
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE VIRTUAL TABLE probe USING fts5(body)")
        checks["fts5"] = True
    except sqlite3.Error:
        checks["fts5"] = False
    finally:
        db.close()

    stage = "fixture"
    try:
        with tempfile.TemporaryDirectory(prefix="hl-doctor-") as tmp:
            repo = Path(tmp).resolve() / "repo"
            repo.mkdir()
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
            subprocess.run(
                ["git", "init", "-q"],
                cwd=repo,
                check=True,
                timeout=10,
                env=env,
                capture_output=True,
            )
            for agent, value in (("writer", 1), ("reader", 2)):
                stage = agent
                (repo / "sample.py").write_text(f"x = {value}", encoding="utf-8")
                asyncio.run(asyncio.wait_for(_probe(repo, agent, checks), timeout=45))
                checks[stage + "_stdio"] = True
    except Exception as exc:
        checks[stage + "_stdio" if stage != "fixture" else stage] = False
        result["error"] = type(exc).__name__
    result["ok"] = all(checks.values())
    return result
