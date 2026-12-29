# Local notifications and opt-in model listeners

## One-command handoff

`hl run "goal"` selects up to two installed clients in order of preference (antigravity, codex, claude, gemini, opencode). Sign in to your clients first. Requests use your quota. A single client returns a draft. Pick just one with `--only gemini`. Claude Code, Gemini CLI and OpenCode use their own model defaults unless pinned, for example `--from claude:haiku --to opencode:provider/model`. Detection includes current Windows npm installations of Claude Code and Gemini CLI and the OpenCode 2 desktop CLI. No persistent configuration edits are needed.

- `hl clients` checks presence only. `hl run "goal" --dry-run` queries model catalogs without sending the goal.
- When both are available, Antigravity drafts while Codex reviews. Use `hl discover` for their model lists. The other three CLIs validate their own model IDs and permissions at request time. Check login, gateway and quota on failure. No automatic provider fallback. Clients may retain sessions.
- Keep goals within 1,200 characters and exclude secrets. Shell history may retain the goal. The local project ledger saves the goal and replies. Clients receive this run's text and routing metadata only. No project files, other topics or memories are attached. This flow cannot edit code or run tests.
- Each invocation starts a fresh topic. Check the printed `hl resume run-…` or use `task_resume` in a bound MCP client. Failures stop without automatic retries. Review indicates a second response, not operator acceptance. Add `--json` for both replies, revisions and timing.

## Code handoff

Start in a trusted Git root. Preview the local selection with `--dry-run`. Confirm sharing and each diff by default. Use `--yes` only when you trust the checkout and authorize selected excerpt sharing, writes and local execution of modified code.

```bash
hl code "Add Cursor.COLUMN for Windows and keep the current row" --yes
hl code "Fix rounding in order totals" --from claude --to codex --fallback gemini --dry-run
hl code "Finish the fix" --take-over TOPIC --only opencode
```

- The CLI ranks tracked files by goal, symbols and test references. It inspects up to 600 candidates and selects up to four sources and four tests. Pin up to 64 sources and 16 tests by repeating `--file` and `--test`. Only existing sources are edited. Discovery supports Python unittest and JS files using node:test.
- Without pins, allow up to 20 expansions of three files each within the same file count limits. Candidate paths come from Python imports and relative JavaScript imports present in both the Git index and the checkout, plus matching test names. Clients can request candidates. Failing test traces can also trigger expansion after an edit. Initial sharing consent covers further expansion. Dry runs show the first candidates only. Pin paths to disable expansion. Leading copyright notices in hash comments stay local.
- Automatic selection adds `python -m unittest discover -s tests` when all selected tests are `test_*.py` under `tests/`. Node uses `node --test` for `.test.` files or the `test/` directory. Set `--suite unittest` or `--suite node` explicitly if needed. Without a listed Suite, only selected tests run. Run other project checks separately.
- Check the baseline, back up and apply source batches, then retest and record results. Failed writes attempt rollback and preserve detected external changes. Every listed check must succeed for a clean exit. Use `--relay` for one layer of work per client before handing off on remaining failures.
- Automatic code routing considers every installed supported client and discovers visible Antigravity and Codex models on demand. Claude Code, Gemini CLI and OpenCode use their defaults. This may send excerpts and shared notes to multiple providers and consume quota. Use `--from` alone for a starting point, `--to` or repeated `--fallback HOST:MODEL` to restrict the route, or `--only` to disable switching. Named alternatives can use another model on the same host.
- Automatic routing groups Antigravity effort variants and skips confirmed depleted third-party pools. On explicit quota exhaustion, discard the interrupted reply and continue from the last complete edit with current checks and memory. An Antigravity quota banner also requires live confirmation from `agy usage --json`. Stop on passing checks. Each candidate gets at most two edit rounds, one for paired files or staged handoffs. Unavailable candidates can be skipped before submission. Generic 429s, timeouts, auth failures and invalid responses stop the run. Resume with the printed TOPIC when the route runs out.

### Automatic quota recovery

