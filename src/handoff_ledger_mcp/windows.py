"""Hash-pinned code windows. A checkpoint retains metadata, never checkout contents."""
from __future__ import annotations

from dataclasses import dataclass
from collections import deque
import hashlib
from pathlib import Path
import re
import shutil

from . import coding
from .evidence import build_manifest
from .exchange import validated

MAX_FILE = 1024 * 1024
MAX_READS = 8
MAX_OPEN = 8
CHUNK = 16384


@dataclass(frozen=True)
class File:
    path: Path
    size: int
    sha: str

    def __len__(self):
        return self.size


@dataclass
class Page:
    offset: int
    line: int
    raw: bytes
    after: bytes | None = None

    def write(self, source, target):
        with source.open("rb") as stream:
            remaining = self.offset
            while remaining:
                chunk = stream.read(min(remaining, CHUNK))
                if not chunk:
                    raise ValueError("truncated file")
                target.write(chunk)
                remaining -= len(chunk)
            if stream.read(len(self.raw)) != self.raw or self.after is None:
                raise ValueError("stale window")
            target.write(self.after)
            shutil.copyfileobj(stream, target, CHUNK)


def snapshot(root, names):
    manifest = build_manifest(root, names, max_bytes=MAX_FILE)
    refs = {}
    for record in manifest["files"]:
        name = record["path"]
        path = root / name
        if path.stat().st_nlink != 1:
            raise ValueError("hard-linked input refused")
        refs[name] = File(path, record["size"], record["sha256"])
    if len(refs) != len(names) or set(refs) != set(names):
        raise ValueError("use distinct canonical project paths")
    return refs


def fingerprint(path, target):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256") if hasattr(hashlib, "file_digest") else None
        if digest is None:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(CHUNK), b""):
                digest.update(chunk)
    size = path.stat().st_size
    if size > MAX_FILE:
        raise ValueError("edited file exceeds 1 MiB")
    return File(target, size, digest.hexdigest())


def parts(ref, budget):
    """Read at line boundaries. Never allocate an unbounded line."""
    with ref.path.open("rb") as reader:
        start = first = 0
        index = 1
        data = bytearray()
        digest = hashlib.sha256()
        while True:
            raw = reader.readline(budget + 1)
            if not raw:
                break
            if len(raw) > budget:
                raise ValueError("line exceeds window, increase the code window")
            digest.update(raw)
            if data and len(data) + len(raw) > budget:
                yield Page(start, first, bytes(data))
                start += len(data)
                data.clear()
            if not data:
                first = index
            data.extend(raw)
            index += 1
        if digest.hexdigest() != ref.sha:
            raise ValueError("file changed while reading window")
        if data:
            yield Page(start, first, bytes(data))


def centered(ref, budget, line):
    before = deque()
    size = 0
    with ref.path.open("rb") as stream:
        for number in range(1, line + 1):
            raw = stream.readline(budget + 1)
            if not raw or len(raw) > budget:
                raise ValueError("requested line unavailable or too long")
            if number < line:
                before.append(raw)
                size += len(raw)
                while size > budget // 4:
                    size -= len(before.popleft())
        while size + len(raw) > budget:
            size -= len(before.popleft())
        offset = stream.tell() - len(raw) - size
        data = bytearray(b"".join(before) + raw)
        while len(data) < budget:
            raw = stream.readline(budget - len(data) + 1)
            if not raw or len(data) + len(raw) > budget:
                break
            data.extend(raw)
    page = Page(offset, line - len(before), bytes(data))
    validated(coding._text(page.raw), coding._LIMIT)
    return page


def best(ref, budget, words, line=0):
    if line:
        return centered(ref, budget, line)
    high = -1
    chosen = None
    for page in parts(ref, budget):
        text = coding._text(page.raw)
        if text.strip():
            validated(text, coding._LIMIT)
        lower = text.lower()
        score = sum(min(lower.count(w), 4) * len(w) for w in words)
        score += sum(100 for w in words if ("class " + w + "(" in lower or "def " + w + "(" in lower))
        if score > high:
            high, chosen = score, page
    if not chosen:
        raise ValueError("requested line unavailable")
    if high >= 100 and ref.size > budget:
        for i, row in enumerate(chosen.raw.splitlines()):
            match = re.match(rb"\s*(?:class|def)\s+([A-Za-z_]\w*)\(", row)
            if match and match[1].decode().lower() in words:
                return centered(ref, budget, chosen.line + i)
    return chosen


def select(state, sources, tests, goal, focus, kib):
    # Reserve room for tests while cycling through additional source pages on demand.
    names = list(dict.fromkeys([*focus, sources[0], tests[0], *sources, *tests]))[:MAX_OPEN]
    words = set(re.findall(r"[a-zA-Z_][\w]{2,}", goal.lower(), re.ASCII))
    remaining = kib * 1024
    pages = {}
    for index, name in enumerate(names):
        limit = min(24 * 1024, remaining // (len(names) - index))
        pages[name] = best(state[name], limit, words, focus.get(name, 0))
        remaining -= len(pages[name].raw)
    return pages


def request(obj, state):
    if not isinstance(obj, list) or not 1 <= len(obj) <= 3:
        raise ValueError("request one to three windows")
    focus = {}
    for req in obj:
        if (not isinstance(req, dict) or set(req) != {"file", "line"}
                or not isinstance(req["file"], str) or req["file"] not in state
                or type(req["line"]) is not int or req["line"] < 1):
            raise ValueError("unknown file or invalid line")
        focus[req["file"]] = req["line"]
    return focus
