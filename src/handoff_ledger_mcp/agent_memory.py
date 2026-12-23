"""Project- and client-bound private memory partitions and shared pool lookups."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re

from .memory_flow import MemoryFlow, _unlinked, _validated_project
from .paths import resolve_home

_CLIENT_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,47}")


def pool_directories(project: Path, *, home: str | Path | None = None) -> dict[str, Path]:
    """Return the public, parent-family, and project-local sanitized pool directories."""
    base = resolve_home(home)
    return {
        "public": base / "pools" / "public",
        "parent": project.parent / ".handoff-ledger-family" / project.name,
        "local": project / ".handoff-ledger-pool",
    }


def binding(client, instance=None, archive_task=None):
    """Validate launch options before using them as identifiers or directory names."""
    if client is not None and not _CLIENT_PATTERN.fullmatch(client):
        raise ValueError("invalid agent name")
    if instance is not None and (not client or not _CLIENT_PATTERN.fullmatch(instance)):
        raise ValueError("instance requires an agent and a lowercase identifier (1-48 chars)")
    if archive_task is not None and (not archive_task.strip() or len(archive_task) > 128
                                     or archive_task != archive_task.strip()):
        raise ValueError("invalid archive task")
    return f"{client}:{instance}" if instance else client


def client_store(
    project: str | Path,
    client: str,
    *,
    home: str | Path | None = None,
    instance: str | None = None,
) -> MemoryFlow:
    """Open or create the private flowing-memory store for (project, client)."""
    if not _CLIENT_PATTERN.fullmatch(client or ""):
        raise ValueError(
            "agent name must start with a lowercase letter and contain only [a-z0-9_-] (max 48 chars)"
        )
    canonical = os.path.normcase(str(_validated_project(project)))
    project_key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    identity = binding(client, instance)
    directory = resolve_home(home) / "agent-memory" / project_key / client
    if instance:
        # A separate namespace keeps legacy clients and Windows device names out.
        directory = resolve_home(home) / "agent-instances" / project_key / hashlib.sha256(identity.encode()).hexdigest()
    _unlinked(directory)
    directory.mkdir(parents=True, exist_ok=True)
    return MemoryFlow(directory, memory_dir="memory")
