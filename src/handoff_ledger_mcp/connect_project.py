"""Project-scoped stdio setup. Never execute commands taken from client configuration."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

from .memory_flow import _unlinked
from .runner_lock import _exclusive_runner_lock

TARGETS = {
    "codex": ".codex/config.toml",
    "deepseek": ".dsh/handoff-ledger.cordis.yml",
    "claude-code": ".mcp.json",
    "gemini-cli": ".gemini/settings.json",
    "opencode-v1": "opencode.json",
    "opencode-v2": "opencode.json",
    "cursor": ".cursor/mcp.json",
    "workbuddy": ".workbuddy/mcp.json",
    "antigravity": ".agents/mcp_config.json",
}


def _toml(text):
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            raise ValueError("Python 3.10 needs tomli for Codex installation") from None
    try:
        return tomllib.loads(text)
    except ValueError:
        raise ValueError("invalid Codex config; file unchanged") from None


def _object(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate settings keys; file unchanged")
    return dict(pairs)


def _table(obj, key):
    table = obj.setdefault(key, {})
    if not isinstance(table, dict):
        raise ValueError("client configuration is not a settings table")
    return table


def merge(fmt, text, snippet):
    """Add exactly one named server. Preserve other servers and refuse conflicting definitions."""
    if fmt == "deepseek":
        if text:
            if json.loads(text, object_pairs_hook=_object) != snippet:
                raise ValueError("existing DeepSeek overlay differs; review manually")
            return text, False
        return json.dumps(snippet, ensure_ascii=False, indent=2) + "\n", True
    if fmt == "codex":
        servers = _table(_toml(text), "mcp_servers")
        name = "handoff_ledger"
        entry = _toml(snippet)["mcp_servers"][name]
    else:
        obj = json.loads(text or "{}", object_pairs_hook=_object)
        if not isinstance(obj, dict):
            raise ValueError("client configuration is not an object")
        name = "handoff-ledger"
        if fmt.startswith("opencode-"):
            servers = _table(obj, "mcp")
            if fmt == "opencode-v2" and servers and "servers" not in servers:
                raise ValueError("existing OpenCode config uses V1; select opencode-v1")
            if fmt == "opencode-v1" and "servers" in servers:
                raise ValueError("existing OpenCode config uses V2; select opencode-v2")
            if fmt == "opencode-v2":
                servers = _table(servers, "servers")
                entry = snippet["mcp"]["servers"][name]
            else:
                entry = snippet["mcp"][name]
        else:
            servers = _table(obj, "mcpServers")
            entry = snippet["mcpServers"][name]
    if name in servers:
        if servers[name] != entry:
            raise ValueError("existing Handoff Ledger settings differ; review manually, file unchanged")
        return text, False
    if fmt == "codex":
        updated = text + ("\n" if text else "") + snippet
        _toml(updated)
        return updated, True
    servers[name] = entry
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", True


async def _verify(project, args, agent):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable, args=args, cwd=str(project))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            if "handoff_status" not in {t.name for t in tools.tools}:
                raise ValueError("missing handoff_status")
            result = await session.call_tool("handoff_status")
            status = (getattr(result, "structured_content", None)
                      or getattr(result, "structuredContent", None)
                      or json.loads(result.content[0].text))
            if Path(status["project"]) != project or status["agent"] != agent:
                raise ValueError("wrong project or agent")


def verify(project, args, agent):
    # Never start the importer as part of a preflight. Use only our generated arguments.
    if "--sync-memory" in args:
        args = args[:args.index("--sync-memory")]
    try:
        asyncio.run(asyncio.wait_for(_verify(project, args, agent), timeout=30))
    except Exception:
        raise ValueError("stdio preflight failed; check the installed package with hl doctor") from None


def _read(path):
    _unlinked(path)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 2**20:
        raise ValueError("unsupported client settings file")
    return path.read_bytes()


def install(project, fmt, snippet, generated_args, agent):
    target = project / TARGETS[fmt]
    if fmt.startswith("opencode-") and os.path.lexists(project / "opencode.jsonc"):
        raise ValueError("existing OpenCode JSONC needs manual merge; use setup without --install")
    old = _read(target)
    updated, changed = merge(fmt, (old or b"").decode("utf-8-sig"), snippet)
    verify(project, generated_args, agent)
    with _exclusive_runner_lock(project / ".handoff-ledger" / "client-setup.lock"):
        if _read(target) != old:
            raise ValueError("settings changed during preflight; retry")
        if changed:
            target.parent.mkdir(parents=True, exist_ok=True)
            _unlinked(target)
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
                    temp = Path(f.name)
                    f.write(updated.encode("utf-8"))
                    f.flush()
                    os.fsync(f.fileno())
                if _read(target) != old:
                    raise ValueError("settings changed during install; retry")
                os.replace(temp, target)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
    return dict(client=fmt, path=TARGETS[fmt], changed=changed, verified=True, transport="stdio")
