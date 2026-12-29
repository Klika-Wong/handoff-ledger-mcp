"""CI only. Measure declarations on the wire, never customer content."""
import asyncio
import json
import tempfile
from pathlib import Path

import tiktoken
from handoff_ledger_mcp.auto_session import startup_catalog
from handoff_ledger_mcp.demand import CORE
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.server import build_server


async def check(project):
    encoding = tiktoken.get_encoding("o200k_base")
    exchange = Exchange(project)
    for options in ({}, {"home": project}, {"instance": "alpha", "private_home": project},
                    {"team_peer": "alpha"}, {"archive_task": "task", "instance": "alpha"}):
        server = build_server(exchange, client="codex", profile=startup_catalog(exchange, **options), **options)
        tools = await server.list_tools()
        assert {t.name for t in tools} == CORE
        wire = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools]
        size = len(encoding.encode_ordinary(json.dumps(wire, separators=(",", ":"), ensure_ascii=False)))
        print(list(options), size)
        assert size <= 900, size
    server = build_server(exchange, client="codex", profile="batch")
    batch = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in await server.list_tools()]
    size = len(encoding.encode_ordinary(json.dumps(batch, separators=(",", ":"), ensure_ascii=False)))
    print("batch", size)
    assert size <= 900, size


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(check(Path(directory)))
