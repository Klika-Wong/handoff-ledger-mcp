"""Ledger validation and restore instructions for the shared policy."""
from . import ledger_context_v1 as core


def memory_budget(body, question="", remaining_chars=None, *, usage=None):
    if remaining_chars is not None and (type(remaining_chars) is not int or remaining_chars < 0):
        raise ValueError("remaining_chars must be a nonnegative integer")
    used, size = (usage or {}).get("used"), (usage or {}).get("size")
    if usage is not None and (type(used) is not int or type(size) is not int or not 0 <= used <= size or not size):
        raise ValueError("context_usage requires 0 <= used <= size and size > 0")
    return core.memory_budget(body, question, usage, remaining_chars)


def compact_handoff(record, task, limit=600):
    return core.compact_handoff(record, task, limit, reader="task_resume", options=", adaptive=false")
