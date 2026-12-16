"""Read one fixed project brief. No indexing, recursive scan or token estimate."""
import hashlib
import os
import re
from pathlib import Path

from .evidence import build_manifest, EvidenceError

SOURCE = "PROJECT_CONTEXT.md"
MAX_BYTES = 32768


def read_brief(project, *, include_content=False):
    root = Path(project).absolute()
    if not root.is_dir():
        raise EvidenceError("project directory required")
    path = root / SOURCE
    base = dict(schema=1, project=str(root.resolve()), source=SOURCE,
                available=False, summary=None, sha256=None, bytes=None,
                token_count=None, automatic_injection=False)
    if not os.path.lexists(path):
        return base
    manifest = build_manifest(str(root), [SOURCE], max_bytes=MAX_BYTES)
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != manifest["files"][0]["sha256"]:
        raise EvidenceError("brief changed during read")
    text = data.decode("utf-8-sig")
    summary = re.split(r"(?m)^#{2,6}[ \t]+", text, maxsplit=1)[0].strip()
    if summary.startswith("# "):
        summary = summary.partition("\n")[2].strip()
    base.update(available=True, summary=summary[:4000], sha256=manifest["files"][0]["sha256"], bytes=len(data))
    if include_content:
        base["content"] = text
    return base
