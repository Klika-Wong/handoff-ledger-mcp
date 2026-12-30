"""Connection-local MCP discovery. Tool exposure never grants authority or runs a tool."""
import hashlib
import json
import logging
import sqlite3
import time
import uuid
import re

CORE = frozenset(("handoff_status", "task_resume", "project_brief", "task_handoff"))
GROUPS = {
    "formal": ("task_get", "task_propose", "task_claim", "task_submit"),
    "memory": ("memory_search", "memory_propose", "memory_feed", "shared_catalog"),
    "private": ("private_note", "private_recall"),
    "sources": ("context_plan", "context_read", "context_window", "context_share"),
    "archive": ("context_capture", "context_compress", "context_search", "context_expand", "context_status"),
    "team": ("team_read", "team_verification_receipts", "team_submit", "team_leave"),
}
BY_TOOL = {tool: group for group, tools in GROUPS.items() for tool in tools}
SIGNALS = {
    "formal": r"正式任务|提案|领[取用]|认领|验收|提交任务|strict|formal|claim|propos|submit|review",
    "memory": r"记忆|决策|决定|共享池|偏好|记住|memor|decision|preference|shared pool",
    "private": r"私有|私人|私密|笔记|便签|private|scratch|personal note",
    "sources": r"资料|证据|摘录|引用|查阅|文档|原文|source|evidence|excerpt|document|citation",
    "archive": r"归档|压缩|历史对话|存档|上下文|archive|compress|context|transcript",
    "team": r"团队|组队|多智能体|协作组|队友|team|roster|peer",
}
INSTRUCTIONS = (
    "Start with task_resume(intent=short current goal). Relevant tools appear automatically. "
    "Refresh tools/list on changes. For sync=delta remove removed keys and merge updates. "
    "Use fresh=true after context loss. Never infer approval from notes."
)


def groups_for(name, args, payload):
    if name in BY_TOOL:
        group = BY_TOOL[name]
        return {group, "sources"} if name == "task_claim" else {group}
    text = str(args.get("intent") or args.get("question") or "")[:1024].casefold()
    groups = {g for g, pattern in SIGNALS.items() if re.search(pattern, text)}
    groups.update(BY_TOOL[word] for word in re.findall(r"[a-z_]+", text) if word in BY_TOOL)
    if payload.get("mode") == "strict" or (payload.get("tasks") and name == "handoff_status"):
        groups.add("formal")
    if payload.get("teams"):
        groups.add("team")
    if payload.get("direction") or payload.get("evidence") or payload.get("directions"):
        groups.add("sources")
    if payload.get("decisions_omitted") or payload.get("conflict_topics") or args.get("after_seq") is not None:
        groups.add("memory")
    if name == "task_resume" and payload.get("sync") == "unchanged" and not text:
        return None
    return groups


def _payload(result):
    if isinstance(result, tuple):
        return result[1]
    return getattr(result, "structured_content", None) or {}


def _compact(tool):
    # Strip generated labels only from the advertised copy, never from validation.
    key = "input_schema" if hasattr(tool, "input_schema") else "inputSchema"
    schema = dict(getattr(tool, key))
    schema.pop("title", None)
    props = {}
    for name, prop in schema.get("properties", {}).items():
        item = dict(prop)
        item.pop("title", None)
        if item.get("default") is None:
            item.pop("default", None)
        if tool.name in CORE and name not in ("revision", "files", "direction_revision"):
            item.pop("description", None)
        props[name] = item
        # Equivalent JSON Schema for nullable primitive, object and array types.
        variants = item.get("anyOf", [])
        if (len(variants) == 2 and variants[1] == {"type": "null"}
                and set(variants[0]) <= {"type", "items", "additionalProperties"}
                and isinstance(variants[0].get("type"), str)):
            item.pop("anyOf")
            item.update(variants[0])
            item["type"] = [item["type"], "null"]
    schema["properties"] = props
    if tool.name == "project_brief":
        props["lookup"] = {"type": "object", "description": "One: task_get, context_plan, memory_search. Map name to args."}
    update = {key: schema}
    if tool.name == "task_handoff":
        update["description"] = "Read, save, append, restore or list checkpoint history."
        props["revision"]["description"] = "Current revision, 0 for new."
        props["files"]["description"] = "Up to 30 project paths. Default: Git changes."
    if tool.name == "handoff_status":
        update["description"] = "Project, identity and tasks."
    out = "output_schema" if hasattr(tool, "output_schema") else "outputSchema"
    if getattr(tool, out, None):
        update[out] = {k: v for k, v in getattr(tool, out).items() if k != "title"}
    return tool.model_copy(update=update)


