"""Bounded peers partition work and cross-review exact versions; legacy pairs stay compatible."""
from __future__ import annotations

import re

from .exchange import validated
from .peer_context import digest

PEERS = ("codex", "antigravity")
PEER_ID = re.compile(r"[a-z][a-z0-9_-]{0,47}")
SCHEMAS = {
    "propose": """Design a complete partition of the goal into 2-5 independently producible,
integrable deliverables. Use short lowercase ASCII IDs. Define exact interfaces, names, dependencies
and integration order in contract. Claim a proper nonempty subset and explicitly ask the other peer
to take the remainder. Do not produce the deliverables yet.
{"contract":"...","tasks":[{"id":"a","work":"...","accept":"..."},{"id":"b","work":"...","accept":"..."}],
"claim":["a"],"request":"specific collaboration request"}""",
    "negotiate": """Evaluate the proposed split. Claim your chosen nonempty subset, leaving work for
the proposer. Prefer the requested complement if sound. Make a concrete request back. If contract
needs correction, return the entire replacement in alternative and justify in request. Otherwise
alternative must be empty. Do not produce the deliverables yet.
{"claim":["b"],"request":"...","alternative":""}""",
    "settle": """The peer suggested a change. Check the counteroffer and remaining work.
Agree only if safe, complete and compatible with the goal. Otherwise escalate.
{"agree":true,"reason":"concrete justification"}""",
    "build": """Deliver every ID in required exactly once. Honor the contract and the peer's request.
The artifact is the complete usable output for that task, with no markdown fences or narration.
Give a concrete reproducible example with expected results as evidence. Do not claim you executed it.
On a challenge, supply a full corrected replacement and explain how it resolves the objection.
{"items":[{"id":"a","artifact":"...","evidence":"..."}]}""",
    "review": """Independently inspect the other peer's listed items against the goal AND all other
artifacts. Check the evidence with an explicit counterexample or worked case. Give a short literal
contiguous quote from the artifact exactly as written, not its evidence. Accept if correct. Challenge
only for a material defect, with a specific correction. One entry per required ID.
{"reviews":[{"id":"a","quote":"exact excerpt","decision":"accept","reason":"..."}]}
The decision must be accept or challenge.""",
}
ROSTER_SCHEMAS = {
    "propose": """Design a complete partition into N..12 deliverables, where N is the roster size.
Use short lowercase ASCII IDs. Define exact interfaces and integration order in contract.
Claim a nonempty subset, leaving at least one task for every other peer. In request suggest a
disjoint allocation to the other peer IDs. Do not produce artifacts yet.
{"contract":"...","tasks":[{"id":"a","work":"...","accept":"..."}],
"claim":["a"],"request":"specific collaboration request naming peer IDs"}""",
    "claim": """Inspect the proposal and the proposer's claim. Claim a nonempty subset of remaining
task IDs, coordinating with the suggested allocation so every peer has work and every task has
exactly one owner. Do not claim the proposer's tasks. An overlap, gap or alternative contract stops
the run for the operator; there is no silent reassignment. Use alternative="" if the contract is sound.
{"claim":["b"],"request":"specific collaboration request","alternative":""}""",
}


def other(actor):
    return PEERS[1-PEERS.index(actor)]


def members(state):
    return [p["id"] for p in state["roster"]] if "roster" in state else list(PEERS)


def schema(state):
    phase = state["phase"]
    if "roster" in state and phase in ROSTER_SCHEMAS:
        return ROSTER_SCHEMAS[phase]
    return SCHEMAS[phase]


def escalate(state, code, **detail):
    state.update(phase="needs_operator", required={}, escalation=dict(code=code, **detail))


def start(goal, roster=None):
    validated(goal, 8000)
    peers = [p["id"] for p in roster] if roster is not None else PEERS
    state = dict(goal=goal, proposer=peers[int(digest(goal)[0], 16) % len(peers)], phase="propose",
                 revision=1, tasks=[], requests=[], ownership={}, work={}, reviews=[], required={})
    if roster is not None:
        state.update(protocol="roster-v1", roster=roster,
                     availability={a: "joined" for a in peers},
                     membership=[dict(peer=a, action="joined", revision=1) for a in peers])
    return state


