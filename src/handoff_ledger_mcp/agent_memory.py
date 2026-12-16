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


def client_store(
    project: str | Path,
    client: str,
    *,
    home: str | Path | None = None,
) -> MemoryFlow:
    """Open or create the private flowing-memory store for (project, client)."""
    if not _CLIENT_PATTERN.fullmatch(client or ""):
        raise ValueError(
            "agent name must start with a lowercase letter and contain only [a-z0-9_-] (max 48 chars)"
        )
    canonical = os.path.normcase(str(_validated_project(project)))
    project_key = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    directory = resolve_home(home) / "agent-memory" / project_key / client
    _unlinked(directory)
    directory.mkdir(parents=True, exist_ok=True)
    return MemoryFlow(directory, memory_dir="memory")
