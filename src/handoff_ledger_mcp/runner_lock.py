"""Shared controller and service locks without importing scheduling or transport code."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import sys

from .memory_flow import _unlinked
from .paths import is_link


def _try_lock_handle(handle) -> bool:
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_handle(handle) -> None:
    if sys.platform == "win32":
        import msvcrt

        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass


@contextmanager
def _exclusive_runner_lock(lock_path: Path):
    """Kernel-backed single-worker lock. Released automatically on crash or host reboot."""
    _unlinked(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if not lock_path.exists():
        lock_path.write_bytes(b"0")
    handle = lock_path.open("r+b")
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"0")
            handle.flush()
        if not _try_lock_handle(handle):
            raise ValueError("service worker is already running")
        yield handle
    finally:
        _unlock_handle(handle)
        handle.close()


def _is_locked(lock_path: Path) -> bool:
    if not lock_path.exists() or is_link(lock_path):
        return False
    try:
        handle = lock_path.open("r+b")
    except OSError:
        return True
    try:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"0")
            handle.flush()
        acquired = _try_lock_handle(handle)
        if acquired:
            _unlock_handle(handle)
            return False
        return True
    finally:
        handle.close()