def pending(state):
    phase = state["phase"]
    if phase in ("propose", "settle"):
        return [state["proposer"]]
    if phase == "negotiate":
        return [other(state["proposer"])]
    if phase == "claim":
        return [a for a in members(state) if a != state["proposer"]]
    return list(state["required"]) if phase in ("build", "review") else []


def prompt(state, actor):
    if actor not in pending(state):
        raise ValueError("no pending turn for this peer")
    phase = state["phase"]
    packet = dict(operator_goal=state["goal"], you=actor, phase=phase,
                  required=state["required"].get(actor, []),
                  board={k: v for k, v in state.items() if k not in ("goal", "phase", "required")})
    if "roster" in state:
        packet["peers"] = [a for a in members(state) if a != actor]
    else:
        packet["peer"] = other(actor)
    return packet


def exact(obj, *keys):
    if not isinstance(obj, dict) or set(obj) != set(keys):
        raise ValueError("expected fields " + ", ".join(keys))


def subset(ids, choices):
    if (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)
            or len(set(ids)) != len(ids) or not set(ids) < choices or not ids):
        raise ValueError("claim a nonempty proper subset of task IDs")


def check(state, actor, reply):
    if actor not in pending(state):
        raise ValueError("unexpected author")
    phase = state["phase"]
    if phase == "propose":
        exact(reply, "tasks", "contract", "claim", "request")
        validated(reply["contract"], 5000)
        tasks = reply["tasks"]
        low, high = (len(members(state)), 12) if "roster" in state else (2, 5)
        if not isinstance(tasks, list) or not low <= len(tasks) <= high:
            raise ValueError(f"expected {low}..{high} deliverables")
        ids = set()
        for task in tasks:
            exact(task, "id", "work", "accept")
            key = validated(task["id"], 40)
            if not re.fullmatch("[a-z][a-z0-9_-]*", key) or key in ids:
                raise ValueError("invalid or repeated task ID")
            ids.add(key)
            validated(task["work"], 1500)
            validated(task["accept"], 1500)
        subset(reply["claim"], ids)
        if "roster" in state and len(ids) - len(reply["claim"]) < low - 1:
            raise ValueError("leave at least one deliverable for each other peer")
        validated(reply["request"], 2000)
    elif phase in ("negotiate", "claim"):
        exact(reply, "claim", "request", "alternative")
        subset(reply["claim"], {t["id"] for t in state["tasks"]})
        validated(reply["request"], 2000)
        if reply["alternative"] != "":
            validated(reply["alternative"], 5000)
    elif phase == "settle":
        exact(reply, "agree", "reason")
        if type(reply["agree"]) is not bool:
            raise ValueError("agreement must be boolean")
        validated(reply["reason"], 2000)
    else:
        building = phase == "build"
        field = "items" if building else "reviews"
        exact(reply, field)
        rows = reply[field]
        needed = set(state["required"][actor])
        if not isinstance(rows, list) or len(rows) != len(needed):
            raise ValueError("must cover each required ID once")
        for row in rows:
            fields = ("id", "artifact", "evidence") if building else ("id", "quote", "decision", "reason")
            exact(row, *fields)
            key = validated(row["id"], 40)
            if key not in needed or (state["ownership"][key] == actor) != building:
                raise ValueError("unassigned, repeated or self-reviewed task")
            needed.remove(key)
            if building:
                validated(row["artifact"], 16000)
                validated(row["evidence"], 2500)
            else:
                quote = validated(row["quote"], 500)
                if quote not in state["work"][key]["artifact"]:
                    raise ValueError("review quote not found in current artifact")
                if row["decision"] not in ("accept", "challenge"):
                    raise ValueError("expected accept or challenge")
                validated(row["reason"], 2500)


def assign(state):
    proposer = state["proposer"]
    taken = state["requests"][1]["claim"]
    state["ownership"] = {t["id"]: other(proposer) if t["id"] in taken else proposer
                          for t in state["tasks"]}
    if state.get("alternative"):
        state["contract"] = state["alternative"]
    state["phase"] = "build"
    state["required"] = {a: [k for k, v in state["ownership"].items() if v == a] for a in PEERS}