class DiscoveryHints:
    """Pending groups only, scoped to this project and client. Never an access grant."""
    def __init__(self, exchange, identity):
        self.exchange = exchange
        self.identity = identity
        self.key = None
        self.pending = None

    def start(self, session):
        params = getattr(session, "client_params", None)
        info = getattr(params, "clientInfo", None) or getattr(params, "client_info", None)
        if not info and not self.identity:
            return set()
        tag = [self.identity, getattr(info, "name", ""), getattr(info, "version", "")]
        self.key = hashlib.sha256(json.dumps(tag).encode()).hexdigest()
        with self.exchange.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_hints'").fetchone():
                return set()
            rows = db.execute("SELECT groups_csv FROM discovery_hints WHERE client=? AND expires>?",
                              (self.key, int(time.time())))
            return {group for row in rows for group in row[0].split(",") if group in GROUPS}

    def request(self, groups):
        if not self.key or not groups:
            return
        if self.pending is None:
            self.pending = uuid.uuid4().hex
        now = int(time.time())
        with self.exchange.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS discovery_hints(
                nonce TEXT PRIMARY KEY,client TEXT,groups_csv TEXT,expires INTEGER)""")
            db.execute("DELETE FROM discovery_hints WHERE expires<=?", (now,))
            db.execute("INSERT OR REPLACE INTO discovery_hints VALUES(?,?,?,?)",
                       (self.pending, self.key, ",".join(sorted(groups)), now + 7*86400))
            db.execute("""DELETE FROM discovery_hints WHERE rowid NOT IN
                       (SELECT rowid FROM discovery_hints ORDER BY rowid DESC LIMIT 64)""")

    def acknowledge(self):
        if self.pending:
            with self.exchange.connect() as db:
                db.execute("DELETE FROM discovery_hints WHERE nonce=?", (self.pending,))
            self.pending = None


def demand_server(base, exchange, identity):
    """One SDK server per stdio connection, supporting SDK 1.x and 2.x."""
    class DemandServer(base):
        def __init__(self, *args, **kwargs):
            self.hints = DiscoveryHints(exchange, identity)
            self.first_list = True
            self.factories = {}
            self.visible = CORE
            self.loaded = set()
            self.busy = 0
            self.owner = None
            self.bridge = False
            self.anchor = uuid.uuid4().hex
            self.watching = None
            self.recover_on_connect = False
            super().__init__(*args, **kwargs)

        def freeze(self):
            return dict(bridge=self.bridge, stamps=list(self.read_stamps.items()), watching=self.watching, anchor=self.anchor,
                        visible=sorted(self.visible), first=self.first_list,
                        key=self.hints.key, pending=self.hints.pending)

        def restore(self, state):
            self.read_stamps.update(state["stamps"])
            self.bridge = state.get("bridge", False)
            self.anchor = state.get("anchor", self.anchor)
            self.watching = tuple(state["watching"]) if state["watching"] else None
            self.visible = CORE.union(set(state["visible"]).intersection(self.factories))
            self.first_list = state["first"]
            self.hints.key = state["key"]
            self.hints.pending = state["pending"]

        def ensure(self, name):
            # Only factories registered for this identity are reachable.
            if name in self.factories and name not in self.loaded:
                self.factories[name]()
                self.loaded.add(name)

        async def _handle_list_tools(self, ctx, params=None):
            # SDK 2 passes the connection in the list handler.
            self.prepare(ctx.session)
            return await super()._handle_list_tools(ctx, params)

        def prepare(self, session):
            try:
                if self.first_list:
                    self.first_list = False
                    groups = self.hints.start(session)
                    if groups and "ledger_action" in self.factories:
                        self.bridge = True
                        self.visible = self.visible.union({"ledger_action"})
                    self.visible = self.visible.union(t for g in groups for t in GROUPS[g] if t in self.factories)
                else:
                    self.hints.acknowledge()
            except (OSError, sqlite3.Error, ValueError):
                logging.getLogger(__name__).warning("Discovery hints unavailable")

        async def list_tools(self):
            if hasattr(self, "get_context"):
                try:
                    context = self.get_context()
                    if context.request_context.request_id is not None:
                        self.prepare(context.session)
                except (LookupError, ValueError, AttributeError):
                    pass
            visible = self.visible
            for name in sorted(visible):
                self.ensure(name)
            tools = await super().list_tools()
            return [_compact(tool) for tool in tools if tool.name in visible]

        async def call_tool(self, name, arguments, *args, **kwargs):
            if name == "ledger_action":
                if not self.bridge or not isinstance(arguments, dict):
                    raise ValueError("compatibility tool unavailable")
                if "params" in arguments:
                    target = arguments.get("tool")
                    if (set(arguments) != {"tool", "params"} or not isinstance(target, str)
                            or target not in BY_TOOL or target not in self.factories
                            or not isinstance(arguments["params"], dict)):
                        raise ValueError("expected one available tool and its parameters")
                    name, arguments = target, arguments["params"]
            # Frozen catalogs can query existing project information without another list.
            # Keep writes, private stores and scoped grants on their own named tools.
            if name == "project_brief" and arguments and "lookup" in arguments:
                query = arguments["lookup"]
                if len(arguments) != 1 or not isinstance(query, dict) or len(query) != 1:
                    raise ValueError("one lookup only")
                name, arguments = next(iter(query.items()))
                if name not in ("task_get", "memory_search", "context_plan") or not isinstance(arguments, dict):
                    raise ValueError("unsupported project lookup")
            self.busy += 1
            try:
                return await self.dispatch(name, arguments, *args, **kwargs)
            finally:
                self.busy -= 1
                if not self.busy:
                    # Release heavyweight validation models once concurrent calls drain.
                    for old in self.loaded - self.visible:
                        self.remove_tool(old)
                        self.loaded.discard(old)

        async def dispatch(self, name, arguments, *args, **kwargs):
            # Existing clients may still know a valid tool by its original name.
            self.ensure(name)
            result = await super().call_tool(name, arguments, *args, **kwargs)
            payload = _payload(result)
            if name in ("task_resume", "task_handoff") and isinstance(payload, dict):
                before = self.watching
                if payload.get("task_id") and payload.get("revision") and not (arguments or {}).get("at_revision"):
                    self.watching = (payload["task_id"], payload["revision"])
                elif payload.get("selection"):
                    self.watching = None
                if before != self.watching:
                    from .activity import bookmark, observe_safely
                    if before:
                        observe_safely(exchange, before)
                    bookmark(exchange, self.owner, self.anchor, self.watching)
            groups = groups_for(name, arguments or {}, payload if isinstance(payload, dict) else {})
            if groups is not None:
                desired = CORE.union(t for group in groups for t in GROUPS[group] if t in self.factories)
                if self.bridge:
                    desired = desired.union({"ledger_action"})
                if desired != self.visible:
                    if desired - self.visible:
                        try:
                            self.hints.request(groups)
                        except (OSError, sqlite3.Error, ValueError):
                            logging.getLogger(__name__).warning("Could not retain discovery hint")
                    self.visible = desired
                    await self.notify_change(args[0] if args else kwargs.get("context"))
            return result

        async def notify_change(self, context):
            try:
                if context is None:
                    if not hasattr(self, "get_context"):
                        return
                    context = self.get_context()
                session = context.session
            except (LookupError, ValueError, AttributeError):
                return  # in-process SDK use without a live transport
            try:
                if hasattr(context, "notify_tools_changed"):
                    from mcp_types.version import MODERN_PROTOCOL_VERSIONS
                    if context.request_context.protocol_version in MODERN_PROTOCOL_VERSIONS:
                        await context.notify_tools_changed()
                        return
                await session.send_tool_list_changed()
            except Exception:
                # Never report a completed write as failed because a client disconnected.
                logging.getLogger(__name__).warning("Tool catalog notification was not delivered")

        def checkpoint(self):
            if self.watching:
                from .activity import observe_safely
                observe_safely(exchange, self.watching)

        async def recover(self):
            from .paths import resolve_home
            if (resolve_home() / "code-recovery").is_dir():
                import anyio
                from .recovery import reconnect
                try:
                    await anyio.to_thread.run_sync(reconnect, exchange)
                except (ValueError, OSError, sqlite3.Error):
                    logging.getLogger(__name__).warning("Recovery unavailable")

        async def watch(self):
            import anyio
            while True:
                await anyio.sleep(45)
                if self.watching:
                    await anyio.to_thread.run_sync(self.checkpoint)

        async def run_stdio_async(self, *, stdin=None, stdout=None):
            from mcp.server.lowlevel.server import NotificationOptions
            from mcp.server.stdio import stdio_server
            low = getattr(self, "_lowlevel_server", None) or self._mcp_server
            options = low.create_initialization_options(
                notification_options=NotificationOptions(tools_changed=True))
            import anyio
            try:
                async with stdio_server(stdin, stdout) as streams, anyio.create_task_group() as tasks:
                    tasks.start_soon(self.watch)
                    if self.recover_on_connect:
                        tasks.start_soon(self.recover)
                    try:
                        incoming, outgoing = streams
                        # Only private controller transports can report silent settlement.
                        if stdin is not None and hasattr(stdin, "track_requests"):
                            incoming = stdin.track_requests(incoming)
                        await low.run(incoming, outgoing, options)
                    finally:
                        tasks.cancel_scope.cancel()
            finally:
                self.checkpoint()

    return DemandServer
