"""Two equal peers negotiate a partition, produce independent work and cross-review exact versions."""
from __future__ import annotations

import re

from .exchange import validated
from .peer_context import digest

PEERS = ("codex", "antigravity")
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


def other(actor):
    return PEERS[1-PEERS.index(actor)]


def start(goal):
    validated(goal, 8000)
    return dict(goal=goal, proposer=PEERS[int(digest(goal)[0], 16) % 2], phase="propose",
                revision=1, tasks=[], requests=[], ownership={}, work={}, reviews=[], required={})


def pending(state):
    phase = state["phase"]
    if phase in ("propose", "settle"):
        return [state["proposer"]]
    if phase == "negotiate":
        return [other(state["proposer"])]
    return list(state["required"]) if phase in ("build", "review") else []


def prompt(state, actor):
    if actor not in pending(state):
        raise ValueError("no pending turn for this peer")
    phase = state["phase"]
    return dict(operator_goal=state["goal"], you=actor, peer=other(actor), phase=phase,
                required=state["required"].get(actor, []),
                board={k: v for k, v in state.items() if k not in ("goal", "phase", "required")})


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
        if not isinstance(tasks, list) or not 2 <= len(tasks) <= 5:
            raise ValueError("expected 2..5 deliverables")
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
        validated(reply["request"], 2000)
    elif phase == "negotiate":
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


def advance(state, answers):
    """Apply a whole round to a private snapshot, never partially publish a parallel batch."""
    if set(answers) != set(pending(state)) or not answers:
        raise ValueError("incomplete or terminal round")
    for actor, reply in answers.items():
        check(state, actor, reply)
    phase = state["phase"]
    if phase in ("propose", "negotiate"):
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
        reviews = {a: [k for k, owner in state["ownership"].items() if owner != a] for a in PEERS}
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
        else:
            state.update(phase="peer_reviewed", required={})
    state["revision"] += 1
