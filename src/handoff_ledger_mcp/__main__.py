"""Allow running via `python -m handoff_ledger_mcp`."""
from .launcher import mcp_main

if __name__ == "__main__":
    raise SystemExit(mcp_main())
