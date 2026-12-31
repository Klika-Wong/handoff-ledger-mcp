"""Opt-in, project-only imports. Never enumerate client homes or publish to a pool."""
from __future__ import annotations

from hashlib import sha256
import json
import sys
from threading import Event, Thread

from .memory_flow import MemoryFlow, _unlinked
from .memory_import import LOCATIONS, _import_sources, _read_source, _sections
from .runner_lock import _exclusive_runner_lock

FILES = {pattern: client for client, pattern in LOCATIONS if '*' not in pattern}
FOLDERS = {pattern.rsplit('/', 1)[0]: (client, pattern.split('*')[-1])
           for client, pattern in LOCATIONS if '/*.' in pattern}
MAX_FILES = 128
MAX_BLOCKS = 256
MAX_CHANGED_BYTES = 8 * 1024 * 1024


def selections(paths):
    """Only known exact files or one level of a known memory directory."""
    if not paths or len(paths) > MAX_FILES:
        raise ValueError("select 1 to 128 project sources")
    for name in paths:
        if name in FILES or name in FOLDERS:
            continue
        folder, _, leaf = name.rpartition('/')
        if (folder not in FOLDERS or not leaf.endswith(FOLDERS[folder][1])
                or any(c in leaf for c in '\\:*?[]\0') or leaf.startswith('.')):
            raise ValueError("choose a supported project memory file or directory")
    return list(dict.fromkeys(paths))


def sources(root, paths):
    found, failures = {}, []
    for name in selections(paths):
        path = root / name
        if name not in FOLDERS:
            # _read_source checks the complete path immediately before each read.
            found[name] = FILES.get(name) or FOLDERS[name.rpartition('/')[0]][0]
            continue
        client, suffix = FOLDERS[name]
        try:
            _unlinked(path)
            if not path.exists():
                continue
            for child in path.iterdir():
                if child.name.startswith('.') or not child.name.endswith(suffix):
                    continue
                found[child.relative_to(root).as_posix()] = client
                if len(found) > MAX_FILES:
                    break
        except (OSError, ValueError):
            failures.append(dict(path=name, reason="unavailable or unsafe directory"))
        if len(found) > MAX_FILES:
            break
    if len(found) > MAX_FILES:
        raise ValueError("too many sources; choose individual files")
    return dict(sorted(found.items())), failures


def sync(memory, paths, *, stop=None):
    """Hash a bounded read, parse those same bytes and acknowledge only saved imports."""
    receipt = memory.root / "source-digests.json"
    with _exclusive_runner_lock(memory.root / "import.lock"):
        _unlinked(receipt)
        known = {}
        if receipt.exists():
            if not receipt.is_file() or receipt.stat().st_nlink != 1 or receipt.stat().st_size > 1048576:
                raise ValueError("invalid import receipts")
            known = json.loads(receipt.read_bytes())
            if not isinstance(known, dict):
                raise ValueError("invalid import receipts")
        paths_found, failures = sources(memory.project, paths)
        changed, inputs = {}, {}
        budget = MAX_CHANGED_BYTES
        unchanged = 0
        remaining = MAX_BLOCKS
        for relative, client in paths_found.items():
            if stop is not None and stop.is_set():
                raise InterruptedError("memory collection stopped")
            path = memory.project / relative
            try:
                raw = _read_source(path)
                digest = sha256(raw).hexdigest()
                if known.get(relative) == digest:
                    unchanged += 1
                    continue
                if len(raw) > budget:
                    raise ValueError("deferred to next pass")
                blocks = []
                for block in _sections(path, memory.project, raw):
                    if len(blocks) >= remaining:
                        raise ValueError("too many sections")
                    blocks.append(block)
                budget -= len(raw)
                remaining -= len(blocks)
                inputs[relative] = (dict(client=client, path=relative), blocks)
                changed[relative] = digest
            except (OSError, ValueError):
                failures.append(dict(path=relative, reason="missing, unsafe or over limit"))
        result = _import_sources(memory, inputs, stop=stop)
        if changed:
            memory._write_json(receipt, {**known, **changed})
        result.update(scanned=len(paths_found), changed=len(changed), unchanged=unchanged, errors=failures)
        return result


class Collector:
    """A controller-owned timer. Closing stdio stops it, including during idle suspension."""
    def __init__(self, project, memory_dir, paths, *, interval=60):
        self.project = project
        self.memory_dir = memory_dir
        self.paths = selections(paths)
        self.interval = interval
        self.stop = Event()
        # A normal disconnect must never tear down Python mid-append.
        self.thread = Thread(target=self.run, name="ledger-memory-sync", daemon=False)

    def run(self):
        memory = None
        while not self.stop.is_set():
            try:
                if memory is None:
                    memory = MemoryFlow(self.project, memory_dir=self.memory_dir)
                if sync(memory, self.paths, stop=self.stop)["errors"]:
                    print("Ledger: some memory sources skipped; check with hl memory sync", file=sys.stderr)
            except Exception:
                if self.stop.is_set():
                    return
                # The diagnostic pipe must never contain source text or break JSON-RPC.
                print("Ledger: memory sync unavailable; retrying later", file=sys.stderr)
            if self.stop.wait(self.interval):
                return

    def close(self):
        self.stop.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=2)
