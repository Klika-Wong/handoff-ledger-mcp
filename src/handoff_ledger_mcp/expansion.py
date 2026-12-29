"""Bounded dependency discovery from tracked imports, never arbitrary model paths."""
from __future__ import annotations

import ast
from pathlib import PurePosixPath
import posixpath
import re

from . import coding, discovery, git_state, windows
from .evidence import EvidenceError

MAX_ROUNDS = 20
MAX_ADDITIONS = 3
MAX_CANDIDATES = 24


def _python(name, text):
    try:
        tree = ast.parse(text)
    except (ValueError, SyntaxError, RecursionError):
        return
    parts = PurePosixPath(name).parts
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
            roots = ("", "src/")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                if node.level >= len(parts):
                    continue
                prefix = "/".join(parts[:-node.level])
                roots = (prefix + "/",)
            else:
                roots = ("", "src/")
            modules = [module] + [(module + "." if module else "") + a.name for a in node.names]
        else:
            continue
        for module in modules:
            if not module or "*" in module:
                continue
            for prefix in roots:
                path = prefix + module.replace(".", "/")
                yield path + ".py"
                yield path + "/__init__.py"


_JS = re.compile(r"""(?:\b(?:import|export)\s+(?:[^'";\n]*?\bfrom\s*)?|\b(?:import|require)\s*\(\s*)"""
                 r"""['"](\.{1,2}/[^'"\n]+)['"]""")


def _javascript(name, text):
    for request in _JS.findall(text):
        path = posixpath.normpath(posixpath.join(posixpath.dirname(name), request))
        if path == ".." or path.startswith("../") or "\\" in path:
            continue
        yield path
        for ext in (".js", ".cjs", ".mjs"):
            yield path + ext
            yield path + "/index" + ext


def candidates(root, state):
    """Intersect current import edges with the Git index to prevent self-granted scope."""
    tracked = set(discovery._inventory(root)[0]) - state.keys()
    names = {}
    for parent, data in state.items():
        parse = _python if parent.endswith(".py") else _javascript
        if isinstance(data, windows.File):
            with data.path.open("rb") as handle:
                fragment = handle.read(coding._LIMIT)
        else:
            fragment = data
        def edges_in(text):
            if parse is _python and len(data) > coding._LIMIT:
                text = "\n".join(line.strip() for line in text.splitlines()
                                 if re.match(r"^\s*(?:from|import)\s+", line) and "(" not in line)
            return set(parse(parent, text))
        edges = edges_in(fragment.decode("utf-8-sig", "ignore")) & tracked
        if edges:
            try:
                size = int(git_state._git(root, "cat-file", "-s", ":" + parent))
                if size > windows.MAX_FILE:
                    continue
                original = git_state._git(root, "cat-file", "blob", ":" + parent)
            except ValueError:
                continue
            edges.intersection_update(edges_in(original[:coding._LIMIT].lstrip("\ufeff")))
        for name in sorted(edges):
            if discovery._kind(name) == "source":
                names.setdefault(name, parent)
        if discovery._kind(parent) == "source":
            stem = PurePosixPath(parent).stem
            if stem == "__init__":
                continue
            namesakes = ({f"test_{stem}", f"{stem}_test"} if parent.endswith(".py")
                         else {f"{stem}.test", f"{stem}.spec"})
            for name in sorted(tracked):
                if (PurePosixPath(name).stem in namesakes and discovery._kind(name) == "test"
                        and name.endswith(".py") == parent.endswith(".py")):
                    names.setdefault(name, parent)
    offered = {}
    for name, origin in list(names.items())[:2 * MAX_CANDIDATES]:
        try:
            ref = windows.snapshot(root, [name])[name]
            data = windows.best(ref, 16384, set()).raw
        except (ValueError, EvidenceError, OSError):
            continue
        if not data.strip():
            continue
        if discovery._kind(name) == "test":
            if not discovery.runnable(name, coding._text(data)):
                continue
        offered[name] = origin
        if len(offered) == MAX_CANDIDATES:
            break
    return offered


def trace_hits(output, root, offered):
    """Only take file hints from failed tests. Do not save or transmit raw output."""
    normalized = output.replace("\\", "/")
    for name in offered:
        path = (root / name).as_posix()
        if any(part in normalized for part in (
                'File "' + path + '"', "(" + path + ")", path + ":", 'File "' + name + '"')):
            yield name


def validate_request(need, offered):
    if (not isinstance(need, list) or len(need) > MAX_ADDITIONS
            or any(not isinstance(n, str) or n not in offered for n in need)
            or len(set(need)) != len(need)):
        raise ValueError("expected up to three distinct offered dependencies")
    return need
