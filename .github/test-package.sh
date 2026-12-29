#!/usr/bin/env bash
set -euo pipefail

sdk=$1
if [[ -n "${2:-}" ]]; then
  env_dir=$(mktemp -d "$RUNNER_TEMP/ledger-env.XXXXXXXX")
  "python$2" -m venv "$env_dir"
  export PATH="$env_dir/bin:$PATH"
  python -c 'import sys; assert "%d.%d" % sys.version_info[:2] == sys.argv[1]' "$2"
fi

python -m pip install --upgrade pip
python -m pip install -e . "$sdk"
python -c "import mcp"
if python -c "import sys; sys.exit(sys.version_info[:2] != (3,12))"; then
  python -m pip install "tiktoken>=0.9,<1"
  python tools/catalog_budget.py
  python tools/archive_stress.py
fi
python -X utf8 -m unittest discover -s tests -p "test_*.py" -v
python -X utf8 examples/handoff_demo.py
python -X utf8 examples/direction_demo.py
hl doctor
python -X utf8 examples/resume_demo.py
python -X utf8 examples/roles_demo.py
python -X utf8 examples/offline_exchange_demo.py
python -X utf8 examples/context_benchmark.py
handoff-ledger-mcp --help
