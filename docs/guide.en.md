[Back to the README](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.en.md) · [简体中文](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.zh-CN.md)

# Client setup and review guide

## Quick start

Use `hl run "goal"` for a draft and review with signed-in clients. Model quota applies. [Automatic handoff and limits](peers.en.md#one-command-handoff)

Try `hl board --demo` offline. Each `hl go "goal" --board` starts a manual team for bound Codex and Antigravity clients (12 turns, 300,000 characters, 24 hours). No model launches.

Use `hl go` to return or `hl go --topic TOPIC` to recheck a handoff. Review warnings first. `hl board` initializes local storage if needed. Keep its loopback URL private. Ctrl+C stops it.

## Choose a workflow

- [Resume and append to a checkpoint](#independent-readers-and-concurrent-writers) to hand work between clients.
- [Watch a topic or schedule listeners](peers.en.md) for metadata notifications or authorized model wake-ups.
- [Run a peer project](peers.en.md#peer-projects) for negotiated claims and cross-review. Use `--manual` to avoid launching hosts.

Install in a fresh virtual environment with `python -m pip install --upgrade handoff-ledger-mcp` and check `hl team --help`. Pass `--installed` to `hl config` to keep both clients on that environment.

## Independent roles in one harness

With 0.8.0 installed, generate a separate config per worker from the same working tree.

For temporary workers, run `hl --project . serve --agent codex --isolated-instance` per process; private notes and context clear on normal exit (save shared progress with `task_handoff` first). Use `--instance` when private notes must survive restarts. A shared stdio connection has one identity and cannot separate subagents; host permissions still govern direct file access.

```console
hl --project . config --installed --format codex --agent codex --instance author --archive-task login
hl --project . config --installed --format codex --agent codex --instance reviewer --archive-task login
```

Give each worker only its own stdio connection and check `handoff_status` (same project, distinct identities). An instance is a stable local partition (keyed by project, home, agent, instance), not authentication; worktrees use separate ledgers by default.

- Keep drafts in `private_note`; share progress via `task_handoff` and verify with `task_resume`. Preview `memory_feed(reader_id="inbox", advance=false)`, then acknowledge with `ack_seq=<next_cursor>`; deduplicate retries by `event_id` (legacy default advances on read).
- `--archive-task` binds `capture`, `compress`, `search`, `expand` and `status` to one task (other IDs fail; unbound named instances require `task_id`; legacy unbound clients keep project-wide queries). Tasks and project memory stay shared.
- Operator direction takes precedence. Brief and resume include up to five active decisions/agreements, five pins and three keyword matches (each body <=400 chars; zero budget keeps decision IDs/titles; `see_pin` avoids duplicates). Use `memory_search(entry_id=...)` for full records, or `memory_search(decisions_only=true, limit=5, offset=0)` when `decisions_omitted > 0`.
- Duplicate/conflict hints are advisory. `hl memory report` inspects counts and reads (nonempty does not prove adoption). Operators can export vetted entries with `hl memory export ENTRY_ID --pool public` (refuses overwrite; public pool under home, local under project, parent by project name) and reuse as candidates via `hl memory reuse entries/ENTRY_ID.json --pool public`, then review with `hl memory list --stage candidate` and `hl memory approve ENTRY_ID`.
- Run `python examples/roles_demo.py` to test four concurrent workers offline.

### Revise an active decision (source build)

If a build command changes, propose a new entry with the same title and kind. Review and approve it first. Both versions may coexist until an operator deliberately supersedes the old one.

1. Run `hl memory list --stage active`. Compare the scope, kind, title and body of both entries and note each `id` and `seq`.
2. Substitute the reviewed IDs and sequence numbers below, old entry first.

```console
hl memory supersede OLD_ID NEW_ID --old-seq 12 --new-seq 18
hl memory list --stage superseded
```

Both entries must be active in the same scope, with the same kind and title (ignoring case and extra whitespace) and different bodies. Review again if either version or its evidence changes. The old entry loses its pin and leaves active recall. Its original text and `superseded_by` link remain available in history. To reintroduce an earlier decision, propose and approve it again. Only the operator CLI exposes this action.

## Try it without an AI account

You need Git and a Python 3.10+ virtual environment with SQLite FTS5. Unzip the [source archive](https://github.com/Klika-Wong/handoff-ledger-mcp/archive/refs/heads/main.zip) and run these commands in the directory containing `pyproject.toml`.

```sh
python -m pip install .
python examples/handoff_demo.py
python examples/direction_demo.py
```

Two independent MCP stdio processes share a temporary Git working tree. The script changes one file between sessions and prints both receipts. Look for `PASS` and `"changed": ["src/auth.py"]` in the result. Your code and client settings stay untouched.

The only direct Python dependency is the official MCP SDK (`>=1.30.0,<3`). No Docker, vector database or embedding API is needed.

The second demo uses two workers and three checkpoints. Only the added file requires a decision after setup. The demo simulates the operator through the CLI. [Try the direction workflow](#operator-direction-and-autonomous-work).

## Connect two clients

Already ran the demo? You’re ready to generate the snippets. To install the tools from [PyPI](https://pypi.org/project/handoff-ledger-mcp/) without the demo, run `python -m pip install handoff-ledger-mcp` in a virtual environment.

Starting in 0.1.1, MCP clients can launch the local server with `uvx handoff-ledger-mcp` or `uvx handoff-ledger-mcp serve`. In a terminal, both commands wait for MCP requests on standard input. Use `hl --help` for CLI help. To keep private notes separate, configure each client with its own arguments, such as `serve --agent claude-code` and `serve --agent codex`.

Run the command for each client in the environment you installed into. **These commands print configuration snippets.** Merge the named server into your existing `mcpServers`, `mcp` or TOML table, preserve other servers, then restart the client or reload its MCP configuration.

| Client guide | User configuration | Generate a local snippet |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/mcp) | `~/.claude.json` | `hl config --installed --agent claude-code --format claude-code` |
| [Codex](https://developers.openai.com/codex/mcp/) | `~/.codex/config.toml` | `hl config --installed --agent codex --format codex` |
| [OpenCode](https://opencode.ai/docs/config/) | `~/.config/opencode/opencode.json` | `hl config --installed --agent opencode --format opencode-v2` |
| [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) | `~/.gemini/settings.json` | `hl config --installed --agent gemini-cli --format gemini-cli` |
| [Cursor](https://cursor.com/docs/context/mcp) | `~/.cursor/mcp.json` | `hl config --installed --agent cursor --format cursor` |

`--installed` uses the absolute path to this environment’s Python. Keep the environment in place. If `hl` is missing from PATH, substitute `python -m handoff_ledger_mcp`. Omitting `--installed` generates a `uvx` launcher that requires the package to be available on your package index.

**Check the binding first.** Ask both clients to “Call `handoff_status` and show only the project path and agent name.” The project paths should match. Each process walks up from its startup directory to the nearest Git root, falling back to the startup directory. Separate clones and worktrees have separate ledgers. If a host starts elsewhere, run this from the intended repository root and use the result in that project's settings.

```sh
hl --project . config --installed --agent codex --format codex
```

## Make your first handoff

In a practice repository, create an unignored `demo.py` containing `ttl = 60`. Use a fresh topic name for each run. This example uses `ttl-demo`.

**1. Send this to the first agent.**

> Call `task_handoff` with `task_id="ttl-demo"`, `revision=0` and the summary “TTL is 60. Check the tests next.” Show me the paths you recorded.

**2. Confirm that `demo.py` is listed. Change 60 to 90 and save the file.**

**3. Open the same repository in your other client and send this.**

> Read `task_handoff(task_id="ttl-demo")` without a summary. Tell me which files changed or went missing. Leave the code alone for now.

Look for `demo.py` under `changed`. The note still says 60, so the next agent knows to open the file before relying on it.

To update a note, pass its last read `revision`. On conflict, read again and merge your notes. This protects the note from stale writes. It does not lock source files.

**Check `verified` first.** If the receipt covers only part of the selection, check the skipped paths even when every recorded file matches.

## Optional strict review

Use a clean working tree for tasks with an explicit scope. All listed files must already exist.

1. Ask your agent to draft a task. “Use `task_propose` to set the TTL to 120. Allow only `demo.py` and require `ttl == 120` for acceptance. Wait for approval before editing.”
2. In that repository, run `hl approve`. Check the warning about existing changes outside the list, including untracked files. Read each draft and press **y** to capture file hashes and the current Git HEAD. The same command also presents pending memory proposals.
3. The worker calls `task_claim`, edits the files and calls `task_submit`. Only a successful claim returns the credential needed to submit. Keep it out of notes and logs.
4. Run `hl review`. Inspect the approved paths, hash changes since approval, staged and unstaged stats, untracked paths and net committed changes. Review the actual diff and run the acceptance checks yourself. Choose **y** to accept, **n** to block or **s** to defer.

Acceptance rechecks submitted bytes and scope, including for `--yes` and explicit verdicts. Git inspection failures or changes outside the list prevent acceptance. Unrelated pending edits count too. Inspect them separately and retry review in a clean scope. A blocked task can be requeued with `hl recover` if its original baseline still matches. Otherwise propose a fresh task.

## Test a handoff with two clients

We welcome reports from Claude Code with direct Anthropic sign-in, Codex, Gemini CLI, OpenCode and Cursor, especially on macOS and Linux. **A failed handoff is useful too.** Use an account you already have, or run the local checks without an account. Maintainers review the steps and evidence before adding a verified client pair.

### Local checks

In a fresh Python 3.10+ virtual environment, run the following commands from the branch under test. Record the commit. Install this checkout so both clients use the candidate build.

```sh
git rev-parse --short HEAD
python -m pip install .
hl doctor
python examples/resume_demo.py
```

`hl doctor` reports the detected project, storage access hints, Git and SQLite FTS5. Two local MCP processes in a disposable repository check tool discovery, project binding, handoff persistence, file drift and stale writes. A failed check returns a nonzero exit code. A local pass leaves external client support unverified.

### Reuse findings between agents

```sh
python -X utf8 examples/finding_reuse_demo.py
```

Two local ledger connections stand in for two agents using synthetic files and no model account. Agent A shares one finding per source with `context_share`; Agent B sees both in `task_resume`, then one source changes and B re-reads only the changed file.

- **Freshness only.** A matching hash keeps a finding in `evidence` while its source, brief and task scope stay unchanged—never peer review, independent verification or operator approval.
- **Explicit live vs. recheck separation.** `evidence` holds up to 3 valid claims (`status="valid"`, `freshness="source_unchanged"`, `verification_status="agent_claim"`). Invalidated claims move to `evidence_recheck` (`status="recheck"`, `freshness="stale"`, `recheck_reason`) and add `evidence_recheck_required` to `warnings`. Retracted findings leave both lists.
- **Multi-source & directed topics.** `context_share` accepts optional `supporting_read_ids` (up to 3 extra receipts from the same task/topic and agent) and works on active formal tasks and directed topics.

### Try the handoff

1. Run `python examples/client_fixture.py`. Open the same printed directory in both clients. In that directory use the same virtual environment to generate the two configs described above. Use `hl --project . config --installed` with the appropriate format and distinct `--agent` names. Reload both clients. Check the project and agent in each `handoff_status` response.
2. Replace `<ID>` in the prompts with the printed task ID. Give A the first prompt and check its tool receipts. Keep its chosen marker out of B's prompt.
3. Change 60 to 90 in `sample.py` only. Give B the second prompt in a fresh session.
4. Confirm that B found A's marker, `queued` and `receipt.changed = ["sample.py"]`. Now change 60 to 90 in `policy.md` too. On a fresh `task_resume` call the old finding should disappear from `evidence`. Remove the temporary client config and fixture when done.

**A**

> Use only Ledger tools. Call context_plan for task <ID>. Use its file and brief hashes with context_window to find TTL. Share the TTL and a short fictional marker of your choice with context_share using the window read_id. Write task_handoff for the same ID with revision 0, summary "Check implementation" and files ["sample.py"]. Do not claim the task or edit files.

**B**

> Only call task_resume for task <ID>. Report the marker in the peer finding, the task state and any changed files. Identify missing fields instead of guessing.

[Report a client test](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?title=%5BClient%20test%5D%20) or comment on the matching PR. Please include the following details.

```text
Commit, OS, Python and MCP SDK versions
Client versions and model names if used
Last successful step (connection, tool call, model handoff, stale finding removed)
Expected and observed result, minimum reproduction steps, sanitized error
```

Omit credentials, raw logs, config files, personal paths and real project content. To propose a fix, fork the project and submit a PR with a regression test and the result after your change. Maintainers review changes before merging.

## How the new tools handle context

Start with `direction.scope` and `recommended_action` from `task_resume`. A pending proposal leaves the current scope intact. Save using both `revision` and `direction.revision` when directed. Recheck earlier results after a direction change even if the files match. Use `task_handoff` to read the full check reports. If `warnings` includes `context_unavailable`, inspect the source routes before relying on missing evidence.

- For quick topics, follow the operator’s `direction.scope`. A proposal in `direction.pending` awaits a decision. Agent-reported `progress` cannot expand scope. Check `check_freshness` and `recheck_reasons` before relying on previous results.
- Only `handoff_status`, `task_get` and `context_plan` carry read-only hints. Resume and document reads may append audit records. Server startup may initialize the ledger. Enforce permissions in the host.
- `task_resume` works on quick topics and formal tasks. It includes the full handoff summary and rechecks receipts. Submission and independent review each have a 600-character preview with a full-record tool. It never starts or retries work. Accepted files can subsequently change.
- `context_window` reads sources routed to active formal tasks and directed quick topics. It accepts 1–1200 characters (default 600) and a literal query up to 160 characters that fits the window. Cursors count Unicode code points after newline normalization. Line numbers start at one. The dual hash check and 32 KiB source limit of `context_read` still apply.
- `context_window` and `context_read` return `excerpt_sha256`. Pass `held_excerpt_sha256` only while holding that exact text to get `unchanged: true` (`bytes: 0`, no `text`) when task, route and source match; omit it to force a full read. `returned_bytes` counts compact UTF-8 JSON (excluding MCP framing); `excerpt_bytes` and `full_excerpt_delivered` report excerpt delivery. Run `python -X utf8 examples/unchanged_excerpt_demo.py` for per-step counts.
- A bound `--agent` may call `context_share` with its own nonempty window receipt (plus optional `supporting_read_ids`, up to 3 extra receipts), sending <=240 non-sensitive chars or `""` to retract. Each task keeps 32 shareable receipts, up to 3 live claims in `evidence`, and stale claims in `evidence_recheck` (`recheck_reason`, `applicable_revision`, `verification_status="agent_claim"`). Agent names are local labels; verify sources before acting.
- Pinned project entries deduplicate by title/body (`also_ids` preserves duplicates). `task_resume` and `project_brief(question=...)` allocate 240, 600 or 1200 body characters by task complexity; optional `remaining_chars` caps this at a quarter of remaining space (characters only).

## Troubleshooting and reference

<details>
<summary>Receipt fields and Git errors</summary>

Use **`verified`** when deciding whether the entire selection still matches. It requires a nonempty, complete receipt with no missing or changed paths. Check the paths themselves to make sure the intended files were selected.

| Field | Meaning |
|---|---|
| `coverage` | `complete`, `partial`, `empty` or `unknown` for older or unreadable evidence. Coverage describes the original selection, even if files later change. |
| `source` | Git discovery, an explicit list or a diagnostic such as `non_git` or `git_unavailable`. |
| `detected_files`, `recorded_files`, `truncated` | Compare candidates with captured files. Automatic capture stops after 30 eligible paths. |
| `skipped_reasons`, `skipped_sensitive` | Counts by reason and up to 30 filtered sensitive paths. Check for unsupported types, files over 1 MiB, deleted paths and conservative name filters such as `session` or `token`. |
| `unchanged`, `changed`, `missing` | Current state of recorded files. The legacy `ok` flag alone cannot establish full coverage. |

Git discovery includes staged, unstaged and non-ignored untracked paths. It cannot fingerprint a file already deleted at handoff. On a clean tree or outside Git, pass `files=["src/auth.py"]` to select existing files. More than 30 distinct explicit paths are rejected before writing. Split large handoffs into separate topics. New files created after handoff do not appear in the old receipt.

If automatic discovery fails, read `git_error` and `git_hint`. The codes distinguish missing Git (`git_missing`), repository ownership (`ownership`), permissions (`permission`), timeout (`timeout`), a non-Git directory (`non_git`) and other failures (`unavailable`). Run `git status` as the same user in the bound directory. For an ownership mismatch, run both clients as the repository owner. Do not disable Git ownership checks globally.

</details>

<details>
<summary>Codex cancels tool calls in non-interactive sessions</summary>

First try `handoff_status`. If `codex exec` cancels the tool because it cannot prompt for approval, generate a [Codex MCP configuration](https://developers.openai.com/codex/mcp/) for a trusted test project.

```sh
hl --project . config --installed --format codex --codex-batch
```

Use the generated table in that project's trusted configuration instead of adding a duplicate server. This opt-in enables only `handoff_status`, `task_handoff` and `task_propose` without prompting. It permits writing handoff notes and drafting tasks. It does not grant shell access, claim, submit or approve tasks. Omit the flag for ordinary interactive use. The generator only prints TOML.

</details>

<details>
<summary>Staged files, batch exit codes and review limits</summary>

**Check what will be committed.** For approved paths already staged, review compares the Git index blob with the working file after Git’s clean filters and line-ending normalization. Conflicting staged content and staged deletions block acceptance. Inspect `git diff --cached` and `git diff`, then reconcile the index and retry. Review never stages your edits. Unstaged edits can pass review but still need to be staged before a normal commit.

**Automation.** Batch `hl review --yes` reports JSON. Exit **3** means at least one task was skipped. Other tasks may already have been accepted. Inspect `accepted`, `skipped` and `issues`. Exit **0** means nothing was skipped, including when there were no pending tasks. Check the expected ID in `accepted` if the job requires a particular task. Command failures return **1** and invalid arguments **2**.

This is a review gate. It cannot restrict a worker's filesystem or terminal permissions, see ignored untracked files, or identify who changed a file. Outside Git, review checks only listed hashes. Older tasks without a saved Git HEAD lack a committed-change comparison. MCP exposes no approval tool. Restrict terminal access separately if you require human-only approval.

</details>

<details>
<summary>All tools, memory and storage</summary>

| Purpose | Tools |
|---|---|
| Inspect and hand off | `handoff_status`, `project_brief`, `task_handoff`, `task_resume` |
| Formal tasks | `task_propose`, `task_get`, `task_claim`, `task_submit` |
| Read hash-pinned sources from PROJECT_CONTEXT.md | `context_plan`, `context_read`, `context_window`, `context_share` |
| Archive original blocks and caller-written summaries at tiers 0–3 | `context_capture`, `context_compress`, `context_search`, `context_expand`, `context_status` |
| Propose, search and follow project memory | `memory_propose`, `memory_search`, `memory_feed`, `shared_catalog` |
| Notes partitioned by project and agent name | `private_note`, `private_recall` (requires `--agent`) |

`hl handoff` exports a formal task snapshot. Read quick topics with `task_handoff`. To import project instructions, run `hl memory discover`, inspect the sources, then `hl memory import --all` and `hl approve`. Project memory uses append-only JSONL and a rebuildable SQLite FTS5 index. Use `context_expand(recursive=True)` to retrieve preserved source blocks.

The default `.handoff-ledger/` directory creates its own Git ignore rule if absent. Check existing rules and custom locations before committing. File receipts contain hashes and metadata. Notes and archived content are stored locally as text. Some suspected credentials are filtered, but keep secrets out of all inputs.

Set global options before the subcommand. Use `--project` for binding, `--exchange-dir` and `--memory-dir` for project-relative storage, and `--home` for private notes and pools. Storage variables are `HANDOFF_LEDGER_EXCHANGE_DIR`, `HANDOFF_LEDGER_MEMORY_DIR` and `HANDOFF_LEDGER_HOME`.

</details>

[Model Desk Workbench](https://github.com/Klika-Wong/model-desk-workbench) · [MIT License](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/LICENSE) © [Klika-Wong](https://github.com/Klika-Wong)

## Resume without repeating the whole task

Set the scope and the acceptance checks once. Let the worker choose an implementation, run permitted tests and retry inside that scope. Put a question in the checkpoint only when the operator must choose a direction, expand access or change the acceptance criteria. A note cannot approve a task.

From a scratch Git repository with a file called `demo.py`, save one note using the installed CLI. In PowerShell or a POSIX shell:

```sh
echo '{"summary":"TTL implementation in place","files":["demo.py"],"progress":{"next":"Check the boundary case","attempts":"Cache reset did not help"}}' | hl checkpoint ttl
hl resume ttl
hl resume ttl --history
hl resume ttl --at 1 --markdown
```

Use `hl resume` for the most recently saved topic, `--history --before 51` for an older page and `--markdown` for a readable report on standard output. Inspect reports before sharing. Historical reads never restore files. The old `hl handoff` project snapshot and `hl recover` task controls retain their previous meanings.

To record a test, run it in your own authorized environment and save a new checkpoint. Use the last revision and the fingerprint returned **before** the test. Include the same selected files. For example, call `task_handoff` with the following fields after substituting the actual values.

```json
{
  "task_id": "ttl",
  "revision": 1,
  "summary": "Tested TTL behavior",
  "files": ["demo.py"],
  "expected_fingerprint": "<fingerprint from revision 1>",
  "progress": {"done": "Updated TTL", "pending": "Check integration"},
  "checks": [{"command": "python -m unittest", "exit_code": 0, "result": "Example only"}]
}
```

For the CLI, omit `task_id` and `revision` from JSON and pipe it to `hl checkpoint ttl --revision 1`. Every checkpoint is a complete new note. Omitted checks do not silently carry forward. The server stores commands as text and never executes them. Do not include sensitive arguments or raw logs. Check records are self-reports, not proof of execution. A zero exit code means reported pass, nonzero means failure and null means not run. Without an expected fingerprint, results bind to the saved state only. A fingerprint match does not cover unlisted files, the environment or changes made and reverted between observations.

Read a topic using `task_handoff(task_id="ttl")`. Pass `history=true` for the latest 50 revisions, `before` to page, or `at_revision` to inspect an older one. The server rechecks the selected files and Git HEAD. A changed HEAD or missing, changed or incompletely recorded files can invalidate the snapshot even when the old report says passed. The original outcome remains visible. `recheck` means verify again within scope. `ask_human` flags a decision or formal review. `claim_first`, `check_owner`, `history_only` and `closed` are never instructions to edit. No advice confers permission. In non-Git directories only explicit file receipts can be checked.

On first open, the history table imports the last available note for each old topic. Earlier overwritten versions cannot be recreated. Back up the closed local ledger before upgrading. History is append-only through this application, not tamper-proof against someone controlling the database.

## Operator direction and autonomous work

Since 0.3.0 you can set a direction once per Quick Mode topic. Other topics require no setup. Strict tasks keep their own approval, claim and review process.

In a scratch project containing `ttl.py`, the operator runs the following commands.

```sh
hl direct ttl-fix --goal "Set TTL to 90" --file ttl.py --accept "Keep public API"
hl direction ttl-fix --plan ttl.py --plan test.py
```

The worker chooses the implementation, debugs and retries local tests independently. Continue on `plan.in_scope` files while holding changes to `plan.outside`. Paths are exact, case-sensitive and project-relative. New files can be named before creation.

1. Read `task_handoff(task_id="ttl-fix", planned_files=["ttl.py", "test.py"])`. The plan check is optional and read-only. On each save send both the latest checkpoint revision and `direction.revision` as `direction_revision`.
2. Propose a change only when the goal, files or acceptance criteria need to change. Supply a full replacement for one field. Use a string for goal or a list for files or acceptance. For example, the first MCP save might look like this.

```json
{"task_id":"ttl-fix","revision":0,"direction_revision":1,"summary":"Checked implementation","files":["ttl.py"],"proposal":{"field":"files","proposed":["ttl.py","test.py"],"reason":"Cover a missing case","risk":"Adds a test file"}}
```

3. The operator finds pending topics with `hl status`, compares the current and proposed values, reason and risk with `hl direction ttl-fix`, then runs `hl decide ttl-fix accepted --revision 2 --reason "Add boundary test"`. Use `declined` to keep the old direction. Always use the actual pending revision. Bulk task approval cannot resolve a proposal.
4. Other agents re-read the topic. Pending changes never broaden the scope. Routine work can continue, recording open implementation issues in `progress.pending`. After acceptance, recheck and capture a fresh baseline. Use `hl direction ttl-fix --history` for the last 50 direction events and `--before` for earlier pages. If nothing is pending, the operator can replace the direction with a complete `hl direct` command and the current `--revision`.

For CLI saves, pipe the same JSON without task_id and revision to `hl checkpoint ttl-fix --revision 0`. File receipts may cover other files for context. They confer no permission. Direction checks are advisory outside the ledger and never authorize deletion, external actions or publication. Keep controller CLI and database access separate from worker permissions in the host. Actor labels are attribution only. Avoid mixed-version writers on directed topics.

## Independent readers and concurrent writers

Two clients can follow a task without forwarding chat transcripts. Each keeps its own two positions per project and topic. The host controls model selection, scheduling and permissions.

- Start with `task_resume(task_id="checkout", since_revision=0, after_seq=0)` on an existing topic. The latest handoff summary is complete. Process each page before advancing `changes.next_revision` and `task_memory.next_seq`. Follow each stream until its own `has_more` is false. Each call returns up to three historical checkpoints and up to 20 current task memory records with a shared 12,000-character body budget. Inspect `changes.unavailable` for missing legacy revisions. Fetch a clipped item with `memory_search(task_id=..., entry_id=..., stage=...)`. Use the task feed when every intermediate event matters.
- Bind candidates with `memory_propose(task_id="checkout", kind="fact", title="Batch", body="Batch QA2026A1", identifiers=["QA2026A1"])`. Use the same task ID in `memory_search` and `memory_feed`. Omit it for project records. Scope helps prevent accidental mix-ups. Clients in the same project can still ask for another task explicitly. Candidate facts remain unapproved.
- Cite a scoped candidate or active record in `task_handoff` using `memory_refs=[{"entry_id":"...", "seq":1, "quote":"QA2026A1"}]` with its actual ID and sequence. A quote must occur in both the source body and the submitted summary or progress. Register only distinctive identifiers from the body, 8–96 ASCII letters, digits, underscores or hyphens starting with a letter or digit. Standalone codes registered exclusively on other tasks are rejected. Free-form semantics cannot be verified this way.
- Add a delta with `task_handoff(task_id="checkout", revision=1, append=true, summary="New finding")`. Additions preserve the current summary. Send only new lines for done and attempts. Stale replacements, competing changes to the same decision, stale additions across a restore and oversized merges fail closed. Read the current revision and reconcile explicitly. The summary limit remains 4,000 characters.
- Inspect `task_handoff(task_id="checkout", at_revision=1)` before calling `task_handoff(task_id="checkout", revision=3, restore_revision=1)`. This creates revision 4 with the earlier note, progress and revalidated sources. It preserves history and captures current evidence. It never restores files, old check results, operator approvals or directions. Use the same options with `hl checkpoint` in its JSON input.

## Local notifications and opt-in model listeners

See [local listeners and durable schedules](peers.en.md) for scoped context, approvals, limits and crash recovery. Model calls require operator opt-in.

## Automatic project setup

For DeepSeek Harness use `hl --project . setup deepseek --install --sync-memory .dsh/memory`. In this project, launch `dsh headless --patch .dsh/handoff-ledger.cordis.yml` to load the separate overlay. Omit the patch to disconnect. No global profile changes are needed.

Check tool discovery in a fresh client. If project settings are not loaded, OpenCode can read the project file via a process-scoped OPENCODE_CONFIG. Claude Code accepts --mcp-config pointing at .mcp.json. WorkBuddy ACP hosts must supply the server in mcpServers at session/new. Keep project trust and tool approvals enabled. Each sync batch checkpoints Git once after individually flushing new events.

Use `hl --project . setup CLIENT --install` for codex, claude-code, gemini-cli, cursor, opencode (v2), opencode-v1, workbuddy or antigravity. This verifies the installed server over stdio, not the desktop client's login or trust decisions. Existing distinct entries are preserved. Conflicts and OpenCode JSONC require manual review. A dedicated worker may retry once before receiving any client frame. Never replay an interrupted tool call without inspecting its receipt.

Repeat `--sync-memory SOURCE` for exact project notes or supported project folders such as .codex/memories, .claude/memory, .gemini/memory, .opencode/memory, .workbuddy/memory, .antigravity/memory and .dsh/memory. The default named stdio connection scans asynchronously after initialization and every minute until disconnected. Shutdown finishes the current entry. Incomplete sources are retried and deduplicated on reconnect. The same source names work with `hl --project . memory sync SOURCE...`. One level only, up to 128 files, 1 MiB each, 8 MiB of changes and 256 changed sections per pass. Failed files are retried. Review candidates with `hl memory list --stage candidate`. Removing a file never removes ledger history. Remove the flags or the generated server entry and reload to stop collecting.
