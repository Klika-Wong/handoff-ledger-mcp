"""Configurable storage paths and cross-platform link checks for handoff-ledger-mcp."""
from __future__ import annotations

import os
import sys
from pathlib import Path, PureWindowsPath

DEFAULT_EXCHANGE_DIR = ".handoff-ledger"
DEFAULT_MEMORY_DIR = ".handoff-ledger/memory"


def is_link(path: Path) -> bool:
    """Return True if *path* is a symlink or Windows NTFS junction (Python 3.10+ safe)."""
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def normalize_system_prefix(path: Path) -> Path:
    """Expand only macOS system aliases, leaving project links visible to checks."""
    if sys.platform != "darwin" or len(path.parts) < 3 or ".." in path.parts:
        return path
    if path.parts[:2] not in (("/", "var"), ("/", "tmp")):
        return path
    alias = Path("/", path.parts[1])
    target = Path("/private") / alias.name
    try:
        if alias.parent / alias.readlink() == target:
            return target.joinpath(*path.parts[2:])
    except OSError:
        pass  # Keep the original path for the usual link and existence checks.
    return path


def resolve_home(home: str | Path | None = None) -> Path:
    """Return the user-level home directory for private notes and shared pools."""
    raw = home or os.environ.get("HANDOFF_LEDGER_HOME")
    if raw:
        return normalize_system_prefix(Path(raw).expanduser().absolute())
    return normalize_system_prefix(Path.home() / ".handoff-ledger")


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
        return normalize_system_prefix(Path(project).expanduser().absolute())
    cwd = normalize_system_prefix(Path.cwd().absolute())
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


def bound_project(project, error=ValueError):
    """Validate the same project root in the controller and in the worker."""
    original = resolve_project_root(project)
    for part in [original, *original.parents]:
        if is_link(part):
            raise error("linked project refused")
    try:
        resolved = original.resolve(strict=True)
    except OSError:
        raise error("project directory is unavailable") from None
    if not resolved.is_dir():
        raise error("project must be a directory")
    return resolved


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
