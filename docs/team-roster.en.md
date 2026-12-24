# Opt-in teams with 2–6 peers

An operator can create a frozen roster of independent peer IDs. Each entry has exactly
`id`, `host`, and `model`. IDs use `[a-z][a-z0-9_-]{0,47}` and must be unique. The supported
automatic adapters remain **Codex** (`codex`) and **Antigravity** (`antigravity`); this
feature does not add client adapters. Several peers can explicitly use the same host
and even the same model. Distinct IDs identify contributions, not distinct people or
providers.

`examples/team-roster.json` contains three Codex peers:

```json
[
  {"id": "alpha", "host": "codex", "model": "gpt-6-astra"},
  {"id": "beta", "host": "codex", "model": "gpt-6-astra"},
  {"id": "gamma", "host": "codex", "model": "gpt-6-astra"}
]
```

## Operator launch

From an installed checkout, use a disposable project. `--roster` is a trusted,
operator-owned JSON **file path**, not inline JSON or launch arguments.

```sh
# Create only: no provider calls.
hl --project ./scratch team --manual --roster examples/team-roster.json \
  --goal "Produce three independently checkable, composable deliverables" --calls 18 --chars 300000
hl --project ./scratch team-status --run RUN
```

The roster order, IDs, host/model pairs, goal, and shared limits are frozen when the
run is created. To add a third peer to a pair, create a **new run** with all three
entries; each member's `joined` event is recorded at creation. There is no hot join,
model edit, automatic substitution, or transfer of old claims, quota or approval.
Keep the old run as evidence, and explicitly pause/revoke it before replacing it.

For automatic execution, first check the exact models with `hl discover`, then omit
`--manual`. This starts the installed hosts and sends the goal and board to their
providers. Resume using the original command and `--resume RUN`; any configuration
change, including roster order, is rejected before host initialization. Unavailable
hosts/models stop the run as `needs_operator`, without a fallback. The example model
names are configuration examples, not a claim of installed availability or a live
provider test.

```sh
hl --project ./scratch team --roster examples/team-roster.json \
  --goal "Produce three independently checkable, composable deliverables" --calls 18 --chars 300000
# Repeat exactly the same arguments with --resume RUN to resume an active/paused-then-resumed run.
hl --project ./scratch control --approval RUN --action pause
hl --project ./scratch control --approval RUN --action resume
hl --project ./scratch control --approval RUN --action revoke
```

## Manual MCP

Start three separate stdio connections against the **same project**:

```sh
hl --project ./scratch serve --agent codex --team-peer alpha
hl --project ./scratch serve --agent codex --team-peer beta
hl --project ./scratch serve --agent codex --team-peer gamma
```

Each connection calls `team_read(run_id=RUN)` and submits the requested JSON with
`team_submit(run_id=RUN, revision=board.revision, answer=...)`. The read result includes
`turn` and `format` only for a currently requested, unsubmitted turn. `published=false`
means the valid answer is staged while the other peers finish that round. Do not
resubmit. Completed rounds are readable with `team_read(run_id=RUN, revision=N)`.
Read `board.ownership`, `board.work`, and `board.reviews` for the published evidence.

`--team-peer` adds a team identity only; existing private-memory `--agent` partitions
are unchanged. It requires `--agent codex` or `--agent antigravity`, matching that
peer's frozen host, and cannot be combined with instance options. It also exposes
`team_leave(run_id=RUN, reason="...")`, restricted to that bound peer's manual roster.
MCP cannot create runs, choose models, change the roster, grant approval or start hosts.
The manual model label records the operator's selection; MCP cannot attest or enforce
which model an external client actually runs. The operator must configure that client
accordingly. Agent/peer names are trusted local attribution, not authentication.
On legacy pair runs, reads and submissions always use the original `--agent` identity;
`--team-peer` aliases apply only to opt-in roster runs.

## Protocol and departures

1. The goal selects a proposer from the roster. It proposes between N and 12
   deliverables and a contract, claims its subset, and suggests a disjoint allocation
   for all other peers. Every peer must have at least one task.
