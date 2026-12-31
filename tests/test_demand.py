"""Exercise SDK discovery through the stdio transport, including an initially cold call."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.server import build_server
from test_light_mcp import call

CORE = {"task_resume", "task_handoff", "handoff_status", "project_brief"}


def names(server):
    return {t.name for t in asyncio.run(server.list_tools())}


class Demand(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "project"
        self.project.mkdir()
        # Keep auto-discovery inside this fixture even when TEMP is in another Git tree.
        (self.project / ".git").mkdir()
        self.x = Exchange(self.project)
        self.home = self.project.parent / "home"

    def server(self, agent="codex", profile="standard"):
        return build_server(self.x, client=agent, home=self.home, profile=profile)

    def test_lazy_loading_isolated_and_reversible(self):
        a, b = self.server(), self.server()
        self.assertEqual(a.loaded,set())
        self.assertEqual(names(a),CORE)
        self.assertEqual(a.loaded,CORE)
        call(a,"project_brief",question="查找我的私有笔记")
        self.assertEqual(names(a),CORE | {"private_note","private_recall"})
        self.assertEqual(names(b),CORE)
        self.assertNotIn("memory_search",a.loaded)
        call(a,"task_resume",intent="继续")
        self.assertEqual(names(a),CORE)
        self.assertNotIn("team_submit",a.loaded)

    def test_reclaim_and_reload(self):
        s = self.server()
        for _ in range(3):
            call(s, "task_resume", intent="private notes")
            self.assertIn("private_recall", names(s))
            self.assertEqual(call(s, "private_recall")["total"], 0)
            call(s, "task_resume", intent="continue")
            self.assertEqual(names(s), CORE)
            self.assertEqual(s.loaded, CORE)

    def test_frozen_lookup(self):
        s = self.server()
        names(s)
        query = {"query": "planning"}
        via = call(s, "project_brief", lookup={"memory_search": query})
        direct = call(s, "memory_search", **query)
        via.pop("reference_now")
        direct.pop("reference_now")
        self.assertEqual(via, direct)
        for tool in ("task_submit", "private_recall", "context_share", "project_brief"):
            with self.assertRaises(Exception):
                call(s, "project_brief", lookup={tool: {}})

    def test_identity_and_access(self):
        anon = self.server(None)
        call(anon,"task_resume",intent="private_note team_submit context_share")
        self.assertFalse(names(anon) & {"team_submit","context_share","private_note","private_recall"})
        with self.assertRaises(Exception):
            call(anon,"private_recall")
        readonly = self.server(profile="observe")
        call(readonly,"project_brief",question="private_note task_submit")
        self.assertNotIn("task_submit",names(readonly))
        with self.assertRaises(Exception):
            call(readonly,"task_handoff",task_id="x",summary="blocked",revision=0)
        self.assertEqual(self.x.list_handoffs(),[])

    def test_non_refreshing_client_and_validation(self):
        s = self.server()
        self.assertNotIn("private_recall",names(s))
        self.assertEqual(call(s,"private_recall")["total"],0)
        self.assertIn("private_recall",names(s))
        call(s,"task_handoff",task_id="x",summary="v1",revision=0)
        with self.assertRaises(Exception):
            call(s,"task_handoff",task_id="x",summary="stale",revision=0)
        self.assertEqual(self.x.task_handoff("x")["revision"],1)

    def test_stdio(self):
        asyncio.run(self.check_wire())

    async def check_wire(self):
        changed = asyncio.Event()

        async def on_message(message):
            event = getattr(message, "root", message)
            if getattr(event, "method", None) == "notifications/tools/list_changed":
                changed.set()

        env = {"HANDOFF_LEDGER_HOME":str(self.home),"PYTHONUTF8":"1"}
        if os.environ.get("PYTHONPATH"):
            env["PYTHONPATH"] = os.environ["PYTHONPATH"]
        params = StdioServerParameters(command=sys.executable, cwd=str(self.project), env=env,
                                       args=["-B","-m","handoff_ledger_mcp","serve","--agent","codex"])
        async with stdio_client(params) as streams, ClientSession(*streams,message_handler=on_message) as client:
            caps = (await client.initialize()).model_dump(by_alias=True)["capabilities"]
            self.assertTrue(caps["tools"]["listChanged"])

            async def listed():
                return {t.name for t in (await client.list_tools()).tools}

            self.assertEqual(await listed(), CORE)
            lookup = await client.call_tool("project_brief", {"lookup": {"memory_search": {"query": "demo"}}})
            self.assertFalse(lookup.model_dump(by_alias=True)["isError"])
            self.assertIn("memory_search", await listed())
            for goal, expected in [("private notes",CORE | {"private_note","private_recall"}),("continue",CORE)]:
                changed.clear()
                result = await client.call_tool("task_resume", {"intent":goal})
                self.assertFalse(result.model_dump(by_alias=True)["isError"])
                await asyncio.wait_for(changed.wait(),timeout=5)
                self.assertEqual(await listed(),expected)
            result = await client.call_tool("private_recall",{})
            self.assertEqual(result.model_dump(by_alias=True)["structuredContent"]["total"],0)

    def test_cache_only_client_reconnect(self):
        asyncio.run(self.check_reconnect())

    async def check_reconnect(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def open_client(agent):
            env = {"HANDOFF_LEDGER_HOME":str(self.home),"PYTHONUTF8":"1"}
            if os.environ.get("PYTHONPATH"):
                env["PYTHONPATH"] = os.environ["PYTHONPATH"]
            params = StdioServerParameters(command=sys.executable,cwd=str(self.project),env=env,
                args=["-B","-m","handoff_ledger_mcp","serve","--agent",agent])
            async with stdio_client(params) as streams, ClientSession(*streams) as client:
                await client.initialize()
                yield client, {t.name for t in (await client.list_tools()).tools}

        async with open_client("codex") as (client, names):
            self.assertEqual(names,CORE)
            await client.call_tool("task_resume", {"intent":"private notes"})
            # Acknowledge this change, then ignore the second notification.
            self.assertIn("private_recall",{t.name for t in (await client.list_tools()).tools})
            await client.call_tool("task_resume", {"intent":"project memory"})
        async with open_client("other") as (_, names):
            self.assertEqual(names,CORE)
        async with open_client("codex") as (client, names):
            self.assertIn("ledger_action", names)
            # Never refresh this list. Access a different authorized group.
            result = await client.call_tool("ledger_action", {"tool": "private_recall", "params": {}})
            self.assertEqual(result.model_dump(by_alias=True)["structuredContent"]["total"], 0)
            self.assertIn("memory_search",names)
            self.assertNotIn("private_recall",names)

    def test_frozen_bridge_grants(self):
        s = self.server()
        with self.assertRaises(Exception):
            call(s, "ledger_action", tool="task_claim", params={})
        s.bridge = True
        self.assertIn("private_recall", call(s, "ledger_action")["tools"])
        self.assertIn("task_id", call(s, "ledger_action", tool="task_get")["parameters"])
        self.assertEqual(call(s, "ledger_action", tool="private_recall", params={})["total"], 0)
        with self.assertRaises(Exception):
            call(s, "ledger_action", tool="task_submit", params={})
        for target in ("task_handoff", "ledger_action", "unknown"):
            with self.assertRaises(Exception):
                call(s, "ledger_action", tool=target, params={})
        anon = self.server(None)
        anon.bridge = True
        self.assertNotIn("private_note", call(anon, "ledger_action")["tools"])
        with self.assertRaises(Exception):
            call(anon, "ledger_action", tool="private_note", params={})

    def test_hints_expiry_and_concurrent_ack(self):
        from handoff_ledger_mcp.demand import DiscoveryHints
        a,b,c = [DiscoveryHints(self.x,"codex") for _ in range(3)]
        self.assertFalse(a.start(None))
        self.assertFalse(b.start(None))
        a.request({"memory"})
        b.request({"team"})
        a.acknowledge()
        self.assertEqual(c.start(None),{"team"})
        with self.x.connect() as db:
            db.execute("UPDATE discovery_hints SET expires=0")
        self.assertFalse(c.start(None))
