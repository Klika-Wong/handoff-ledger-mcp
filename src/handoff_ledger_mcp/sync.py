"""Bounded per-reader receipts, adapted from the workbench brief_delta protocol."""
import json
from hashlib import sha256

# Always return live verification, warnings and workflow state on changed reads.
_GROUPS = {
    "memory": ("pinned_memory", "related_memory", "decisions", "decisions_omitted",
               "conflict_topics", "memory_body_budget"),
    "history": ("changes", "task_memory"),
    "body": ("summary", "progress", "direction", "active_handoffs", "project_map"),
}


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def conditional(result, previous, scope):
    """No stored cursors. Compare only after live verification and scope filtering."""
    if previous is None:
        return result
    groups = {name: {key: result[key] for key in fields if key in result}
              for name, fields in _GROUPS.items()}
    state = {key: value for key, value in result.items()
             if not any(key in group for group in groups.values())}
    stamp = {name: _digest(values) for name, values in groups.items()}
    stamp.update(scope=_digest(["ledger-v1", *scope]), state=_digest(state))
    if (not isinstance(previous, dict) or previous.keys() != stamp.keys()
            or previous.get("scope") != stamp["scope"]
            or not all(isinstance(v, str) and len(v) == 64 for v in previous.values())):
        return dict(result, sync="full", sync_receipt=stamp)
    if stamp == previous:
        return dict(sync="unchanged")
    # State can contain optional warnings and workflow fields. Replace it in full.
    if stamp["state"] != previous["state"]:
        return dict(result, sync="full", sync_receipt=stamp)
    changed = [name for name in groups if stamp[name] != previous[name]]
    fields = [key for name in changed for key in _GROUPS[name]]
    return dict({k: result[k] for k in fields if k in result},
                sync="delta", sync_receipt=stamp, removed=[k for k in fields if k not in result])