2. The remaining peers claim in parallel. Only a complete, disjoint, exhaustive
   allocation is published. Overlaps, unclaimed tasks or alternative contracts
   become `needs_operator`, with a specific `board.escalation.code` and the original
   claims preserved. No winner is silently reassigned another peer's work.
3. All owners deliver artifacts and reproducible evidence. Each task is reviewed by
   the **next peer in frozen roster order**, never its author. The reviewer sees the
   full assembled result and must quote the current artifact exactly. Reviews pin
   the version and digest.
4. A challenge returns work to its owner; every task is reviewed again after repairs.
   A challenged third version becomes `needs_operator` (`repeated_dispute`).
   `peer_reviewed` is peer agreement, not operator acceptance or proof that examples
   were executed.

A departing peer uses `team_leave`. An operator can report an unavailable peer in
either automatic or manual mode:

```sh
hl --project ./scratch team-unavailable --run RUN --peer gamma --reason "Peer disconnected"
```

During unfinished work this stops the run as `needs_operator` (`missing_reviewer`
when that peer owes a review), preserving already published artifacts and history.
Departure after completion records availability without undoing completed reviews.
The roster itself remains unchanged. Replacement requires a new explicit run.
There is no automatic manual-client liveness detection: report a missing client
with this command. Revocation/departure cannot cancel a provider request already sent.

## Shared limits, concurrency and uncertain outcomes

- The run shares a 1–40 call limit and 1–4,000,000 JSON input-character limit across
  **all peers**. Characters include the per-turn board, not the fixed protocol or
  outputs; they are not tokens, invoices, or a provider spending cap. In manual mode,
  one accepted turn consumes one call unit.
- `BEGIN IMMEDIATE` serializes reservations and charges across connections. Exactly
  one concurrent submission can reserve a given `(run, revision, peer)`. Conflicting
  task claims instead stop the whole claim round for the operator.
- Automatic mode reserves the entire round before dispatch; insufficient quota
  starts none of that round. Manual turns reserve individually, so insufficient
  shared quota can leave a round partially staged but never partially published.
- Timeouts, invalid replies and uncertain calls are never retried automatically.
  Resume leaves a `running` reservation alone until its recorded **wall-clock age**
  reaches 600 seconds, then conservatively marks it `uncertain` and stops with
  `needs_operator`. This is a reservation-age limit, **not process-liveness detection**:
  a forward clock jump or a genuinely slow, still-active responder can trigger it.
  The in-flight request cannot be cancelled, and a later answer will be rejected after
  the stop; no call is replayed. This check happens on explicit automatic resume, not
  a background timer. `team-status` is read-only. An operator can report disappearance
  immediately with `team-unavailable`.
- Inspect `turns`, `blocked`, and `board.escalation`. Staged answers in interrupted
  rounds appear separately as `interrupted_answers`; they are not accepted artifacts.
  Used quota is never refunded or transferred. Review provider receipts before
  authorizing any new run; a new run may produce work again.

Automatic adapters remain isolated text-only hosts. This change does not grant file,
terminal, network, acceptance or approval authority. Protect the local database and
host configuration with existing host controls; local filesystem access can bypass
name-based attribution.

## Compatibility and offline reproduction

Omitting `--roster` retains the existing Codex/Antigravity pair, model defaults,
propose/negotiate/settle protocol, CLI/MCP behavior and historical round reads.
No database migration or rewriting of old boards is required. Opt-in runs carry
`protocol: "roster-v1"` and should be resumed with a version supporting this feature.
Do not combine `--roster` with the legacy `--codex-model`/`--antigravity-model` flags.

```sh
python -m pip install -e .
python -X utf8 examples/team_roster_demo.py
python -X utf8 -m unittest discover -s tests -p "test_team*.py"
```

The deterministic demo uses three synthetic model labels, injected responders and
temporary local ledgers. It exercises independent contributions/reviews, departures,
a shared call cap, concurrent single-winner reservations, and a disappeared peer
without replay. Its final `provider_calls` is **0**. Regression tests additionally
cover character limits, two simultaneous runners, six peers, missing reviewers,
repeated disputes, frozen host/model bindings, and the public CLI/MCP routes.
