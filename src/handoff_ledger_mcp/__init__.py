"""handoff-ledger-mcp: cross-agent handoff, approval-gated memory, and SHA-256 verification MCP."""
from __future__ import annotations

from .brief import read_brief
from .context_archive import ContextArchive
from .context_routes import ContextRouteError, load_source, plan_context
from .evidence import EvidenceError, build_manifest, verify_manifest
from .exchange import ConnectorError, Exchange
from .memory_flow import MemoryFlow, MemoryFlowError
from .memory_import import discover, import_selected, pinned_context
from .pool_import import PoolImportError, export_to_pool, import_to_project, scan_pool_tree

__version__ = "0.9.0-rc.1"

__all__ = [
    "__version__",
    "ConnectorError",
    "ContextArchive",
    "ContextRouteError",
    "EvidenceError",
    "Exchange",
    "MemoryFlow",
    "MemoryFlowError",
    "PoolImportError",
    "build_manifest",
    "discover",
    "export_to_pool",
    "import_selected",
    "import_to_project",
    "load_source",
    "pinned_context",
    "plan_context",
    "read_brief",
    "scan_pool_tree",
    "verify_manifest",
]
