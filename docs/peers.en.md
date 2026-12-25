# Local notifications and opt-in model listeners

Use a trusted scratch project with this checkout installed. `hl discover` lists native hosts, models, live listeners and recent deliveries. Codex uses its local CLI model cache. Antigravity queries the CLI and confirms the exact model again at session start. Availability and quota can change.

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

## Peer projects

Use a trusted disposable project. `hl team --goal "Design a small inventory policy and worked examples" --calls 10 --chars 250000` explicitly sends the goal and this run's shared content to local Codex and Antigravity model clients. Defaults are gpt-6-astra Low and gemini-4-neon-high. Use `--codex-model` and `--antigravity-model` for exact overrides. Only the CLI starts providers. Calls and JSON input characters are capped for the entire project, excluding fixed protocol instructions and output. These limits are not a price estimate. Approvals expire after 24 hours.

The goal hash selects the initial proposer. Peers split 2–5 composable outputs, negotiate exclusive claims, deliver in parallel, cite exact excerpts and review each other's versioned artifacts. Counteroffers require explicit agreement. A challenge sends the disputed item back to its owner. Both peers then review the assembled result again. Repeated disputes at version three require operator intervention. A peer-reviewed result still needs independent acceptance. The runner never executes artifacts.

Inspect `hl team-status --run ID` or retrieve a published round with `--revision N`. Pause, resume or revoke with `hl control --approval ID --action pause` (or resume, revoke). Restart an authorized run with identical arguments plus `--resume ID`. Completed staged batches publish without reinvocation. Inspect host receipts before considering a fresh run after an incomplete or uncertain turn. The original attempt stays charged.

For external clients add `--manual`. Use one trusted server per role with `serve --agent codex` or `serve --agent antigravity` and no instance flag. Discover runs via `handoff_status.teams`, inspect `team_read(run_id)`, then return the requested object with `team_submit(run_id,revision,answer)`. Manual mode meters accepted submissions only. The project database and client launch bindings require trusted local users. Keep private data out of shared goals and artifacts.
