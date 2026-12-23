"""Exercise four real MCP workers in the same harness, offline."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import handoff_ledger_mcp
from handoff_ledger_mcp.memory_flow import MemoryFlow


async def worker(root, role, ready, release, all_written):
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "handoff_ledger_mcp", "--project", str(root), "--home", str(root.parent / "notes"),
              "serve", "--agent", "host", "--instance", role, "--archive-task", role],
        cwd=str(root), env={"PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
                            "PYTHONPATH": str(Path(handoff_ledger_mcp.__file__).resolve().parents[1])},
    )
    async with stdio_client(server) as (rd, wr), ClientSession(rd, wr) as conn:
        await conn.initialize()

        async def call(name, **arguments):
            r = await conn.call_tool(name, arguments)
            if getattr(r, "is_error", getattr(r, "isError", False)):
                raise RuntimeError(name)
            return (getattr(r, "structured_content", None) or getattr(r, "structuredContent", None)
                    or json.loads(r.content[0].text))

        status = await call("handoff_status")
        assert status["identity"] == "host:" + role and status["archive_task"] == role
        await call("private_note", title="Draft", body=role)
        await call("context_capture", content="test archive " + role)
        # Synchronize writes to one project event stream.
        ready.put_nowait(role)
        await release.wait()
        for index in range(2):
            await call("memory_propose", kind="lesson", title=role, body=f"sample {index}")
        ready.put_nowait(role)
        await asyncio.wait_for(all_written.wait(), timeout=45)
        notes = await call("private_recall")
        assert notes["total"] == 1 and notes["entries"][0]["body"] == role
        result = await call("context_search", query="test archive")
        assert str(result).count("test archive") == 1 and "test archive " + role in str(result)
        preview = await call("memory_feed", reader_id="inbox", advance=False)
        assert [r["seq"] for r in preview["events"]] == list(range(1, 9))
        ack = await call("memory_feed", reader_id="inbox", advance=False, ack_seq=preview["next_cursor"])
        assert not ack["events"] and ack["cursor"] == 8
        assert (await call("memory_search"))["total"] == 0


async def demo(root):
    ready = asyncio.Queue()
    release = asyncio.Event()
    all_written = asyncio.Event()
    roles = ["author", "reader", "tester", "reviewer"]

    async def coordinate():
        for event in (release, all_written):
            arrived = {await ready.get() for _ in roles}
            assert arrived == set(roles)
            event.set()

    await asyncio.wait_for(asyncio.gather(coordinate(), *(
        worker(root, r, ready, release, all_written) for r in roles
    )), timeout=120)
    store = MemoryFlow(root)
    assert store.rebuild_index()["counts"]["candidate"] == 8
    print("PASS. Four roles, eight ordered proposals, four independent cursors and archives.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ledger-roles-") as tmp:
        repo = Path(tmp).resolve() / "demo"
        repo.mkdir()
        asyncio.run(demo(repo))