For a trusted checkout, use `hl code "goal" --yes --auto-resume`. This authorizes later unattended sharing with the original candidates, local edits and tests. If no candidate finishes and some explicitly report quota exhaustion, the command returns 2 (waiting, not a passing run). A detached local worker checks only those exhausted candidates. Antigravity and Codex use read-only usage checks with backoff from one to fifteen minutes. A failed status read never authorizes a model call. Clients without a supported balance API retry the actual task after at least fifteen minutes, backing off to hourly. These attempts may consume quota.

Use `hl recovery list`, `hl recovery status TOPIC` and `hl recovery cancel TOPIC` from the same project. Cancellation prevents future dispatches and discards a pending answer before applying it. In-flight calls may still be billed. An interrupted waiting worker can be restarted with `hl recovery restart TOPIC` or `hl recovery revive` for all waiting jobs in this project. No OS service or login entry is installed. Keep the machine online. An interrupted in-flight job requires inspection before retry.

The worker stores the authorized goal, project paths, model identifiers, status and checkpoint digest in the operator's ledger home outside the project. One worker holds a lock per topic. Before resuming it rechecks the recorded files, revision and scope. Stale evidence, uncertain replies or failed tests with no remaining eligible candidate require review. There is no indefinite loop on ordinary test failures. Without the flag, the command keeps its previous foreground behavior.

### Working set and memory

- Checkpoints verify paths, sizes and hashes up to 1 MiB per file. Each model request includes up to eight excerpts totaling 48 KiB by default. Set `--window-kib` from 8 through 96. Up to eight extra reads can request specific files and lines. Edits are limited to visible text. Scanning and verification still read files in chunks. Excerpt budgets do not bound process memory.
- Use `hl board --memory` for the local operator editor. Long-term notes match the goal and filenames. Short-term notes follow one task. Folder notes apply to files in that directory and below. Long-term and folder notes are pinned. Short-term notes follow project retention. Other records retain their review controls.
- Sharing a new note with `hl code` requires opting in. Up to four active notes, two per layer and 500 body characters each, can be selected. Disable a layer or use `--no-memory` for one run. This preserves task progress and leaves other shared memory tools unchanged. Keep private data out of shared notes. Recent titles record selection only.

### Pin a single file manually

Choose one existing source file and one test in a trusted project. Both files are shared in full with the selected clients, including uncommitted work. The model can propose replacements only in the source. Review each diff and press y to back up the file, apply the change and run the test. The next client gets the updated files, prior summary and test results.

```bash
hl code "Finish the edge cases and fix failing tests" --file totals.py --test test_totals.py --from claude --to gemini
```

Alternatively, start with `--only claude` and continue in another process. Replace TOPIC with the printed code- identifier.

```bash
hl code "Continue the fix" --take-over TOPIC --to opencode --file totals.py --test test_totals.py
```

- Use project-relative UTF-8 paths. Pairs up to 32 KiB each retain the small-file workflow. Larger files use windows. Links, sensitive paths, ambiguous anchors, overlapping edits and stale checkpoints block writes. Keep backups in project ledger storage private.
- Python unittest and Node's built-in runner execute project and generated code locally with your user permissions. Review changes in a disposable checkout. Use `--yes` to skip confirmations only for trusted runs. `--dry-run` checks paths and routing only.
- Failed tests can pass to the next turn. A final failing test returns nonzero. Inspect `hl resume TOPIC` after conflicts, host errors or timeouts. The command does not commit or push.

## Subscribe to a topic

Use a trusted scratch project with this checkout installed. `hl discover` lists native hosts, models, live listeners and recent deliveries. Codex checks its cache first and queries the CLI catalog if the cache is empty or missing. Antigravity queries the CLI and confirms the exact model again at session start. Availability and quota can change.

`hl watch --topic checkout --idle 60` emits JSON lines with checkpoint revisions, scoped memory event metadata and listener status. Resume with `--since-revision` and `--after-seq` after processing. No model is invoked. MCP clients can inspect `handoff_status.peers` for live listeners and the last 30 deliveries. MCP tools cannot launch providers or increase the approved budget.

