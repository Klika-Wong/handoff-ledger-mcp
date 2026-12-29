"""Check the independent workbench copy against the canonical Ledger source."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path


def digest(path):
    return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("workbench_core", type=Path, help="Path to the workbench Python core directory")
    args = parser.parse_args()
    name = "ledger_context_v1.py"
    source = Path(__file__).resolve().parents[1] / "src" / "handoff_ledger_mcp" / name
    if digest(source) != digest(args.workbench_core / name):
        raise SystemExit("Context core drift. Review the diff before updating the vendored copy.")
    print("Matching context core:", digest(source))
