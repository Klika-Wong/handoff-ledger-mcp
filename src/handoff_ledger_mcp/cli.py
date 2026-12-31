"""Command-line interface (`handoff-ledger-mcp` / short alias `hl`)."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
from pathlib import Path
import sqlite3
import sys
from .launcher import idle_option, base_parser, add_serve, connection_options, run_server

from . import checkpoints
from .agent_memory import binding, pool_directories
from .evidence import EvidenceError
from .git_state import diff_stat
from .exchange import ConnectorError, Exchange
from .memory_flow import MemoryFlow, MemoryFlowError
from .memory_import import discover, import_selected
from .pool_import import export_to_pool, import_to_project
from .recall import active_rows, report as memory_report

DEFAULT_TEAM_MODELS = {"codex": "gpt-6-astra", "antigravity": "gemini-4-neon-high"}
STARTER_PROJECT_CONTEXT = """# Project Context

Brief summary of this repository's purpose, architecture, and hard constraints.
Keep the top summary concise so any AI coding agent understands the project immediately
when calling `project_brief`.

### match: architecture setup config
- README.md
- pyproject.toml

### match: tests ci verification
- tests/
"""


def _config_snippet(
    project: Path | None,
    agent: str,
    client_format: str,
    *,
    exchange_dir: str | None = None,
    memory_dir: str | None = None,
    home: str | None = None,
    installed: bool = False,
    codex_batch: bool = False,
    instance: str | None = None,
    archive_task: str | None = None,
    isolated_instance: bool = False,
    profile: str | None = None,
    idle_seconds: int | None = None,
    sources=(),
    install_args=None,
) -> dict | list | str:
    binding(agent, instance, archive_task)
    command = sys.executable if installed else "uvx"
    args = ["-m", "handoff_ledger_mcp"] if installed else ["handoff-ledger-mcp"]
    if project is not None:
        args += ["--project", str(project)]
    if exchange_dir:
        args += ["--exchange-dir", exchange_dir]
    if memory_dir:
        args += ["--memory-dir", memory_dir]
    if home:
        args += ["--home", home]
    args += ["serve", "--agent", agent]
    if idle_seconds is not None:
        args += ["--idle-seconds", str(idle_seconds)]
    if codex_batch:
        if profile not in (None, "full"):
            raise ConnectorError("--codex-batch requires task proposals")
        profile = "batch"
    if profile is not None:
        args += ["--profile", profile]
    if instance:
        args += ["--instance", instance]
    if isolated_instance:
        args.append("--isolated-instance")
    if archive_task:
        args += ["--archive-task", archive_task]

    for source in sources:
        args.extend(["--sync-memory", source])
    if install_args is not None:
        # An installed client must never import a Python module from its project.
        args.insert(0, "-I")
        install_args.extend(args)
    if client_format == "codex":
        quoted_args = ", ".join(json.dumps(item, ensure_ascii=False) for item in args)
        permissions = ""
        if codex_batch:
            tools = ("handoff_status", "task_handoff", "task_propose")
            permissions = f"enabled_tools = {json.dumps(tools)}\n" + "".join(
                f'tools.{name}.approval_mode = "approve"\n' for name in tools
            )
        return (
            "[mcp_servers.handoff_ledger]\n"
            f"command = {json.dumps(command, ensure_ascii=False)}\n"
            f"args = [{quoted_args}]\n"
            f"{permissions}"
        )
    if client_format == "deepseek":
        # JSON is also valid YAML. Only load this overlay for the selected project.
        config = dict(serverName="handoff_ledger", transport="stdio", command=command,
                      args=args, failOnStartupError=True)
        return [dict(insert=[dict(id="handoff-ledger", name="@deepseek-ai/dsh-mcp-client",
                                  config=config)])]
    if client_format in ("opencode", "opencode-v1", "opencode-v2"):
        local = {"type": "local", "command": [command, *args]}
        if client_format == "opencode-v2":
            return {"mcp": {"servers": {"handoff-ledger": local}}}
        # Keep the original config --format opencode contract for v1.
        return {"mcp": {"handoff-ledger": {**local, "enabled": True}}}
    return {
        "mcpServers": {
            "handoff-ledger": {
                "command": command,
                "args": args,
            }
        }
    }


def _prompt(question: str) -> str:
    try:
        return input(question).strip()
    except EOFError:
        return ""


def _approve_memory_entry(mf: MemoryFlow, entry_id: str, actor: str) -> dict:
    entry = mf.get_entry(entry_id)
    if entry is None:
        raise MemoryFlowError(f"unknown entry_id: {entry_id}")
    if entry["stage"] != "candidate":
        raise MemoryFlowError("review requires a pending candidate")
    token = None
    if entry["kind"] in ("decision", "agreement"):
        token = mf.issue_grant(f"confirm:{entry_id}")["token"]
    return mf.append_event(
        actor=actor,
        event_type="confirm",
        kind=entry["kind"],
        payload={},
        entry_id=entry_id,
        grant_token=token,
    )


def _show_team_provenance(exchange: Exchange, task: dict, prov: dict | None = None) -> None:
    body = task.get("body") or {}
    if not body.get("team_provenance"):
        return
    if prov is None:
        from . import team
        prov = team.provenance_status(exchange, body["team_provenance"])
    if not prov:
        return
    print(
        f"  Team provenance: run={prov['run_id']} rev={prov.get('board_revision')}",
        file=sys.stderr,
    )
    for art in prov.get("artifacts") or []:
        receipt = art.get("verification_receipt_id") or "none"
        print(
            f"    - artifact {art['task']} v{art['version']} digest={art['digest']} "
            f"receipt={receipt} status={art['verification_status']} ({art['effective_reason']})",
            file=sys.stderr,
        )
    if "linked_verification_revoked" in prov.get("warnings", []):
        print(
            f"  WARNING [{task['id'][:8]}] Linked independent verification receipt was revoked!",
            file=sys.stderr,
        )
    if "linked_artifact_changed" in prov.get("warnings", []):
        print(
            f"  WARNING [{task['id'][:8]}] Linked team artifact changed since draft creation!",
            file=sys.stderr,
        )


def _preview_approval(exchange: Exchange, task: dict) -> None:
    _show_team_provenance(exchange, task)
    scope = exchange.approval_scope(task)
    if scope["state"] == "unavailable":
        raise ConnectorError("Cannot inspect draft scope: " + scope["diagnostic"])
    if scope["state"] == "non_git":
        print("  No Git repository. Review will check only listed file hashes.", file=sys.stderr)
    if scope["outside"]:
        print(
            f"  WARNING [{task['id'][:8]}] Existing changes outside allowlist will block acceptance: "
            + json.dumps(scope["outside"], ensure_ascii=False)
            + ". Check git status or use a clean working tree before approval.",
            file=sys.stderr,
        )


def _interactive_approve(
    exchange: Exchange,
    mf: MemoryFlow,
    *,
    actor: str,
    auto_yes: bool = False,
) -> dict:
    drafts = [exchange.get(item["id"]) for item in exchange.list_tasks(state="draft")]
    candidates = mf.query(stage="candidate", limit=50)["entries"]
    summary = {
        "project": str(exchange.project),
        "tasks_approved": [],
        "tasks_rejected": [],
        "memories_approved": [],
        "memories_rejected": [],
    }
    if not drafts and not candidates:
        return summary

    for task in drafts:
        body = task["body"]
        files_str = ", ".join(body.get("files") or [])
        if not auto_yes:
            print(f"\n[Draft Task] {body['title']} ({task['id'][:8]})", file=sys.stderr)
            print(f"  Proposed by: {body.get('proposed_by', 'worker')}", file=sys.stderr)
            print(f"  Allowlisted files: {files_str}", file=sys.stderr)
            print(f"  Goal: {body['goal']}", file=sys.stderr)
            for cond in body.get("acceptance") or []:
                print(f"  - Accept: {cond}", file=sys.stderr)
        _preview_approval(exchange, task)
        choice = "y" if auto_yes else _prompt("  Approve & lock baseline SHA-256? [y]es / [n]o / [s]kip: ").lower()
        if choice in ("y", "yes"):
            exchange.approve_task(task["id"], actor=actor)
            summary["tasks_approved"].append(task["id"])
        elif choice in ("n", "no"):
            reason = "rejected in hl approve" if auto_yes else (_prompt("  Rejection reason: ") or "rejected")
            exchange.reject_draft(task["id"], reason=reason, actor=actor)
            summary["tasks_rejected"].append(task["id"])

    for entry in candidates:
        if auto_yes:
            choice = "y"
        else:
            print(
                f"\n[Candidate Memory · {entry['kind']}] {entry.get('title') or '(untitled)'} ({entry['id'][:8]})",
                file=sys.stderr,
            )
            print(f"  Body: {entry.get('body') or ''}", file=sys.stderr)
            choice = _prompt("  Approve into active project memory? [y]es / [n]o / [s]kip: ").lower()
        if choice in ("y", "yes"):
            _approve_memory_entry(mf, entry["id"], actor=actor)
            summary["memories_approved"].append(entry["id"])
        elif choice in ("n", "no"):
            mf.append_event(
                actor=actor,
                event_type="reject",
                kind=entry["kind"],
                payload={"reason": "rejected in hl approve"},
                entry_id=entry["id"],
            )
            summary["memories_rejected"].append(entry["id"])
    return summary


def _show_review(exchange: Exchange, task: dict, checks: dict) -> None:
    def show(line: str) -> None:
        print(line, file=sys.stderr)

    body = task["body"]
    scope = checks["scope"]
    show(f"\n[Review Task] {body['title']} ({task['id'][:8]})")
    show(f"  Worker: {task.get('worker')}")
    show(f"  Summary: {(task.get('result') or {}).get('summary', '')}")
    _show_team_provenance(exchange, task, checks.get("team_provenance"))
    for condition in body["acceptance"]:
        show(f"  Check manually: {condition}")
    approved = [f["path"] for f in body["baseline"]["files"]]
    show(f"  Approved files ({len(approved)}): {', '.join(approved)}")
    if checks["integrity"]["ok"]:
        show(f"  SHA-256 matches submission: {checks['integrity']['checked']} files")
        paths = checks["changed_from_baseline"]
        show(f"  Changed since approval ({len(paths)}): {', '.join(paths) or 'none'}")
    else:
        for issue in checks["integrity"]["problems"]:
            show(f"  SHA-256 NOT VERIFIED: {issue.get('path', '')} {issue['reason']}")
    if scope["state"] == "non_git":
        show("  No Git repository. Only the approved file hashes can be checked.")
    elif scope["state"] in ("checked", "legacy"):
        if scope["state"] == "legacy":
            show("  Legacy task without a Git baseline. Only current changes are visible.")
        for key in ("staged", "unstaged", "untracked", "committed"):
            paths = scope[key]
            show(f"  {key.title()} ({len(paths)}): " + json.dumps(paths, ensure_ascii=False))
        for staged in (True, False):
            stat = diff_stat(exchange.project, approved, staged=staged)
            if stat:
                label = "staged" if staged else "unstaged"
                show(f"  Git diff --stat ({label}, approved paths):\n{stat}")
    for error in checks["errors"]:
        show(f"  ACCEPTANCE BLOCKED: {error}")


def _interactive_review(exchange: Exchange, *, auto_yes: bool = False) -> dict:
    pending = [exchange.get(item["id"]) for item in exchange.list_tasks(state="review", limit=None)]
    summary = {
        "project": str(exchange.project), "accepted": [], "blocked": [],
        "skipped": [], "issues": {},
    }
    for task in pending:
        task_id = task["id"]
        checks = exchange.review_checks(task)
        if checks["errors"]:
            summary["issues"][task_id] = checks["errors"]
        if auto_yes:
            choice = "s" if checks["errors"] else "y"
        else:
            _show_review(exchange, task, checks)
            options = "[n] block / [s] skip" if checks["errors"] else "[y] accept / [n] block / [s] skip"
            choice = _prompt(f"  Verdict? {options}: ").lower()
        if choice in ("y", "yes") and not checks["errors"]:
            note = "" if auto_yes else _prompt("  Acceptance note (Enter for default): ")
            exchange.review(task_id, "accepted", note or "Accepted via hl review (SHA-256 verified)")
            summary["accepted"].append(task_id)
        elif choice in ("n", "no"):
            reason = _prompt("  Block reason: ") or "Blocked via hl review"
            exchange.review(task_id, "blocked", reason)
            summary["blocked"].append(task_id)
        else:
            summary["skipped"].append(task_id)
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser, sub = base_parser()
    sub.add_parser("clients", help="Detect local clients without starting them or opening a ledger")
    live = sub.add_parser("run", help="Send one text goal to installed model CLIs (uses quota)")
    live.add_argument("goal", help="Text only. No project files or previous topics are sent.")
    live.add_argument("--from", dest="first", metavar="HOST[:MODEL]", help="Choose the drafting host")
    live.add_argument("--to", dest="second", metavar="HOST[:MODEL]", help="Require a specific reviewer")
    live.add_argument("--only", metavar="HOST[:MODEL]", help="Use exactly one client")
    live.add_argument("--dry-run", action="store_true", help="Preview the route without inference or writes")
    live.add_argument("--json", action="store_true", help="Print the result and per-stage timings as JSON")

    code = sub.add_parser("code", help="Find related Git files, edit them together and run local tests")
    code.add_argument("goal", help="Goal or new instructions for the unfinished change")
    code.add_argument("--file", action="append", help="Pin a source path (repeatable). Omit both lists for discovery.")
    code.add_argument("--test", action="append", help="Pin a unittest or Node test (repeatable)")
    code.add_argument("--take-over", metavar="TOPIC", help="Continue a verified code checkpoint")
    code.add_argument("--window-kib", type=int, choices=range(8, 97), default=48, metavar="8..96",
                      help="Source and test excerpt budget per request (default 48 KiB)")
    code.add_argument("--no-memory", action="store_true", help="Do not include operator-shared notes")
    code.add_argument("--relay", action="store_true",
                      help="Hand off after one source layer if tests still fail")
    code.add_argument("--suite", choices=("unittest", "node"),
                      help="Also require unittest discovery under tests/ or node --test")
    code.add_argument("--from", dest="first", metavar="HOST[:MODEL]")
    code.add_argument("--to", dest="second", metavar="HOST[:MODEL]")
    code.add_argument("--only", metavar="HOST[:MODEL]", help="Run one client, saving the checkpoint")
    code.add_argument("--fallback", action="append", default=[], metavar="HOST[:MODEL]",
                      help="Limit the route to named alternatives, including other models of a host (automatic mode)")
    code.add_argument("--auto-resume", action="store_true",
                      help="With --yes, wait in the background for exhausted models and resume the checked task")
    code.add_argument("--retry-preflight", action="store_true",
                      help="With --auto-resume also retry clients unavailable before sending data")
    recovery = sub.add_parser("recovery", help="Manage local automatic quota recovery for this project")
    recovery.add_argument("action", choices=("list", "status", "cancel", "restart", "revive"))
    recovery.add_argument("topic", nargs="?")
    code.add_argument("--yes", action="store_true", help="Apply and execute without diff review. Trusted projects only.")
    code.add_argument("--dry-run", action="store_true", help="Check paths and route only, no model requests or edits")

    go = sub.add_parser("go", help="See the next step, or start a manual team from one goal")
    go.add_argument("goal", nargs="?", help="Create a manual Codex + Antigravity run. No host launch.")
    view = go.add_mutually_exclusive_group()
    view.add_argument("--topic", help="Recheck one handoff or formal task instead")
    view.add_argument("--board", action="store_true", help="Open the project board immediately")
    board = sub.add_parser("board", help="Open a local progress board. Ctrl+C stops it.")
    board.add_argument("--demo", action="store_true", help="Try sample data without opening a ledger")
    board.add_argument("--memory", action="store_true", help="Enable the local operator memory editor")
    board.add_argument("--no-open", action="store_true", help="Print the local URL without opening it")

    from .offline_exchange import add_parser
    add_parser(sub)

    sub.add_parser("doctor", help="Check local prerequisites and test two MCP processes in a disposable Git project")
    sub.add_parser("discover", help="List installed host models and active project listeners")
    group = sub.add_parser("team", help="Start a bounded project from a goal and a budget")
    group.add_argument("--goal", required=True)
    group.add_argument("--calls", required=True, type=int)
    group.add_argument("--chars", type=int, default=300000)
    group.add_argument("--tokens", type=int, help="Optional shared token allowance across automatic team rounds")
    group.add_argument("--token-output-reserve", type=int, help="Optional per-peer output token reserve (requires --tokens)")
    group.add_argument("--codex-model")
    group.add_argument("--antigravity-model")
    group.add_argument("--roster", help="Operator-owned JSON file: 2..6 peers with id, host and model")
    group.add_argument("--manual", action="store_true", help="Use bound MCP clients without launching hosts")
    group.add_argument("--resume", help="Existing automatic run with identical inputs")
    inspect = sub.add_parser("team-status", help="View team claims, artifacts, reviews and remaining budget")
    inspect.add_argument("--run", required=True)
    inspect.add_argument("--revision", type=int)
    missing = sub.add_parser("team-unavailable", help="Stop an opt-in roster run for a missing peer")
    missing.add_argument("--run", required=True)
    missing.add_argument("--peer", required=True)
    missing.add_argument("--reason", required=True)
    draft = sub.add_parser(
        "team-draft",
        help="Bridge a peer_reviewed team run into a draft formal task without approving or editing files",
    )
    draft.add_argument("--run", required=True, help="Peer-reviewed team run ID")
    draft.add_argument("--file", action="append", required=True, help="Allowlisted existing file path (repeatable)")
    draft.add_argument("--accept", action="append", required=True, help="Acceptance criterion (repeatable)")
    draft.add_argument("--task", action="append", help="Optional deliverable task ID filter (repeatable)")
    draft.add_argument("--title", help="Optional draft task title")
    draft.add_argument("--goal", help="Optional draft task goal override")
    draft.add_argument("--actor", default="maintainer")
    verifier = sub.add_parser("team-verifier", help="Operator-only exact-artifact verification")
    verification = verifier.add_subparsers(dest="verifier_command", required=True)
    approval = verification.add_parser("authorize", help="Approve one installed or allowlisted verifier invocation")
    approval.add_argument("--run", required=True)
    approval.add_argument("--task", required=True)
    approval.add_argument("--verifier", required=True, help="Built-in json-object or allowlisted verifier ID")
    approval.add_argument("--version", required=True, type=int, help="Exact board.work task version")
    approval.add_argument("--digest", required=True, help="Exact board.work task digest")
    approval.add_argument("--timeout", type=int, default=5, help="Deadline in seconds, 1..30")
    verification.add_parser("list", help="List built-in and operator-allowlisted local verifiers")
    for action in ("run", "revoke", "cancel", "receipt"):
        command = verification.add_parser(action)
        command.add_argument("--receipt", required=True)
    history = verification.add_parser("history", help="Read up to 50 receipts, newest first")
    history.add_argument("--run", required=True)
    history.add_argument("--before", type=int)
    p_watch = sub.add_parser("watch", help="Stream local topic notifications without model calls")
    p_watch.add_argument("--topic", required=True)
    p_watch.add_argument("--since-revision", type=int, default=0)
    p_watch.add_argument("--after-seq", type=int, default=0)
    p_watch.add_argument("--idle", type=int, default=60, help="Exit after this many quiet seconds")
    p_listen = sub.add_parser("listen", help="Opt in to sending one topic to a local model CLI")
    for name in ("authorize", "supervise", "guard", "control"):
        subcommand = sub.add_parser(name, help="Manage operator-approved local peer schedules")
        if name != "control":
            subcommand.add_argument("--plan", required=True, help="Trusted operator-owned JSON plan")
        if name != "authorize":
            subcommand.add_argument("--approval", required=True)
        if name == "control":
            subcommand.add_argument("--action", choices=("status", "pause", "resume", "revoke", "add-tokens"),
                                    default="status")
            subcommand.add_argument("--tokens", type=int, help="Additional token allowance for --action add-tokens")
        if name in ("supervise", "guard"):
            subcommand.add_argument("--idle", type=int, help="Optional idle timeout in seconds")
    p_service = sub.add_parser("service", help="Opt-in operator-managed background lifecycle for approved schedules")
    svc_sub = p_service.add_subparsers(dest="service_command", required=True)
    p_svc_install = svc_sub.add_parser("install", help="Install an opt-in background service manifest and OS unit file")
    p_svc_install.add_argument("--name", required=True, help="Service slug ([a-z][a-z0-9_-]{0,47})")
    p_svc_install.add_argument("--plan", required=True, help="Trusted operator-owned JSON plan")
    p_svc_install.add_argument("--approval", required=True, help="Active or paused schedule approval ID")
    p_svc_install.add_argument("--idle", type=int, default=None, help="Optional idle exit timeout in seconds")
    p_svc_install.add_argument("--lease", type=int, default=15, help="Worker lease seconds (5..3600)")
    p_svc_install.add_argument("--restarts", type=int, default=3, help="Guard restart cap (0..10)")
    p_svc_install.add_argument("--autostart", action="store_true", help="Opt in to writing a user-level OS autostart unit file")
    p_svc_install.add_argument("--platform", choices=("linux", "macos", "windows"), default=None)
    p_svc_install.add_argument("--unit-dir", default=None, help="Optional directory override for the opt-in autostart unit")
    p_svc_start = svc_sub.add_parser("start", help="Start an installed service in the background")
    p_svc_start.add_argument("--name", required=True)
    p_svc_run = svc_sub.add_parser("run", help="Run an installed service in the foreground (used by start/OS managers)")
    p_svc_run.add_argument("--name", required=True)
    p_svc_status = svc_sub.add_parser("status", help="Inspect one or all installed background services")
    p_svc_status.add_argument("--name", default=None)
    p_svc_stop = svc_sub.add_parser("stop", help="Stop a running background service without revoking approval")
    p_svc_stop.add_argument("--name", required=True)
    p_svc_stop.add_argument("--timeout", type=float, default=8.0)
    p_svc_restart = svc_sub.add_parser("restart", help="Stop and restart an installed background service")
    p_svc_restart.add_argument("--name", required=True)
    p_svc_restart.add_argument("--timeout", type=float, default=8.0)
    p_svc_disable = svc_sub.add_parser("disable", help="Disable opt-in autostart while keeping the service record")
    p_svc_disable.add_argument("--name", required=True)
    p_svc_remove = svc_sub.add_parser("remove", help="Stop and remove an installed service and its autostart unit")
    p_svc_remove.add_argument("--name", required=True)
    p_svc_remove.add_argument("--revoke", action="store_true", help="Also irreversibly revoke the bound schedule approval")
    p_svc_remove.add_argument("--timeout", type=float, default=8.0)
    p_usage = sub.add_parser("usage", help="Inspect per-peer and task-level token usage and budget status")
    p_usage.add_argument("--topic", help="Optional topic filter")
    p_usage.add_argument("--approval", help="Optional schedule approval ID")
    p_usage.add_argument("--run", help="Optional team run ID")
    p_listen.add_argument("--context", choices=("head", "task", "shared"), default="head")
    p_listen.add_argument("--topic", required=True)
    p_listen.add_argument("--host", choices=("codex", "antigravity"), required=True)
    p_listen.add_argument("--model", required=True)
    p_listen.add_argument("--brief", required=True, help="Fixed operator instructions, never read from the task")
    p_listen.add_argument("--limit", type=int, default=1, help="Maximum dispatch attempts, stop on error")
    p_listen.add_argument("--idle", type=int, default=60, help="Seconds to wait between notifications")
    p_listen.add_argument("--follow-up", action="store_true", help="Also review first-hop replies once")
    add_serve(sub)

    p_init = sub.add_parser("init", help="Initialize a starter PROJECT_CONTEXT.md and storage directories")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing PROJECT_CONTEXT.md")

    setup = sub.add_parser("setup", help="Print a ready-to-paste client configuration using this installation")
    clients = ("claude-code", "cursor", "codex", "opencode", "gemini-cli")
    setup_clients = (*clients, "opencode-v1", "opencode-v2", "workbuddy", "antigravity", "deepseek")
    setup.add_argument("client_format", metavar="CLIENT", choices=setup_clients, help=", ".join(setup_clients))
    setup.add_argument("--opencode-legacy", action="store_true",
                       help="OpenCode 2 only: skip protocol probing for a classic MCP server (SDK 1.x)")
    setup.set_defaults(installed=True, codex_batch=False, profile=None, archive_task=None,
                       instance=None, isolated_instance=False)
    idle_option(setup)
    setup.add_argument("--install", action="store_true",
                       help="Verify project and identity over stdio, then merge one local client entry")
    setup.add_argument("--sync-memory", action="append", default=[], metavar="SOURCE",
                       help="Opt in one project memory file or directory per flag")
    setup.add_argument("--check", action="store_true", help="Test disposable stdio connections before printing")
    setup.add_argument("--agent", help="Distinct identity for this connection (defaults to client name)")

    p_config = sub.add_parser(
        "config",
        help="Print ready-to-paste MCP configuration (global one-time config by default; pass --project to pin)",
    )
    p_config.add_argument(
        "--installed", action="store_true",
        help="Use the current Python installation instead of downloading via uvx",
    )
    p_config.add_argument(
        "--codex-batch", action="store_true",
        help="Opt in to unattended Codex status, handoff and draft tools only (generates TOML)",
    )
    p_config.add_argument("--agent", help="Agent identifier (defaults to the client format; generic keeps claude-code)")
    connection_options(p_config)
    p_config.add_argument(
        "--format",
        dest="client_format",
        choices=[*clients, "opencode-v1", "opencode-v2", "generic"],
        default="claude-code",
        help="Client configuration format (opencode/opencode-v1 for V1, opencode-v2 for V2)",
    )

    sub.add_parser("status", help="List active handoff threads and formal tasks for the bound project")

    p_direct = sub.add_parser("direct", help="Set a Quick Mode goal, exact files and acceptance once")
    p_direct.add_argument("topic")
    p_direct.add_argument("--goal", required=True)
    p_direct.add_argument("--file", action="append", required=True)
    p_direct.add_argument("--accept", action="append", required=True)
    p_direct.add_argument("--revision", type=int, default=0, help="Current direction revision for replacement")
    p_direct.add_argument("--actor", default="maintainer")

    p_direction = sub.add_parser("direction", help="Inspect a Quick Mode direction, plan or decision history")
    p_direction.add_argument("topic")
    view = p_direction.add_mutually_exclusive_group()
    view.add_argument("--plan", action="append", help="Check a proposed file path without writing (repeatable)")
    view.add_argument("--history", action="store_true")
    p_direction.add_argument("--before", type=int)

    p_decide = sub.add_parser("decide", help="Resolve one specific Quick Mode proposal as operator")
    p_decide.add_argument("topic")
    p_decide.add_argument("verdict", choices=["accepted", "declined"])
    p_decide.add_argument("--revision", type=int, required=True, help="Pending direction revision")
    p_decide.add_argument("--reason", required=True)
    p_decide.add_argument("--actor", default="maintainer")

    p_approve = sub.add_parser(
        "approve",
        help="Approve drafted strict tasks (and candidate memories) interactively or by --task ID",
    )
    p_approve.add_argument("--task", default=None, help="Approve a specific draft task ID non-interactively")
    p_approve.add_argument("--actor", default="maintainer")
    p_approve.add_argument("-y", "--yes", action="store_true", help="Approve all pending drafts and candidates without prompting")

    p_enqueue = sub.add_parser("enqueue", help="Directly enqueue a strict task with allowlisted files and acceptance criteria")
    p_enqueue.add_argument("--spec", default=None, help="Path to UTF-8 JSON task spec file")
    p_enqueue.add_argument("--title", default=None, help="Task title (when not using --spec)")
    p_enqueue.add_argument("--goal", default=None, help="Task goal (when not using --spec)")
    p_enqueue.add_argument("--file", dest="files", action="append", help="Allowlisted project-relative file (repeatable)")
    p_enqueue.add_argument("--accept", dest="acceptance", action="append", help="Acceptance condition (repeatable)")
    p_enqueue.add_argument("--request-id", default=None, help="Optional idempotency key")

    p_claim = sub.add_parser("claim", help="Atomically claim a queued task")
    p_claim.add_argument("--task", required=True)
    p_claim.add_argument("--worker", required=True)

    p_submit = sub.add_parser("submit", help="Submit a claimed task with fresh file evidence hashes")
    p_submit.add_argument("--task", required=True)
    p_submit.add_argument("--claim", required=True)
    p_submit.add_argument("--summary", required=True)

    p_review = sub.add_parser(
        "review",
        help="Independently accept or block submitted tasks (interactive if --task is omitted)",
    )
    p_review.add_argument("--task", default=None, help="Specific task ID to review non-interactively")
    p_review.add_argument("--verdict", choices=["accepted", "blocked"], default=None)
    p_review.add_argument("--evidence", default=None)
    p_review.add_argument("-y", "--yes", action="store_true", help="Accept passing tasks. Print JSON and exit 3 if any are skipped")

    p_recover = sub.add_parser("recover", help="Requeue or cancel a running/blocked task")
    p_recover.add_argument("--task", required=True)
    p_recover.add_argument("--action", choices=["requeue", "cancel"], default="requeue")
    p_recover.add_argument("--reason", required=True)

    sub.add_parser("handoff", help="Export a deterministic, SHA-256 verifiable project handoff snapshot")

    save = sub.add_parser("checkpoint", help="Append a structured handoff from a JSON object on stdin")
    save.add_argument("topic", nargs="?", default="default")
    save.add_argument("--revision", type=int, default=0, help="Current revision, zero for new topics")
    save.add_argument("--agent", default="cli")

    resume = sub.add_parser("resume", help="Recheck a topic or the latest handoff without claiming work")
    resume.add_argument("topic", nargs="?")
    selector = resume.add_mutually_exclusive_group()
    selector.add_argument("--at", type=int, help="Inspect a saved revision without restoring files")
    selector.add_argument("--history", action="store_true", help="List up to 50 recent revisions")
    resume.add_argument("--before", type=int, help="Only list revisions below this number")
    resume.add_argument("--markdown", action="store_true", help="Print a readable report instead of JSON")

    p_mem = sub.add_parser("memory", help="Inspect, import, approve, or pin project flowing memory")
    mem_sub = p_mem.add_subparsers(dest="memory_command", required=True)

    mem_sub.add_parser("discover", help="Discover memory/instruction files from Claude, Codex, OpenCode, Cursor, etc.")
    mem_sub.add_parser("report", help="Local counts and possible conflicts, without memory bodies")
    export = mem_sub.add_parser("export", help="Copy one active project entry to a local pool")
    export.add_argument("entry_id")
    restore = mem_sub.add_parser("reuse", help="Propose selected pool files for local review")
    restore.add_argument("paths", nargs="+")
    for action in (export, restore):
        action.add_argument("--pool", choices=["local", "parent", "public"], required=True)

    collect = mem_sub.add_parser("sync", help="Import changed project sources as review candidates")
    collect.add_argument("sources", nargs="+")
    p_mem_import = mem_sub.add_parser("import", help="Import discovered agent memory files as candidates")
    p_mem_import.add_argument("paths", nargs="*", help="Discovered paths to import (omit with --all to import all)")
    p_mem_import.add_argument("--all", action="store_true", help="Import all discovered project sources")

    p_mem_list = mem_sub.add_parser("list", help="Query project memory entries")
    p_mem_list.add_argument("--stage", default=None, help="Filter by stage (candidate, active, rejected, etc.)")
    p_mem_list.add_argument("--query", default="", help="Full-text search query")
    p_mem_list.add_argument("--limit", type=int, default=20)

    p_mem_approve = mem_sub.add_parser("approve", help="Approve (confirm) a candidate memory entry into active stage")
    p_mem_approve.add_argument("entry_id")
    p_mem_approve.add_argument("--actor", default="maintainer")

    p_mem_reject = mem_sub.add_parser("reject", help="Reject a candidate memory entry")
    p_mem_reject.add_argument("entry_id")
    p_mem_reject.add_argument("--reason", default="rejected by maintainer")
    p_mem_reject.add_argument("--actor", default="maintainer")

    replace = mem_sub.add_parser("supersede", help="Retire an active entry in favor of another reviewed version")
    replace.add_argument("old_id")
    replace.add_argument("new_id")
    replace.add_argument("--old-seq", type=int, required=True, help="Old seq from memory list --stage active")
    replace.add_argument("--new-seq", type=int, required=True, help="Replacement seq from the same review")
    replace.add_argument("--actor", default="maintainer")

    p_mem_pin = mem_sub.add_parser("pin", help="Pin an active memory entry so it appears in project_brief")
    p_mem_pin.add_argument("entry_id")
    p_mem_pin.add_argument("--actor", default="maintainer")

    p_mem_unpin = mem_sub.add_parser("unpin", help="Unpin a pinned memory entry")
    p_mem_unpin.add_argument("entry_id")
    p_mem_unpin.add_argument("--actor", default="maintainer")

    return parser


def serve(*args, **kwargs):
    """Keep the CLI entry point available without loading the SDK for local commands."""
    if kwargs.get("sync_memory") and sys.stdin is not sys.__stdin__:
        raise ValueError("memory sync requires native stdio")
    if kwargs.get("sync_memory") or (kwargs.get("profile") is None and __package__ + ".server" not in sys.modules and sys.stdin is sys.__stdin__):
        from .idle import serve as start_server
    else:
        kwargs.pop("idle_seconds", None)
        from .server import serve as start_server
    return start_server(*args, **kwargs)


def mcp_main() -> int:
    """Package launchers may omit the serve subcommand. The hl alias still requires a command."""
    return main(sys.argv[1:] or ["serve"])


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "serve" and args.isolated_instance and not args.agent:
        parser.error("--isolated-instance requires --agent")
    try:
        if args.command == "recovery":
            from .recovery import control
            return control(args.project, args.action, args.topic)
        if args.command == "code":
            if args.retry_preflight and not args.auto_resume:
                raise ValueError("--retry-preflight requires --auto-resume")
            from .coding import command
            return command(args)
        if args.command in ("clients", "run"):
            from . import instant
            return instant.command(args)

        if args.command == "board" and args.demo:
            from .board import launch
            return launch(None, open_browser=not args.no_open)

        if args.command == "doctor":
            from .doctor import diagnose

            report = diagnose(args.project, args.exchange_dir, args.memory_dir)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["ok"] else 1

        if args.command in ("config", "setup"):
            pinned_project = (
                Path(args.project).expanduser().resolve()
                if args.project is not None and str(args.project).strip() not in ("", "auto")
                else None
            )
            if args.codex_batch and args.client_format != "codex":
                raise ConnectorError("--codex-batch requires --format codex")
            fmt = args.client_format
            if args.command == "setup" and fmt == "opencode":
                fmt = "opencode-v2"
            legacy = getattr(args, "opencode_legacy", False)
            if legacy and fmt != "opencode-v2":
                raise ConnectorError("--opencode-legacy requires setup opencode or opencode-v2")
            default_agent = {"generic": "claude-code", "opencode-v1": "opencode", "opencode-v2": "opencode"}.get(fmt, fmt)
            sources = getattr(args, "sync_memory", None) or []
            install_args = [] if getattr(args, "install", False) else None
            if sources or install_args is not None:
                from .paths import bound_project
                pinned_project = bound_project(args.project)
            if sources:
                from .collect import selections
                sources = selections(sources)
            snippet = _config_snippet(
                pinned_project,
                args.agent or default_agent,
                fmt,
                exchange_dir=args.exchange_dir,
                memory_dir=args.memory_dir,
                home=args.home,
                installed=args.installed,
                codex_batch=args.codex_batch,
                instance=args.instance,
                isolated_instance=args.isolated_instance,
                profile=args.profile,
                archive_task=args.archive_task,
                idle_seconds=getattr(args, "idle_seconds", None),
                sources=sources, install_args=install_args,
            )
            if legacy:
                snippet["mcp"]["servers"]["handoff-ledger"]["protocol"] = "legacy"
            if args.command == "setup" and args.check:
                from .doctor import diagnose
                if not diagnose(args.project, args.exchange_dir, args.memory_dir)["ok"]:
                    print("Preflight failed. Run hl doctor for details.", file=sys.stderr)
                    return 1
            if install_args is not None:
                from .connect_project import install
                snippet = install(pinned_project, fmt, snippet, install_args, args.agent or default_agent)
            if isinstance(snippet, str):
                print(snippet, end="")
            else:
                print(json.dumps(snippet, ensure_ascii=False, indent=2))
            return 0

        if args.command == "service":
            from . import service

            if args.service_command == "install":
                exchange = Exchange(
                    args.project,
                    exchange_dir=args.exchange_dir,
                    memory_dir=args.memory_dir,
                )
                result = service.install(
                    exchange,
                    name=args.name,
                    plan_path=args.plan,
                    approval=args.approval,
                    home=args.home,
                    idle=args.idle,
                    lease=args.lease,
                    restarts=args.restarts,
                    autostart=args.autostart,
                    platform=args.platform,
                    unit_dir=args.unit_dir,
                )
            elif args.service_command == "start":
                result = service.start(args.name, home=args.home)
            elif args.service_command == "run":
                result = service.run_service(args.name, home=args.home)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                return int(bool(result.get("errors") or any(result["jobs"].get(k) for k in
                            ("uncertain", "blocked", "budget", "conflict"))))
            elif args.service_command == "status":
                result = (
                    service.status(args.name, home=args.home)
                    if args.name
                    else {"services": service.list_services(home=args.home)}
                )
            elif args.service_command == "stop":
                result = service.stop(args.name, home=args.home, timeout=args.timeout)
            elif args.service_command == "restart":
                result = service.restart(args.name, home=args.home, timeout=args.timeout)
            elif args.service_command == "disable":
                result = service.disable(args.name, home=args.home)
            elif args.service_command == "remove":
                result = service.remove(
                    args.name,
                    home=args.home,
                    revoke=args.revoke,
                    timeout=args.timeout,
                )
            else:
                raise ConnectorError("unknown service subcommand")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        exchange = Exchange(
            args.project,
            exchange_dir=args.exchange_dir,
            memory_dir=args.memory_dir,
        )
        if args.command == "board":
            from .board import launch
            return launch(exchange, open_browser=not args.no_open, memory=args.memory)
        if args.command == "go":
            from .quick import guide
            print(guide(exchange, args.goal, args.topic, DEFAULT_TEAM_MODELS), flush=True)
            if args.board:
                from .board import launch
                return launch(exchange, open_browser=True)
            return 0
        if args.command == "offline":
            from .offline_exchange import run
            run(exchange, args, sys.stdin, sys.stdout)
            return 0
        if args.command == "serve":
            return run_server(args, exchange, serve)

        if args.command == "init":
            brief_path = exchange.project / "PROJECT_CONTEXT.md"
            created = False
            if args.force or not brief_path.exists():
                brief_path.write_text(STARTER_PROJECT_CONTEXT, encoding="utf-8", newline="\n")
                created = True
            mf = MemoryFlow(str(exchange.project), memory_dir=exchange.memory_dir_name)
            result = {
                "project": str(exchange.project),
                "exchange_dir": str(exchange.directory),
                "memory_dir": str(mf.root),
                "brief_path": str(brief_path),
                "brief_created": created,
            }
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "team-verifier":
            from . import artifact_verifier
            action = args.verifier_command
            if action == "authorize":
                result = artifact_verifier.authorize(
                    exchange, args.run, args.task, args.verifier, args.version, args.digest,
                    timeout=args.timeout, home=args.home)
            elif action == "list":
                result = artifact_verifier.list_verifiers(exchange, home=args.home)
            elif action == "run":
                result = artifact_verifier.run(exchange, args.receipt, home=args.home)
            elif action in ("revoke", "cancel"):
                result = artifact_verifier.control(exchange, args.receipt, action)
            elif action == "receipt":
                result = artifact_verifier.read(exchange, args.receipt)
            else:
                result = artifact_verifier.history(exchange, args.run, before=args.before)
            print(json.dumps(result, ensure_ascii=False))
            return 3 if action == "run" and result["status"] != "verified" else 0

        if args.command in ("team", "team-status", "team-unavailable", "team-draft"):
            from . import team
            if args.command == "team-draft":
                print(
                    json.dumps(
                        team.draft_task(
                            exchange,
                            args.run,
                            args.file,
                            args.accept,
                            title=args.title,
                            goal=args.goal,
                            tasks=args.task,
                            actor=args.actor,
                        ),
                        ensure_ascii=False,
                    )
                )
                return 0
            if args.command == "team-unavailable":
                print(json.dumps(team.unavailable(exchange, args.run, args.peer, args.reason), ensure_ascii=False))
                return 0
            if args.command == "team-status":
                print(json.dumps(team.read(exchange, args.run, revision=args.revision), ensure_ascii=False))
                return 0
            roster = None
            if args.roster is not None:
                if args.codex_model is not None or args.antigravity_model is not None:
                    raise ValueError("--roster cannot be combined with legacy model flags")
                roster = team.roster_config(json.loads(Path(args.roster).read_text(encoding="utf-8-sig")))
            models = None if roster else dict(
                codex=DEFAULT_TEAM_MODELS["codex"] if args.codex_model is None else args.codex_model,
                antigravity=DEFAULT_TEAM_MODELS["antigravity"] if args.antigravity_model is None else args.antigravity_model)
            if args.manual and args.resume:
                raise ValueError("manual teams continue via MCP")
            inputs = (args.goal, args.calls, args.chars, models)
            token_kwargs = dict(
                tokens=args.tokens,
                token_output_reserve=args.token_output_reserve,
            )
            ident = args.resume or team.create(
                exchange, *inputs, manual=args.manual, roster=roster, **token_kwargs
            )
            def report(item):
                print(json.dumps(item, ensure_ascii=False), flush=True)
            report(dict(run=ident))
            if args.manual:
                return 0
            result = team.run(
                exchange, ident, *inputs, roster=roster, emit=report, **token_kwargs
            )
            report(result)
            return 0 if result["board"]["phase"] == "peer_reviewed" else 3

        if args.command == "watch":
            from .peers import watch

            for item in watch(exchange, args.topic, args.since_revision, args.after_seq, args.idle):
                print(json.dumps(item, ensure_ascii=False), flush=True)
            return 0

        if args.command in ("authorize", "control", "supervise", "guard", "listen"):
            from . import schedules

            def emit(item):
                print(json.dumps(item, ensure_ascii=False), flush=True)

            if args.command == "control":
                emit(schedules.control(exchange, args.approval, args.action, add_tokens=args.tokens))
                return 0
            transient = args.command == "listen"
            if transient:
                plan = dict(calls=args.limit, chars=12000000, ttl=604800, parallel=1, routes=[
                    dict(topic=args.topic, host=args.host, model=args.model, brief=args.brief,
                         limit=args.limit, follow_up=args.follow_up, context=args.context)])
            else:
                with open(args.plan, encoding="utf-8-sig") as stream:
                    content = stream.read(256001)
                    if len(content) > 256000:
                        raise ValueError("plan too large")
                    plan = json.loads(content)
            if args.command == "authorize":
                emit(dict(approval=schedules.authorize(exchange, plan)))
                return 0
            ident = schedules.authorize(exchange, plan, transient=True) if transient else args.approval
            try:
                if args.command == "guard":
                    result = schedules.guard(exchange, plan, ident, idle=args.idle)
                else:
                    result = schedules.supervise(exchange, plan, ident, idle=args.idle, emit=emit)
                emit(result)
                return int(bool(result["errors"] or any(result["jobs"].get(k) for k in
                            ("uncertain", "blocked", "budget", "conflict"))))
            finally:
                if transient:
                    schedules.control(exchange, ident, "revoke")
        if args.command == "usage":
            from . import token_budget

            print(json.dumps(
                token_budget.report(exchange, topic=args.topic, approval=args.approval, run=args.run),
                ensure_ascii=False, indent=2,
            ))
            return 0
        if args.command == "discover":
            from . import hosts, peers

            result = dict(hosts=[hosts.catalog(exchange.project, name)
                                 for name in ("codex", "antigravity")],
                          **peers.presence(exchange))
        elif args.command == "status":
            result = dict(
                project=str(exchange.project),
                handoffs=exchange.list_handoffs(),
                tasks=exchange.list_tasks(),
                directions=exchange.direction_topics(),
            )
        elif args.command == "direct":
            result = exchange.set_direction(args.topic, args.goal, args.file, args.accept,
                                            revision=args.revision, actor=args.actor)
        elif args.command == "direction":
            if args.history:
                result = exchange.direction_history(args.topic, args.before)
            else:
                if args.before is not None:
                    raise ConnectorError("--before requires --history")
                note = exchange.task_handoff(args.topic, planned_files=args.plan)
                if not note.get("direction"):
                    raise ConnectorError("no Quick Mode direction for this topic")
                result = dict(task_id=args.topic, **note["direction"])
                if args.plan:
                    result["plan"] = note["plan"]
        elif args.command == "decide":
            result = exchange.decide_direction(args.topic, args.revision, args.verdict,
                                               args.reason, args.actor)
        elif args.command == "approve":
            mf = MemoryFlow(str(exchange.project), memory_dir=exchange.memory_dir_name)
            if args.task:
                _preview_approval(exchange, exchange.get(args.task))
                result = exchange.approve_task(args.task, actor=args.actor)
            else:
                result = _interactive_approve(exchange, mf, actor=args.actor, auto_yes=args.yes)
        elif args.command == "enqueue":
            if args.spec:
                with open(args.spec, encoding="utf-8-sig") as source:
                    payload = json.load(source)
                result = exchange.enqueue(**payload)
            else:
                if not args.title or not args.goal or not args.files or not args.acceptance:
                    raise ConnectorError(
                        "provide either --spec or all of --title, --goal, --file, and --accept"
                    )
                result = exchange.enqueue(
                    title=args.title,
                    goal=args.goal,
                    files=args.files,
                    acceptance=args.acceptance,
                    request_id=args.request_id,
                )
        elif args.command == "claim":
            result = exchange.claim(args.task, args.worker)
        elif args.command == "submit":
            result = exchange.submit(args.task, args.claim, args.summary)
        elif args.command == "review":
            if args.task:
                if not args.verdict or not args.evidence:
                    raise ConnectorError("--verdict and --evidence are required when --task is given")
                _show_team_provenance(exchange, exchange.get(args.task))
                result = exchange.review(args.task, args.verdict, args.evidence)
            else:
                result = _interactive_review(exchange, auto_yes=args.yes)
        elif args.command == "recover":
            result = exchange.recover(args.task, args.reason, action=args.action)
        elif args.command == "checkpoint":
            raw = sys.stdin.read(128001)
            if len(raw) > 128000:
                raise ConnectorError("checkpoint JSON exceeds 128000 characters")
            data = json.loads(raw)
            keys = {"summary", "files", "progress", "checks", "expected_fingerprint",
                    "direction_revision", "proposal", "memory_refs", "append", "restore_revision"}
            if not isinstance(data, dict) or set(data) - keys or (
                    not isinstance(data.get("summary"), str) and data.get("restore_revision") is None):
                raise ConnectorError("expected checkpoint summary and known optional fields")
            result = exchange.task_handoff(args.topic, revision=args.revision, author=args.agent, **data)
        elif args.command == "resume":
            topic = args.topic
            if topic is None:
                topics = exchange.list_handoffs(limit=1)
                if not topics:
                    raise ConnectorError("no handoffs yet; save a checkpoint first")
                topic = topics[0]["task_id"]
            if args.history:
                if args.markdown:
                    raise ConnectorError("select one revision for Markdown")
                result = exchange.handoff_history(topic, before=args.before)
            else:
                if args.before is not None:
                    raise ConnectorError("--before requires --history")
                result = exchange.task_handoff(topic, at_revision=args.at)
                if not result["revision"]:
                    raise ConnectorError("no handoff for this topic")
                stalled = exchange.handoff_stall_count(topic, up_to=result["revision"])
                result["stall_count"] = stalled
                if not result.get("historical") and stalled >= checkpoints.STALL_WARNING_THRESHOLD:
                    result["warnings"] = ["stalled_handoff_loop"]
                    result["next_action"] = (
                        "Pause and ask the operator to re-scope before writing another handoff."
                    )
                if args.markdown:
                    print(checkpoints.markdown(result), end="")
                    if result.get("direction"):
                        print("\n## Operator direction (snapshot only for historical reads)\n")
                        data = json.dumps(result["direction"], ensure_ascii=False, indent=2)
                        for line in data.splitlines():
                            print("    " + line)
                    return 0
        elif args.command == "handoff":
            result = exchange.handoff_snapshot()
        elif args.command == "memory":
            mf = MemoryFlow(str(exchange.project), memory_dir=exchange.memory_dir_name)
            if args.memory_command == "report":
                result = memory_report(mf, exchange)
            elif args.memory_command in ("export", "reuse"):
                pool = pool_directories(exchange.project, home=args.home)[args.pool]
                if args.memory_command == "export":
                    row = next((r for r in active_rows(mf) if r["id"] == args.entry_id), None)
                    if row is None:
                        raise MemoryFlowError("export requires active project memory")
                    result = export_to_pool(row, pool, "entries", exclusive=True)
                else:
                    result = import_to_project(pool, args.paths, source_scope=args.pool,
                                               memory_flow=mf, as_candidate=True)
            elif args.memory_command == "sync":
                from .collect import sync
                result = sync(mf, args.sources)
                if result["errors"]:
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    return 1
            elif args.memory_command == "discover":
                result = {"project": str(exchange.project), "sources": discover(exchange.project)}
            elif args.memory_command == "import":
                selected = (
                    [s["path"] for s in discover(exchange.project)]
                    if args.all
                    else list(args.paths)
                )
                result = import_selected(mf, selected)
            elif args.memory_command == "list":
                result = mf.query(stage=args.stage, q=args.query, limit=args.limit)
            elif args.memory_command == "approve":
                result = _approve_memory_entry(mf, args.entry_id, actor=args.actor)
            elif args.memory_command == "supersede":
                old = mf.get_entry(args.old_id)
                if old is None:
                    raise MemoryFlowError(f"unknown entry_id: {args.old_id}")
                authorization = (mf.temporary_grant(f"supersede:{args.old_id}")
                                 if old["kind"] in ("decision", "agreement") else nullcontext())
                with authorization as grant:
                    event = mf.append_event(
                        args.actor, "supersede", old["kind"],
                        dict(superseded_by=args.new_id, old_seq=args.old_seq, new_seq=args.new_seq),
                        entry_id=args.old_id, grant_token=grant,
                    )
                result = dict(entry_id=args.old_id, superseded_by=args.new_id,
                              stage="superseded", seq=event["seq"])
            elif args.memory_command == "reject":
                entry = mf.get_entry(args.entry_id)
                if entry is None:
                    raise MemoryFlowError(f"unknown entry_id: {args.entry_id}")
                result = mf.append_event(
                    actor=args.actor,
                    event_type="reject",
                    kind=entry["kind"],
                    payload={"reason": args.reason},
                    entry_id=args.entry_id,
                )
            elif args.memory_command == "pin":
                entry = mf.get_entry(args.entry_id)
                if entry is None:
                    raise MemoryFlowError(f"unknown entry_id: {args.entry_id}")
                result = mf.append_event(
                    actor=args.actor,
                    event_type="pin",
                    kind=entry["kind"],
                    payload={},
                    entry_id=args.entry_id,
                )
            elif args.memory_command == "unpin":
                entry = mf.get_entry(args.entry_id)
                if entry is None:
                    raise MemoryFlowError(f"unknown entry_id: {args.entry_id}")
                result = mf.append_event(
                    actor=args.actor,
                    event_type="unpin",
                    kind=entry["kind"],
                    payload={},
                    entry_id=args.entry_id,
                )
            else:
                raise ConnectorError("unknown memory subcommand")
        else:
            raise ConnectorError("unknown command")

        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == "review" and args.yes and not args.task and result["skipped"]:
            return 3
        return 0
    except (ValueError, OSError, sqlite3.Error, EvidenceError, MemoryFlowError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(mcp_main())
