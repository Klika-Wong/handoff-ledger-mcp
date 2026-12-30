"""handoff-ledger-mcp: cross-agent handoff, approval-gated memory, and SHA-256 verification MCP."""
from __future__ import annotations

from importlib import import_module

__version__ = "0.9.0-rc.2"

# Keep command startup and idle controllers independent of ledger and SDK imports.
_EXPORTS = {
    "ConnectorError": ".exchange",
    "ContextArchive": ".context_archive",
    "ContextRouteError": ".context_routes",
    "EvidenceError": ".evidence",
    "Exchange": ".exchange",
    "MemoryFlow": ".memory_flow",
    "MemoryFlowError": ".memory_flow",
    "PoolImportError": ".pool_import",
    "build_manifest": ".evidence",
    "discover": ".memory_import",
    "export_to_pool": ".pool_import",
    "import_selected": ".memory_import",
    "import_to_project": ".pool_import",
    "load_source": ".context_routes",
    "pinned_context": ".memory_import",
    "plan_context": ".context_routes",
    "read_brief": ".brief",
    "scan_pool_tree": ".pool_import",
    "verify_manifest": ".evidence"
}
__all__ = ["__version__", *_EXPORTS]


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    value = getattr(import_module(_EXPORTS[name], __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
