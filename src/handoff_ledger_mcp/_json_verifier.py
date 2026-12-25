"""Trusted json-object/v1 worker. Reads bounded stdin, emits one fixed-size verdict.

Launched by artifact_verifier with isolated Python flags, not imported by the worker
from the project. No project paths, code evaluation, network or subprocess access.
"""
from __future__ import annotations

import json
import math
import sys

INPUT_LIMIT = 64000


def _reject(*_):
    raise ValueError("invalid JSON value")


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            _reject()
        value[key] = item
    return value


def _number(text):
    if len(text) > 128:
        _reject()
    value = float(text) if any(c in text for c in ".eE") else int(text)
    if isinstance(value, float) and not math.isfinite(value):
        _reject()
    return value


def verify(data):
    if len(data) > INPUT_LIMIT:
        return "input_limit"
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                           parse_constant=_reject, parse_int=_number, parse_float=_number)
        if not isinstance(value, dict):
            return "not_object"
        pending = [(value, 1)]
        while pending:
            item, depth = pending.pop()
            if isinstance(item, (dict, list)):
                if depth > 32:
                    return "depth_limit"
                children = list(item.keys()) + list(item.values()) if isinstance(item, dict) else item
                pending.extend((child, depth + 1) for child in children)
            elif isinstance(item, str):
                item.encode("utf-8")  # Reject lone surrogate escapes.
        return "valid_json_object"
    except (ValueError, UnicodeError, RecursionError):
        return "invalid_json"


if __name__ == "__main__":
    reason = verify(sys.stdin.buffer.read(INPUT_LIMIT + 1))
    print(json.dumps(dict(status="verified" if reason == "valid_json_object" else "failed",
                          reason=reason)))
