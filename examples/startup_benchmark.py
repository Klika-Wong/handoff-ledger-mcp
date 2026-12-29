"""Compare two source trees with fresh, sequential CLI processes and a synthetic ledger."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("before", type=Path, help="Baseline src directory")
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    current = Path(__file__).resolve().parents[1] / "src"
    roots = [args.before.resolve(), current]
    for root in roots:
        if not (root / "handoff_ledger_mcp" / "cli.py").is_file():
            parser.error("expected a src directory")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)
        subprocess.run(["git", "init", "-q"], cwd=path, check=True)
        (path / "example.txt").write_text("one", encoding="utf-8")

        def run(index, command, stdin=None):
            env = dict(os.environ, PYTHONPATH=str(roots[index]), PYTHONUTF8="1",
                       PYTHONDONTWRITEBYTECODE="1")
            start = time.perf_counter()
            out = subprocess.run(
                [sys.executable, "-m", "handoff_ledger_mcp", "--project", folder, *command],
                cwd=path, env=env, text=True, encoding="utf-8", input=stdin,
                capture_output=True, timeout=40, check=True,
            )
            return round((time.perf_counter() - start) * 1000, 1), out.stdout

        run(0, ["checkpoint", "sample"], json.dumps(dict(
            summary="Inspect the result", files=["example.txt"],
            progress=dict(done="Prepared example", next="Review the output"))))
        for command in [["status"], ["resume", "sample"]]:
            samples = [[], []]
            for n in range(args.rounds):
                result = {}
                for i in (n % 2, 1 - n % 2):
                    ms, raw = run(i, command)
                    samples[i].append(ms)
                    result[i] = json.loads(raw)
                if result[0] != result[1]:
                    raise RuntimeError("CLI results differ")
            print(json.dumps(dict(command=command[0], before_ms=samples[0], after_ms=samples[1],
                                  medians_ms=list(map(statistics.median, samples)))), flush=True)
        print(json.dumps(dict(go_ms=[run(1, ["go"])[0] for _ in range(args.rounds)])))


if __name__ == "__main__":
    main()
