"""Configurable storage paths and cross-platform link checks for handoff-ledger-mcp."""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath

DEFAULT_EXCHANGE_DIR = ".handoff-ledger"
DEFAULT_MEMORY_DIR = ".handoff-ledger/memory"


def is_link(path: Path) -> bool:
    """Return True if *path* is a symlink or Windows NTFS junction (Python 3.10+ safe)."""
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def resolve_home(home: str | Path | None = None) -> Path:
    """Return the user-level home directory for private notes and shared pools."""
    raw = home or os.environ.get("HANDOFF_LEDGER_HOME")
    if raw:
        return Path(raw).expanduser().absolute()
    return Path.home() / ".handoff-ledger"


def resolve_exchange_dir(exchange_dir: str | None = None) -> str:
    """Return the project-relative exchange directory name."""
    raw = (exchange_dir or os.environ.get("HANDOFF_LEDGER_EXCHANGE_DIR") or DEFAULT_EXCHANGE_DIR).strip()
    if not raw:
        return DEFAULT_EXCHANGE_DIR
    return raw


def resolve_memory_dir(memory_dir: str | None = None) -> str:
    """Return the project-relative memory directory name."""
    raw = (memory_dir or os.environ.get("HANDOFF_LEDGER_MEMORY_DIR") or DEFAULT_MEMORY_DIR).strip()
    if not raw:
        return DEFAULT_MEMORY_DIR
    return raw


def resolve_project_root(project: str | Path | None = None) -> Path:
    """Resolve explicit project path, or auto-detect the nearest Git root from cwd."""
    if project is not None and str(project).strip() not in ("", "auto"):
        return Path(project).expanduser().absolute()
    cwd = Path.cwd().absolute()
    current = cwd
    while True:
        if is_link(current):
            return cwd
        git_marker = current / ".git"
        if git_marker.exists():
            return current
        parent = current.parent
        if parent == current:
            return cwd
        current = parent


def safe_subdir(project: Path, relative: str) -> Path:
    """Resolve a project-relative storage directory without allowing path escape."""
    raw = str(relative or "").strip()
    if not raw:
        raise ValueError("storage directory must be a non-empty project-relative path")
    rel = Path(raw)
    win = PureWindowsPath(raw)
    if (
        rel.is_absolute()
        or rel.drive
        or rel.root
        or win.is_absolute()
        or win.drive
        or win.root
        or ".." in rel.parts
        or ".." in win.parts
    ):
        raise ValueError("storage directory must be a project-relative path")
    root = project.resolve()
    candidate = root / rel
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError("storage directory must stay inside the project root")
    return candidate
