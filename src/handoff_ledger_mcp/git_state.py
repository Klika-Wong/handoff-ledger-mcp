"""Local Git observations shared by handoffs and strict review."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess


_HINTS = {
    "git_missing": "Install Git or add it to the MCP process PATH.",
    "ownership": "Run the client and Git under the repository owner's account. Check git status there.",
    "permission": "Check that the client can access the repository and run Git.",
    "timeout": "Git took over five seconds. Check git status in the same environment and retry.",
    "non_git": "Open the Git root or pass an explicit files list for a quick handoff.",
    "unavailable": "Run git status in the bound project and check the client environment.",
}


class GitUnavailable(ValueError):
    """Expose stable diagnostics without forwarding Git stderr or local environment details."""

    def __init__(self, reason: str = "unavailable"):
        self.reason = reason
        super().__init__(f"{reason}: {_HINTS[reason]}")


def _git(root: Path, *args: str) -> str:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", "--literal-pathspecs", *args],
            cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            timeout=5, check=True,
        )
        # Keep NUL separators and literal newlines in porcelain paths intact.
        return proc.stdout.decode("utf-8")
    except FileNotFoundError:
        raise GitUnavailable("git_missing" if root.is_dir() else "permission") from None
    except PermissionError:
        raise GitUnavailable("permission") from None
    except subprocess.TimeoutExpired:
        raise GitUnavailable("timeout") from None
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or b"").lower()
        if b"dubious ownership" in message:
            raise GitUnavailable("ownership") from None
        if b"permission denied" in message or b"access is denied" in message:
            raise GitUnavailable("permission") from None
        if b"not a git repository" in message:
            raise GitUnavailable("non_git") from None
        raise GitUnavailable() from None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise GitUnavailable() from None


def status(root: Path, storage: tuple[str, ...]) -> dict[str, str]:
    raw = _git(root, "status", "--porcelain=v1", "-z", "--no-renames",
               "--untracked-files=all", "--ignore-submodules=none")
    result = {}
    for entry in raw.split("\0"):
        if not entry:
            continue
        if len(entry) < 4 or entry[2] != " ":
            raise GitUnavailable()
        code, path = entry[:2], entry[3:]
        if code == "??" and path.startswith(storage):
            continue
        # A staged deletion followed by recreation produces both D and ??.
        if code == "??" and path in result:
            result[path] = result[path][0] + "?"
        elif code[0] == "D" and result.get(path) == "??":
            result[path] = "D?"
        else:
            result[path] = code
    return result


def head(root: Path) -> str:
    """Return the commit ID, or an empty string for a new repository."""
    raw = _git(root, "status", "--porcelain=v2", "--branch", "-uno", "--ignore-submodules=all")
    for line in raw.splitlines():
        if line == "# branch.oid (initial)":
            return ""
        if line.startswith("# branch.oid "):
            oid = line.split()[-1]
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
                return oid
    raise GitUnavailable()


def _index_mismatches(root: Path, paths: list[str]) -> list[str]:
    """Compare index blobs with Git-normalized working files, even on a stat cache hit."""
    if not paths:
        return []
    index = {}
    for record in _git(root, "ls-files", "--stage", "-z", "--", *paths).split("\0"):
        if not record:
            continue
        meta, sep, path = record.partition("\t")
        fields = meta.split()
        if not sep or len(fields) != 3:
            raise GitUnavailable()
        mode, oid, stage = fields
        if stage == "0" and mode in ("100644", "100755"):
            index[path] = oid
    # No -w: compute object IDs with Git's clean filters without writing objects.
    hashes = _git(root, "hash-object", "--", *paths).splitlines()
    if len(hashes) != len(paths):
        raise GitUnavailable()
    return [path for path, oid in zip(paths, hashes) if index.get(path) != oid]


def review_scope(root: Path, storage: tuple[str, ...], body: dict, *, check_index: bool = False) -> dict:
    """Check the live index, worktree and net committed paths since approval."""
    baseline = body.get("git_head")
    if not (root / ".git").exists():
        return {"state": "unavailable" if baseline is not None else "non_git",
                "outside": [], "diagnostic": str(GitUnavailable("non_git"))}
    try:
        changes = status(root, storage)
        current = head(root)
        committed = []
        if baseline is not None and current != baseline:
            if not current:
                raise GitUnavailable()
            if baseline == "":
                paths = _git(root, "ls-tree", "-r", "--name-only", "-z", current)
            elif re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", baseline):
                paths = _git(root, "diff", "--name-only", "--no-renames", "-z",
                             "--ignore-submodules=none", baseline, current, "--")
            else:
                raise GitUnavailable()
            committed = [path for path in paths.split("\0") if path]
        allowed = {os.path.normcase(f["path"]) for f in body["baseline"]["files"]}
        outside = sorted(path for path in set(changes).union(committed)
                         if os.path.normcase(path) not in allowed)
        staged = [p for p, xy in changes.items() if xy[0] not in " ?"]
        eligible = [p for p in staged if os.path.normcase(p) in allowed]
        mismatches = _index_mismatches(root, eligible) if check_index else []
        return {
            "index_mismatches": mismatches,
            "state": "checked" if baseline is not None else "legacy",
            "outside": outside,
            "staged": staged,
            "unstaged": [p for p, xy in changes.items() if xy[1] not in " ?"],
            "untracked": [p for p, xy in changes.items() if xy[1] == "?"],
            "committed": committed,
        }
    except GitUnavailable as exc:
        return {"state": "unavailable", "outside": [], "diagnostic": str(exc)}


def diff_stat(root: Path, files: list[str], *, staged: bool) -> str:
    args = ["diff", "--no-ext-diff", "--stat"]
    if staged:
        args.append("--cached")
    try:
        return _git(root, *args, "--", *files).strip()
    except GitUnavailable:
        return "(diff unavailable)"
