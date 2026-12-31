"""Minimal stdio launcher. The worker still validates and opens the complete exchange."""
from __future__ import annotations

import argparse
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from .paths import bound_project, resolve_exchange_dir, resolve_memory_dir


def base_parser():
    parser = argparse.ArgumentParser(
        prog="handoff-ledger-mcp",
        description=(
            "Cross-agent MCP server (also available via short alias `hl`) for auto-verified "
            "Quick Mode handoffs and opt-in Strict Mode SHA-256 task ledgers. "
            "Running handoff-ledger-mcp without arguments starts the stdio server."
        ),
    )
    parser.add_argument(
        "--project",
        default=None,
        help="Pin to a specific project directory (omit to auto-detect nearest Git root from cwd)",
    )
    parser.add_argument(
        "--exchange-dir",
        default=None,
        help="Project-relative task exchange directory (default: .handoff-ledger)",
    )
    parser.add_argument(
        "--memory-dir",
        default=None,
        help="Project-relative flowing memory directory (default: .handoff-ledger/memory)",
    )
    parser.add_argument(
        "--home",
        default=None,
        help="User-level home directory for private notes and shared pools (default: ~/.handoff-ledger)",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    return parser, sub


def idle_option(command):
    def duration(text):
        seconds = int(text)
        if not 15 <= seconds <= 900:
            raise argparse.ArgumentTypeError("choose 15 to 900 seconds")
        return seconds
    command.add_argument("--idle-seconds", type=duration, metavar="N",
                         help="Release an idle stdio worker after N seconds (15-900, default 60)")


def add_serve(sub):
    p_serve = sub.add_parser("serve", help="Run the stdio MCP server for an AI coding client")
    p_serve.add_argument(
        "--agent",
        default=None,
        help="Client identifier (e.g. claude-code, codex, opencode, gemini-cli) for private notes and attribution",
    )
    p_serve.add_argument("--team-peer", help="Frozen roster peer ID; requires a supported --agent, no instance")

    p_serve.add_argument("--sync-memory", action="append", default=[], metavar="SOURCE",
                         help="Collect changed project notes on connect and once per minute")
    idle_option(p_serve)
    connection_options(p_serve)


def connection_options(command):
    # Parse existing deployments without presenting a mode picker.
    command.add_argument("--profile", choices=("full", "handoff", "observe", "auto", "batch"),
                         help=argparse.SUPPRESS)
    identity = command.add_mutually_exclusive_group()
    identity.add_argument("--instance", help="Stable per-agent role for private notes and independent feed cursors")
    identity.add_argument("--isolated-instance", action="store_true",
                          help="One worker per stdio process, with temporary private notes and context")
    command.add_argument("--archive-task", help="Restrict the five context archive tools to one task")


def run_server(args, exchange, serve):
    if args.team_peer is not None and (args.isolated_instance or args.instance):
        raise ValueError("team-peer does not use instance partitions")
    options = {"profile": args.profile} if args.profile is not None else {}
    if getattr(args, "sync_memory", None):
        if (args.profile is not None or args.isolated_instance or args.team_peer
                or args.instance or args.archive_task or not args.agent
                or not args.project or str(args.project).strip() in ("", "auto")):
            raise ValueError("--sync-memory requires an explicit project, named agent and default stdio")
        from .collect import selections
        options["sync_memory"] = selections(args.sync_memory)
    if args.idle_seconds is not None:
        if args.profile is not None:
            raise ValueError("--idle-seconds requires the default stdio profile")
        options["idle_seconds"] = args.idle_seconds
    if args.isolated_instance:
        with TemporaryDirectory(prefix="ledger-worker-") as private_home:
            serve(exchange, client=args.agent, home=args.home, **options,
                  instance="worker-" + uuid4().hex, archive_task=args.archive_task,
                  private_home=private_home)
    else:
        serve(exchange, client=args.agent, home=args.home, **options,
              instance=args.instance, archive_task=args.archive_task, team_peer=args.team_peer)
    return 0


class Project:
    """Pin paths now. Open the database only in the worker or for an idle watch."""

    def __init__(self, args):
        self.project = bound_project(args.project)
        self.exchange_dir_name = resolve_exchange_dir(args.exchange_dir)
        self.memory_dir_name = resolve_memory_dir(args.memory_dir)

    def for_watch(self):
        from .exchange import Exchange
        return Exchange(self.project, exchange_dir=self.exchange_dir_name, memory_dir=self.memory_dir_name)


def _is_serve(argv):
    # Leave abbreviations and nonstandard command lines to the full parser.
    index = 0
    while index < len(argv):
        flag, eq, _ = argv[index].partition("=")
        if flag not in ("--project", "--exchange-dir", "--memory-dir", "--home"):
            return argv[index] == "serve"
        index += 1 if eq else 2
    return False


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if _is_serve(argv) and sys.stdin is sys.__stdin__:
        parser, sub = base_parser()
        add_serve(sub)
        args = parser.parse_args(argv)
        if args.profile is None:
            if args.isolated_instance and not args.agent:
                parser.error("--isolated-instance requires --agent")
            from .idle import serve
            try:
                return run_server(args, Project(args), serve)
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
    from .cli import main as command
    return command(argv)


def mcp_main():
    return main(sys.argv[1:] or ["serve"])
