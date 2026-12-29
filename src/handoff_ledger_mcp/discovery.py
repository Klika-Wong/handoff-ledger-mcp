"""Local, bounded source and test selection. No provider sees the inventory."""
from __future__ import annotations

from pathlib import Path
import re

from . import coding, git_state, windows
from .evidence import EvidenceError

MAX_FILES = 6
_SKIP = {"node_modules", "vendor", "third_party", "dist", "build", "coverage",
         "fixtures", "snapshots", "migrations", "generated", "venv", "__pycache__"}
_JS = {".js", ".cjs", ".mjs"}
_STOP = set("a the to is add in with on for use and or from as new update fix tests test "
            "support code files file run return this should be of can".split())


def _terms(text):
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    words = re.findall(r"[a-z][a-z0-9]{1,}", split.lower())
    words += re.findall(r"[a-z][a-z0-9]{1,}", text.lower())
    words += re.findall(r"(?=([\u4e00-\u9fff]{2}))", text)
    return set(words) - _STOP


def _kind(name):
    p = Path(name)
    if (len(name) > 200 or any(part.startswith(".") or part.lower() in _SKIP for part in p.parts)
            or p.suffix not in _JS | {".py"} or p.name.endswith(".min.js")):
        return None
    stem = p.stem.lower()
    test_dir = any(part.lower() in ("tests", "test", "__tests__") for part in p.parts[:-1])
    if stem.startswith("test_") or stem.endswith(("_test", ".test", ".spec")):
        return "test"
    if test_dir:
        return "test" if p.suffix in _JS else None
    if stem in ("conftest", "setup", "__main__") or stem.endswith(".config"):
        return None
    return "source"


def _inventory(root):
    if not (root / ".git").exists():
        raise ValueError("automatic selection needs a Git project. Otherwise pin --file and --test.")
    try:
        tracked = git_state._git(root, "ls-files", "--cached", "-z").split("\0")
        dirty = set(git_state._git(root, "diff", "--name-only", "--no-ext-diff", "-z").split("\0"))
    except git_state.GitUnavailable as exc:
        raise ValueError(str(exc)) from None
    return sorted({n for n in tracked if n and _kind(n)}), dirty


def runnable(name, text):
    pattern = r"\b(?:unittest|TestCase)\b" if name.endswith(".py") else r"""['"]node:test['"]"""
    return bool(re.search(pattern, text))


def validate(sources, tests, state, *, expanded=False):
    max_sources, max_tests = 64, 16
    if not (1 <= len(sources) <= max_sources and 1 <= len(tests) <= max_tests):
        raise ValueError(f"select 1..{max_sources} source files and 1..{max_tests} test files")
    if any(_kind(f) != "source" for f in sources):
        raise ValueError("test files, generated files and unsupported types cannot be edit targets")
    if any(len(f) > 200 or Path(f).suffix not in _JS | {".py"} for f in tests):
        raise ValueError("expected Python unittest or Node test paths")
    if any(len(ref) > windows.MAX_FILE for ref in state.values()):
        raise ValueError("one file exceeds 1 MiB")
    return sources, tests


def select(root, goal):
    names, dirty = _inventory(root)
    wanted = _terms(goal)
    def path_score(name):
        return 12 * len(_terms(Path(name).stem) & wanted) + 4 * (name in dirty)
    ranked = sorted(names, key=lambda n: (-path_score(n), n))
    entries = {}
    matches = [n for n in ranked if path_score(n) >= 12]
    if len(names) <= 100 or not (any(_kind(n) == "source" for n in matches)
                                and any(_kind(n) == "test" for n in matches)):
        matches = ranked[:600]
    for name in matches[:600]:
        try:
            ref = windows.snapshot(root, [name])[name]
            data = windows.best(ref, 16384, wanted).raw
        except (ValueError, EvidenceError, OSError):
            continue
        text = coding._text(data)
        if not text.strip():
            continue
        role = _kind(name)
        if role == "test" and not runnable(name, text):
            with ref.path.open("rb") as head:
                if not runnable(name, head.read(4096).decode("utf8", "ignore")):
                    continue
        words = _terms(text)
        identifiers = set(re.findall(r"[A-Za-z_]\w*", text)[:256]) if role == "test" else set()
        if role == "source":
            identifiers.update(re.findall(r"(?:import|from|require\()\s*['\"./]*([A-Za-z_]\w*)", text))
        symbols = set(re.findall(r"\b(?:class|def|function|const|let)\s+([A-Za-z_]\w*)", text))
        score = path_score(name) + len(words & wanted) * 2
        score += 6 * len(_terms(" ".join(symbols)) & wanted)
        entries[name] = (role, score, identifiers, symbols, len(data))
    if not entries:
        raise ValueError("no eligible tracked code. Pin --file and --test explicitly")
    # Match test imports and public symbols, including project-local names in
    # Chinese goals where an exact filename is rarely part of the request.
    source_names = [n for n in entries if entries[n][0] == "source"]
    test_names = [n for n in entries if entries[n][0] == "test"]
    if not source_names or not test_names:
        raise ValueError("no matching sources or runnable tests. Pin --file and --test")
    links = {}
    for src in source_names:
        module = Path(src).stem
        public = {s for s in entries[src][3] if len(s) >= 4 and not s.startswith("_")}
        links[src] = {t: (8 if module in entries[t][2] else 0)
                      + min(8, 3 * len(public & entries[t][2])) for t in test_names}
    def score(name):
        return entries[name][1]
    def top(items, weight):
        return sorted(items, key=lambda n: (-weight(n), n))
    seeds = top(test_names, score)[:1]
    sources = top(source_names, lambda s: score(s) + 3 * sum(links[s][t] for t in seeds if score(t)))
    lead = [s for s in sources if score(s) or any(links[s][t] for t in seeds if score(t))][:4]
    if not lead:
        lead = sources[:4]
    # Pull in direct imports of the lead modules, even when the goal names
    # only the public interface and the tests use that interface indirectly.
    def dependency(s):
        module = Path(s).stem
        if module == "__init__":
            return False
        return any(module in entries[parent][2] for parent in lead if parent != s)

    sources = top(sources, lambda s: score(s) + 3 * sum(links[s][t] for t in seeds if score(t))
                  + (4 if dependency(s) else 0))
    modules = {Path(n).stem for n in lead}
    def test_score(t):
        base = re.sub(r"^test_|_test$|\.(?:test|spec)$", "", Path(t).stem)
        return score(t) + sum(links[s][t] for s in lead) + (24 if base in modules else 0)
    tests = top(test_names, test_score)
    has_match = any(map(score, entries))
    if not has_match and len(source_names) > MAX_FILES:
        raise ValueError("ambiguous goal. Include a function name or pin --file and --test")
    chosen = {"source": [], "test": []}
    for name in dict.fromkeys([tests[0], sources[0], *sources, *tests]):
        role, relevance, _, _, size = entries[name]
        linked = (dependency(name) or any(links[name][t] for t in seeds if score(t))
                  if role == "source" else test_score(name) > 0)
        if not relevance and not linked and chosen[role] and has_match:
            continue
        if len(chosen[role]) < 4:
            chosen[role].append(name)
    if not all(chosen.values()):
        raise ValueError("scope too large, pin --file and --test")
    return chosen["source"], chosen["test"]