**Listeners can send shared topic text to a model provider and consume account quota.** Other writers in this project can trigger them. Opt in only for authorized data. Start one command per terminal after confirming exact model IDs locally.

```sh
hl listen --topic checkout --host antigravity --model gemini-4-neon-high --brief "Compute the subtotal" --limit 1 --idle 240
hl listen --topic checkout --host codex --model gpt-6-astra --brief "Check the subtotal and add shipping" --follow-up --limit 1 --idle 240
```

Once both are listening, a Codex-bound client can publish `task_handoff(task_id="checkout", revision=0, summary="37 units at 23 each, shipping 16", files=[])` on a fresh ad-hoc topic. The sender skips its own update. Antigravity appends a reply. Only a listener with `--follow-up` can respond to this first automatic reply. The second automatic reply ends the chain. Either host can take either role.

- All writers must use the new version. The foreground listener defaults to one response and 60 idle seconds. Stop the process to unsubscribe. There is one live worker per host and topic. An offline listener never bills for missed events on restart.
- Only new checkpoints on undirected ad-hoc topics wake models. Formal tasks, operator directions, pending questions, restores, private notes and standalone memory updates cannot trigger calls. Use watch and task_resume for memory catch-up.
- By default the host receives a text packet with topic ID, current shared summary, progress and revision metadata. Replies add up to 1,200 characters subject to the 4,000-character checkpoint limit. They cannot approve work or supply a command. Host sign-in and data policies still apply.
- The latest queued version wins. A late reply cannot overwrite newer work. Inspect the host receipt and history for uncertain outcomes before considering a new submission. The returned flag records a structured response and done confirms its write. No blind retries.

### Durable schedules

