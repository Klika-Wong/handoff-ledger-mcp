"""Finite, operator-scoped routing for both code entry points."""
from collections import deque
import re

from . import instant, providers, quota


def _family(host, model):
    # Effort settings of a single model are not separate quota pools.
    if host == "antigravity":
        return re.sub(r"-(low|medium|high|xhigh)$", "", model)
    return model


def _spec(host, model):
    return f"{host}:{model}" if model else host


class Plan:
    def __init__(self, project, args, *, retry=None):
        self.depleted = []
        self.pending = deque()
        self.expanded = set()
        self.seen = set()
        self.blocked = set()
        self.last = None
        self.retrying = retry is not None
        if self.retrying:
            # Never discover new destinations after an unattended wait.
            self.auto = False
            self.pending.extend(retry)
            return
        first, second = args.first, args.second
        if args.only and args.fallback:
            raise ValueError("--only disables fallback")
        self.auto = not (args.only or second or args.fallback)
        if args.take_over and second and not first and not args.only:
            first, second = second, None
        if second and first and instant._choice(first)[0] == instant._choice(second)[0]:
            if args.only:
                raise ValueError("--only disables fallback")
            entries = [instant.selection(project, only=x)[0] for x in (first, second)]
        else:
            entries = instant.selection(project, first, second, only=args.only, all_clients=self.auto)
        if args.fallback and not second:
            entries = entries[:1]
        entries.extend(instant.selection(project, only=x)[0] for x in args.fallback)
        for host, model, _ in entries:
            spec = _spec(host, model)
            if spec in self.pending or (not model and host + ":default" in self.pending) or (
                    model == "default" and host in self.pending):
                raise ValueError("duplicate client/model in route")
            self.pending.append(spec)

    def describe(self):
        print(" → ".join(self.pending), flush=True)
        if self.auto:
            print("Automatic code routing includes available Antigravity and Codex models.", flush=True)

    def __iter__(self):
        while self.pending:
            spec = self.pending.popleft()
            host, model = instant._choice(spec)
            if (host, model) not in self.seen and not self._blocked(host, model):
                yield spec

    def _blocked(self, host, model):
        return (host == "antigravity" and "agy-third-party" in self.blocked
                and model.startswith(("claude-", "gpt-")))

    def remember(self, client):
        self.last = _spec(client.host, client.model)
        self.seen.add((client.host, client.model))

    def advance(self, client, error=None):
        if isinstance(error, quota.Exhausted) and error.pool:
            self.blocked.add(error.pool)
        if client is None or not self.auto or client.host in self.expanded:
            return
        host = client.host
        self.expanded.add(host)
        if host in providers.NAMES:
            return
        families = {_family(host, client.model)}
        extra = []
        # Take one bounded snapshot per host. Never let refreshed lists grow the queue.
        for model in (*instant.PREFERRED[host], *sorted(client.models, key=lambda m: not m.endswith("-low"))):
            family = _family(host, model)
            if model not in client.models or family in families or self._blocked(host, model):
                continue
            families.add(family)
            extra.append(_spec(host, model))
        if isinstance(error, quota.Exhausted):
            self.pending.extendleft(reversed(extra))
        else:
            self.pending.extend(extra)


def checkpoint(ex, topic, note, state, spec, client, error):
    """Record the failed attempt without persisting any unfinished response."""
    name = _spec(client.host, client.model) if client else spec
    reason = "quota exhausted" if isinstance(error, quota.Exhausted) else "unavailable before submission"
    if isinstance(error, quota.Exhausted) and error.partial:
        reason += " (partial response discarded)"
    prior = note["progress"].get("attempts", "")
    attempts = (prior + "\n" + name + " " + reason).strip()
    if len(attempts) > 2000:
        attempts = attempts[-2000:].partition("\n")[2]
    checks = [{k: c[k] for k in ("result", "command", "exit_code")} for c in note["checks"]]
    updated = ex.task_handoff(topic, note["summary"], note["revision"], author=note["author"],
                              files=list(state), progress=dict(note["progress"], attempts=attempts),
                              checks=checks, expected_fingerprint=note["fingerprint"])
    print(f"{name}  {reason}  r{updated['revision']}", flush=True)
    return updated