def roster_claims(state, answers):
    """Publish a complete disjoint allocation, or preserve all proposals for the operator."""
    for actor in pending(state):
        state["requests"].append(dict(author=actor, to=[a for a in members(state) if a != actor],
                                      **answers[actor]))
    ownership = {}
    conflicts = []
    for request in state["requests"]:
        for key in request["claim"]:
            if key in ownership:
                conflicts.append(key)
            else:
                ownership[key] = request["author"]
    gaps = sorted({t["id"] for t in state["tasks"]} - ownership.keys())
    if conflicts:
        escalate(state, "conflicting_claims", tasks=sorted(set(conflicts)))
    elif gaps:
        escalate(state, "unclaimed_tasks", tasks=gaps)
    elif any(r.get("alternative") for r in state["requests"]):
        escalate(state, "contract_dispute")
    else:
        state.update(ownership=ownership, phase="build",
                     required={a: [k for k, owner in ownership.items() if owner == a]
                               for a in members(state)})


def reviewers(state):
    peers = members(state)
    if "roster" not in state:
        return {a: [k for k, owner in state["ownership"].items() if owner != a] for a in peers}
    # One independent reviewer per task, fixed by roster order. Never replace a missing peer.
    result = {}
    for key, owner in state["ownership"].items():
        reviewer = peers[(peers.index(owner) + 1) % len(peers)]
        if reviewer == owner or state["availability"].get(reviewer) != "joined":
            escalate(state, "missing_reviewer", peer=reviewer, task=key)
            return None
        result.setdefault(reviewer, []).append(key)
    return result


def advance(state, answers):
    """Apply a whole round to a private snapshot, never partially publish a parallel batch."""
    if set(answers) != set(pending(state)) or not answers:
        raise ValueError("incomplete or terminal round")
    for actor, reply in answers.items():
        check(state, actor, reply)
    phase = state["phase"]
    if "roster" in state and phase == "propose":
        reply = answers[state["proposer"]]
        state["requests"].append(dict(author=state["proposer"],
                                      to=[a for a in members(state) if a != state["proposer"]],
                                      claim=reply["claim"], request=reply["request"]))
        state.update(tasks=reply["tasks"], contract=reply["contract"], phase="claim")
    elif phase == "claim":
        roster_claims(state, answers)
    elif phase in ("propose", "negotiate"):
        actor, reply = next(iter(answers.items()))
        state["requests"].append(dict(author=actor, to=other(actor), claim=reply["claim"],
                                      request=reply["request"]))
        if phase == "propose":
            state.update(tasks=reply["tasks"], contract=reply["contract"], phase="negotiate")
        else:
            state["alternative"] = reply["alternative"]
            original = set(state["requests"][0]["claim"])
            complement = {t["id"] for t in state["tasks"]} - original
            if reply["alternative"] or complement != set(reply["claim"]):
                state["phase"] = "settle"
            else:
                assign(state)
    elif phase == "settle":
        state["settlement"] = answers[state["proposer"]]
        if state["settlement"]["agree"]:
            assign(state)
        else:
            state["phase"] = "needs_operator"
    elif phase == "build":
        for actor, reply in answers.items():
            for item in reply["items"]:
                key = item["id"]
                version = state["work"].get(key, {}).get("version", 0) + 1
                state["work"][key] = dict(item, author=actor, version=version, digest=digest(item))
        reviews = reviewers(state)
        if reviews is not None:
            state.update(phase="review", required=reviews)
    else:
        disputed = {}
        for actor, reply in answers.items():
            for review in reply["reviews"]:
                key = review["id"]
                work = state["work"][key]
                state["reviews"].append(dict(review, reviewer=actor, version=work["version"],
                                             digest=work["digest"]))
                if review["decision"] == "challenge":
                    disputed.setdefault(work["author"], []).append(key)
        if disputed:
            # Updates can invalidate integration assumptions. Recheck the whole assembled result.
            state.update(phase="build", required=disputed)
            if any(state["work"][k]["version"] >= 3 for keys in disputed.values() for k in keys):
                state.update(phase="needs_operator", required={})
                if "roster" in state:
                    escalate(state, "repeated_dispute",
                             tasks=sorted(k for keys in disputed.values() for k in keys))
        else:
            state.update(phase="peer_reviewed", required={})
    state["revision"] += 1