Review the [example plan](peers.zh-CN.md#多任务常驻调度) outside the trusted project. Run `hl authorize --plan ../peers.json`, then `hl guard --plan ../peers.json --approval <ID>`. Use `hl control --approval <ID> --action status` in a second terminal. Actions include `pause`, `resume` and irreversible `revoke`. Only trusted operators should control the CLI, host and database. An approval binds the exact plan and project. Writers can trigger calls. Local database write access is a trust boundary.

- Each plan shares an atomic attempt limit (`calls`), JSON input character limit (`chars`, excluding host instructions and output), concurrency cap (`parallel`) and expiry in seconds (`ttl`, at most seven days). Each route also has a `limit`. These limits do not estimate money or tokens. In-flight calls can still cost money after revocation. Paused plans queue events. Revocation prevents further dispatch and publication.
- The default `head` context sends the current checkpoint. Choose `task` to include earlier same-topic history and active task memory. Choose `shared` to also include up to five pinned project entries with 1,200 body characters in total. History considers 100 recent versions within 20,000 characters. Task memory uses up to 200 entries and 80,000 characters. Check `omitted_memory`, `omitted_history` and truncation flags. Never put private data in shared records.
- Events after approval queue offline. The newest revision wins. A foreground guard restarts a crashed worker up to three times. An external service manager can run `hl supervise` with the same arguments. Restarting the guard reuses the original quota and staged replies. No service or autostart entry is installed. Use revoke to unsubscribe. Transient `listen` grants expire with the lease after a crash.
- `staged` means a validated reply is durable. Recovery only commits the saved answer. Changes to memory, checkpoint revision or permission fence stale replies. If a process dies before staging, inspect the provider receipt for `uncertain` attempts. No automatic resubmission.

### Opt-in background operation (`hl service`)

Package installation, MCP server startup (`hl serve`), and ordinary CLI commands never install services or touch login startup items. When an operator explicitly opts in for an approved durable schedule, `hl service` manages a local user-level service bundle (under `~/.handoff-ledger/services/<name>` or `--home`) and generates a portable unit definition (`systemd --user` on Linux, `launchd` LaunchAgent on macOS, or Task Scheduler XML on Windows):

```sh
hl service install --name nightly --plan ../peers.json --approval <ID>
hl service start --name nightly
hl service status --name nightly
hl service stop --name nightly
hl service restart --name nightly
hl service disable --name nightly
hl service remove --name nightly          # add --revoke to also revoke the approval
```

- **Opt-in autostart.** Omitting `--autostart` stages the unit file inside `~/.handoff-ledger/services/<name>/units/` without writing to any OS startup folder. Passing `--autostart` writes only to the user-level unit directory (`~/.config/systemd/user/`, `~/Library/LaunchAgents/`, or `--unit-dir`) and prints the explicit OS enable/disable/remove commands (`systemctl --user`, `launchctl`, or `schtasks`).
- **Disable and remove.** Run `hl service disable --name <name>` to delete the user-level autostart unit file while keeping the service record, or `hl service remove --name <name>` to stop the background worker and remove both the autostart unit and service directory (after running the printed OS unregister command if you registered it with `systemctl`, `launchctl`, or `schtasks`).
- **Safety across restarts and reboots.** Each start/restart re-verifies the bound project, plan SHA-256, remaining call/character budget, expiry, and revocation before launching. A kernel-backed lock file plus SQLite lease fence enforce single-worker ownership; staged replies recover without re-calling providers; `uncertain` deliveries block blind replay; revoked approvals refuse to start with zero model calls.

### Optional shared token allowance

Add `"tokens"` to a schedule plan, optionally with `"token_output_reserve"` (default 400). Each dispatch atomically reserves the task JSON estimate plus the output reserve against the shared approval. If the next reservation exceeds the remaining allowance, the plan pauses with `pause_reason`; it consumes no call or character quota for that blocked dispatch. Only the operator can add allowance with `hl control --approval <ID> --action add-tokens --tokens <N>`, then `--action resume`. Restart with the original plan and approval ID after a top-up.

`hl usage [--topic <topic>] [--approval <ID>]` reports peer and task totals, separating provider counters from `utf8_bytes_div_4_ceil` estimates. Missing provider counters remain `null`, distinct from zero; partial provider totals cover only measured dispatches. Complete counters settle once. A valid answer with missing counters settles using estimates for missing fields (`partial_estimate`, or `estimated` if all counters are absent). Known cache counters are retained: `cached_input_tokens` is an input subset, even if an equal `cache_read_tokens` alias is also supplied. Standalone `cache_read_tokens` defaults to disjoint input unless `cached_included_in_input` is explicitly true; `cache_write_tokens` is disjoint. Included cache usage is a lower bound when the input total is missing. An uncertain outcome retains the entire reservation across restarts and is not automatically retried. Unknown local output makes the estimated total `null`, with `partial` and an unknown-output count.

**Coverage:** accounting currently covers topic listeners (`listen`, `guard`, `supervise`), not `team` runs or independent host calls, manual CLI/IDE sessions or external retries. Bundled host adapters return text only; provider counters require a responder returning `ReplyWithUsage`. Input estimates cover task JSON only, output estimates cover validated summaries only, excluding host instructions, operator briefs and hidden output. The output reserve does not cap host generation. These estimates are operational guidance, not exact billing control. Run `python -X utf8 examples/token_budget_demo.py` for synthetic offline usage, concurrent reservations, missing metrics and duplicate replies.

### Read omitted context on demand

In `task` and `shared` mode, packets include `omitted_memory_refs`,
`omitted_history_refs` and (for shared project pins) `omitted_project_refs`.
Each reference identifies the source, exact scope, source version and omission
reason. References cover omitted entries and compacted/truncated content. Each
reference list is bounded to 100. The integer fields
`omitted_memory_refs_truncated`, `omitted_history_refs_truncated` and
`omitted_project_refs_truncated` count additional source references not listed,
including compacted/truncated sources. A positive count means incomplete reference
coverage: this listener cannot page the reference list or read unlisted sources.
History references are relative to the packet's exact topic, never a sibling topic.

Use existing scoped manual reads when references are missing:
`task_resume(task_id="north", after_seq=0)` pages task memory using
`task_memory.next_seq`; fetch a clipped record with
`memory_search(task_id="north", entry_id="...", stage="active")`.
For history, use `task_handoff(task_id="north", history=true)` with `before`
for older pages, then `at_revision` for the selected record. These are separate
manual reads under the client's existing permissions, not extra listener powers.
Project records use `memory_search` without `task_id` only where project sharing
is already approved. These APIs do not make every omitted source automatically readable.

The Codex and Antigravity listener adapters accept either the usual
`{"summary":"..."}` or one bounded request:

```json
{"read_omitted":{"ref":"memory:<entry-id>","cursor":0,"size":1200,"query":"marker"}}
```

`size` is 1–4,000 source characters (default 1,200). `query` is an optional
case-insensitive literal search of up to 200 characters. Memory/pin cursors,
`next_cursor` and `next_match` use original body character offsets. History refs
and pages have `text_format="handoff_json"`: the source text is the deterministic
JSON record containing `revision`, `author`, `summary` and complete `progress`.
History `chars`, searches and cursors address that JSON text, including JSON
escapes; pages may split the JSON and can be concatenated in cursor order.
The next invocation
receives the original packet plus `omitted_reads`, with source versions and
bounded excerpts. The listener binds requests to references it actually emitted;
the model cannot change topic, context mode, revision or budget. `head` does not
allow these requests. Private stores are never opened.

Each continuation rechecks memory freshness, checkpoint revision, listener lease
and operator approval before dispatch. Its full serialized packet also passes the
same validation as the initial packet, including credential/private-key rejection,
before charging the plan or invoking the host. A rejected continuation does not
consume another plan call or input charge. Every host invocation consumes one of the
existing plan `calls` and route `limit`; allow at least two for one read followed
by an answer. All JSON sent, including repeated packet data and prior pages,
counts against plan `chars` and a cumulative 150,000-character delivery ceiling.
Fixed host instructions and output are excluded, as with other listener calls.
Exhausted budgets, changed/withdrawn sources and revoked approvals stop the
delivery without publishing a partial reply or automatically retrying it.

For trusted Python integrations, `OmittedContextReader` snapshots source versions
and maintains a cumulative budget. Pass the already-sent JSON size as
`initial_input_chars`, and use `charge_input` for other/repeated input. Standalone
`read_omitted` is only a single-page primitive: its caller must maintain the
remaining budget and freshness guards. Neither API is an MCP tool or a persistent
cross-process authorization. Run `python -X utf8 examples/omitted_context_demo.py`
for synthetic oversized memory/history retrieval; the offline listener tests also
exercise the production host adapter.

## Peer projects

Use a trusted disposable project. `hl team --goal "Design a small inventory policy and worked examples" --calls 10 --chars 250000` explicitly sends the goal and this run's shared content to local Codex and Antigravity model clients. Defaults are gpt-6-astra Low and gemini-4-neon-high. Use `--codex-model` and `--antigravity-model` for exact overrides. Only the CLI starts providers. Calls and JSON input characters are capped for the entire project, excluding fixed protocol instructions and output. These limits are not a price estimate. Approvals expire after 24 hours.

The goal hash selects the initial proposer. Peers split 2–5 composable outputs, negotiate exclusive claims, deliver in parallel, cite exact excerpts and review each other's versioned artifacts. Counteroffers require explicit agreement. A challenge sends the disputed item back to its owner. Both peers then review the assembled result again. Repeated disputes at version three require operator intervention. A peer-reviewed result still needs independent acceptance. The runner never executes artifacts.

Inspect `hl team-status --run ID` or retrieve a published round with `--revision N`. Pause, resume or revoke with `hl control --approval ID --action pause` (or resume, revoke). Restart an authorized run with identical arguments plus `--resume ID`. Completed staged batches publish without reinvocation. Inspect host receipts before considering a fresh run after an incomplete or uncertain turn. The original attempt stays charged.

For external clients add `--manual`. Use one trusted server per role with `serve --agent codex` or `serve --agent antigravity` and no instance flag. Discover runs via `handoff_status.teams`, inspect `team_read(run_id)`, then return the requested object with `team_submit(run_id,revision,answer)`. Manual mode meters accepted submissions only. The project database and client launch bindings require trusted local users. Keep private data out of shared goals and artifacts.
