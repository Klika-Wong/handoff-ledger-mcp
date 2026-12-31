[简体中文](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.md) · **English**

<p align="center"><img src="https://raw.githubusercontent.com/Klika-Wong/handoff-ledger-mcp/main/docs/readme/logo.png" width="76" height="76" alt="Handoff Ledger"></p>

<h1 align="center">Handoff Ledger MCP</h1>

<p align="center"><b>One project ledger shared by all your AI coding agents</b><br>Switch from Claude Code to Codex halfway through a task without retelling the whole story.</p>

<p align="center">
<a href="https://pypi.org/project/handoff-ledger-mcp/"><img src="https://img.shields.io/pypi/v/handoff-ledger-mcp" alt="PyPI"></a>
<a href="https://pypistats.org/packages/handoff-ledger-mcp"><img src="https://img.shields.io/pypi/dm/handoff-ledger-mcp" alt="PyPI downloads"></a>
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/actions/workflows/ci.yml"><img src="https://github.com/Klika-Wong/handoff-ledger-mcp/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-176B55" alt="Python 3.10+"></a>
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue" alt="MIT License"></a>
<a href="https://glama.ai/mcp/servers/Klika-Wong/handoff-ledger-mcp"><img src="https://glama.ai/mcp/servers/Klika-Wong/handoff-ledger-mcp/badges/score.svg" alt="Glama"></a>
</p>

<p align="center">
<a href="#set-up-in-one-minute">Setup</a> ·
<a href="#what-it-does">Features</a> ·
<a href="#supported-clients">Clients</a> ·
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md">Guide</a> ·
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CHANGELOG.md">Changelog</a> ·
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/issues">Feedback</a>
</p>

![Agent B sees that src/auth.py changed while the test stayed the same](https://raw.githubusercontent.com/Klika-Wong/handoff-ledger-mcp/main/docs/readme/walkthrough.gif)

<p align="center"><sub>About 10 seconds, illustrated from a real demo run: two MCP processes share a temporary Git repository. No AI account required.</sub></p>

## Quick start

Install or upgrade with `python -m pip install --upgrade handoff-ledger-mcp` in an isolated environment. Run `hl clients` to detect Antigravity, Codex, Claude Code, Gemini CLI and OpenCode. Sign in to the clients you plan to use.

```bash
hl run "Draft a five-item weekend camping checklist and check for omissions"
```

This uses model quota. The second client receives the goal and the first draft for review. Only text from this run is shared. No client configuration edits are needed. A single installed client answers once. Use `hl clients` to check detection. [Usage and limits](docs/guide.en.md#quick-start)

In a trusted Git checkout, describe the change. The CLI finds relevant sources and tests, checks the baseline, applies edits in batches and reruns tests. On explicit quota exhaustion the next available model continues from the last complete edit. Automatic code routing may share excerpts and enabled notes with multiple installed clients and consume quota. Restrict it with `--only` or `--fallback`. In trusted projects, `hl code "goal" --yes --auto-resume` enables [unattended quota recovery](docs/peers.en.md#automatic-quota-recovery). Automatic mode reads excerpts on demand, including uncommitted edits. The default source and test budget is 48 KiB per request. Use `--window-kib 24` for a smaller budget.

Open `hl board --memory` to manage project, task and folder notes locally. Opt individual notes into code handoffs. Use `hl code` with `--no-memory` to exclude them for one run.

```bash
hl code "Add Cursor.COLUMN with Windows conversion and preserve the current row"
```

The CLI follows imports and failure traces, and adds a full test run for recognized layouts. Preview the files, candidate dependencies, clients and test suite with `--dry-run`. Confirm sharing and each batch by default. Use `--yes` only for trusted unattended editing and local test execution. [Choose clients, limit scope and resume](docs/peers.en.md#code-handoff).

```console
hl go "Review the export and cover edge cases" --board
```

Paste the read request into the client indicated on screen. Bind Codex and Antigravity to the same project with their respective identities first. Each goal creates a fresh manual run. Use `hl go` or `hl board` without a goal to return to existing work.

## Why

When you switch between AI agents, three things get lost:

- **Progress**: how far the work got and what comes next
- **Reasons**: why the code changed and which options were ruled out
- **Evidence**: whether the last test result still applies

A hand-written `HANDOFF.md` covers the first two but not the third. Once you or another agent edit a file, an old note never warns you. Handoff Ledger fingerprints the relevant files with SHA-256 when a note is written, so the next agent sees which files changed as soon as it reads the handoff.

It runs as a local MCP server. Data stays in your repository. No cloud service, Docker or vector database is required.

For explicitly selected notes across separate devices, Handoff Ledger provides
[opt-in offline exchange](docs/offline-exchange.md): operator CLI, conflict inbox,
no model calls.

```text
Claude Code (MCP) ──┐
                    ├──▶ Handoff Ledger (.handoff-ledger/ · SQLite FTS5 + SHA-256)
Codex / Cursor (MCP)┘                    ▲
                                         └── You in terminal: hl approve / hl review / hl direct
```

## Optional project setup and incremental notes

From a trusted project, use a persistent virtual environment with this release installed.

```sh
hl --project . memory sync AGENTS.md .codex/memories
hl --project . setup codex --install --sync-memory AGENTS.md --sync-memory .codex/memories
hl --project . memory list --stage candidate
```

The first command runs once. The second verifies stdio, tool discovery, project and agent before adding a project entry. The probe may initialize local ledger storage. Reload the client and approve project trust if prompted. Generated entries contain local absolute paths. Keep them out of version control. Without `--install`, setup only prints the entry. Without `--sync-memory`, no collector starts.

Each explicit source is checked on connection and every minute while connected. Only project files or supported single-level memory directories are accepted. No home history, automatic approval, deletion or public export. Remove the generated server entry to disconnect. See [details](docs/guide.en.md#automatic-project-setup).

## Set up in one minute

After installing in a persistent virtual environment, run `hl setup codex --check`. Replace `codex` with `claude-code`, `cursor`, `opencode` or `gemini-cli`. This checks two local stdio processes in a disposable project and prints a configuration for the installed interpreter. Merge the output with the existing client configuration. It does not edit your files or test login. For uvx, use the instructions below.

With [uv](https://docs.astral.sh/uv/) installed, paste two lines. `uvx` fetches the latest release from PyPI.

```sh
claude mcp add -s user handoff-ledger -- uvx handoff-ledger-mcp serve --agent claude-code
codex mcp add handoff-ledger -- uvx handoff-ledger-mcp serve --agent codex
```

Restart both clients, open **the same Git repository** in each and ask:

> Call `handoff_status` and tell me only the project path and client name.

If both report the same `project`, you are connected. `--agent` keeps each client's working notes separate.

- **Want the `hl` CLI** (`hl approve`, `hl review`, `hl direct`): install it with `uv tool install handoff-ledger-mcp` or `python -m pip install handoff-ledger-mcp`.
- **Cursor, Gemini CLI, OpenCode or manual config**: copy a snippet below, or print one with `uvx --from handoff-ledger-mcp hl config --format cursor` (supports `claude-code`, `codex`, `cursor`, `gemini-cli`, `opencode`).

<details>
<summary>Manual config snippets (Cursor / Gemini CLI / OpenCode / JSON &amp; TOML)</summary>

**Cursor / Gemini CLI / Claude Code** (set `--agent` to `cursor`, `gemini-cli`, or `claude-code`):

```json
{
  "mcpServers": {
    "handoff-ledger": {
      "command": "uvx",
      "args": ["handoff-ledger-mcp", "serve", "--agent", "cursor"]
    }
  }
}
```

**Codex** (`~/.codex/config.toml`):

```toml
[mcp_servers.handoff_ledger]
command = "uvx"
args = ["handoff-ledger-mcp", "serve", "--agent", "codex"]
```

**OpenCode 2** — run `hl setup opencode` (V1 uses `hl setup opencode-v1`). For a Python MCP SDK 1.x installation, `hl setup opencode --opencode-legacy` skips the extra protocol probe while retaining V2 syntax. Check `opencode mcp list` in the target project. If the first list is empty, retry on the same background service for up to 30 seconds. Each `--standalone` invocation starts over. Look for `handoff-ledger` and `connected` before testing a handoff.

```json
{
  "mcp": {
    "servers": {
      "handoff-ledger": {
        "type": "local",
        "command": ["uvx", "handoff-ledger-mcp", "serve", "--agent", "opencode"]
      }
    }
  }
}
```

Without `uv`, run `python -m pip install handoff-ledger-mcp`, then print an environment-pinned snippet with `hl config --installed --agent codex --format codex`. See the [client guide](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md).

</details>

### Try a handoff

1. In a practice repository, create `demo.py` containing `ttl = 60`.
2. Ask the first agent: "Use `task_handoff` to write 'TTL is 60. Check the tests next.' under a new topic `ttl-demo`. Confirm you recorded demo.py."
3. Change 60 to 90 and save.
4. Ask the second agent: "Read `task_handoff(task_id="ttl-demo")` only. Tell me what changed before editing."

Expect `demo.py` under `changed`.

## What it does

| Capability | What you get | Entry points |
|---|---|---|
| **Handoffs with change detection** | One call saves a note and fingerprints files; reading it rechecks them. Stale concurrent writes are rejected | `task_handoff` · `task_resume` · `hl resume` |
| **You approve scope and review delivery** | An agent drafts files and acceptance criteria; you lock a baseline in the terminal, then check hashes and Git diff stats before accepting, blocking or deferring | `task_propose` · `hl approve` · `hl review` |
| **Operator direction** | Set a goal, files and acceptance once. Agents debug and retry within scope and ask before going beyond it | `hl direct` · `hl decide` |
| **Project memory** | Decisions are shared after you approve them; each client keeps its own notes; context tiers 0–3 link back to the source | `project_brief` · `memory_search` · `private_note` |
| **Parallel instances** | Developer and reviewer in one harness keep separate notes and reading progress | `serve --instance` · `--isolated-instance` |
| **Token & evidence efficiency** | Unchanged-excerpt receipts (`held_excerpt_sha256`), multi-source shared findings with explicit stale `evidence_recheck`, on-demand omitted-context paging, and shared task token budgets (`hl usage`) | `context_window` · `context_share` · `hl usage` |
| **Peer projects & background ops** | Configurable 2–6 peer rosters, read-only JSON artifact verification, opt-in background service (`hl service`), and cross-device offline bundles | `hl team` · `hl team-verifier` · `hl service` · `hl offline` |

0.8.0 starts ordinary and bound sessions with four tools and loads related tools on demand within the connected identity’s permissions. See [automatic discovery](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/auto-session.md) and [server.py](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/server.py).

## How a stale note gets caught

Claude Code leaves a note: "TTL is 60. Check the tests next." Before Codex opens the project, you change 60 to 90 in another editor. Neither edit is committed, and the note still says 60.

When Codex reads the note, it sees **`src/auth.py` changed while `src/test_auth.py` stayed the same**. It opens `src/auth.py` first and finds the value is now 90.

- Writing a handoff is one `task_handoff` call. Files are discovered from Git by default.
- Reading by topic rechecks every recorded file.
- SHA-256 tells you **which** files differ. Git or the file itself shows what changed.

[Handoff implementation](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/exchange.py) · [Receipt fields](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#troubleshooting-and-reference)

## Approve first, then review

Say you want TTL at 120 and allow edits only to the implementation and its test:

1. An agent drafts both files and the acceptance criteria with `task_propose`.
2. You run `hl approve`, check the scope and press **y** to lock the baseline.
3. A worker claims the task, edits and submits.
4. You run `hl review` for hashes and Git diff stats. After reading the code and running tests, press **y** to accept, **n** to block or **s** to defer.

No task IDs to copy. In one test we staged 121 while leaving 120 in the working tree. Review flagged the staged mismatch even though the working file matched the delivery receipt. [Review checks](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/git_state.py)

For lighter work, set the scope once with `hl direct`:

```sh
hl direct ttl-fix --goal "Set TTL to 90" --file ttl.py --accept "Keep public API"
```

The agent may edit `ttl.py` and retry tests. Adding a file needs a proposal, which you resolve with `hl decide`. [Example](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#operator-direction-and-autonomous-work)

## Supported clients

| Client | Status | What was verified |
|---|---|---|
| Claude Code ↔ Codex CLI | ✅ Full handoff | Handoffs both ways, changed-file detection and stale-write rejection. Codex drafted a task, Claude Code claimed, edited and submitted it, and approval and review ran in the terminal |
| Cursor | 🟡 Handshake | Server started from the generated config and completed the MCP handshake; not yet tested inside the editor |
| Gemini CLI | 🟡 Connected | `mcp list` shows the server; the model has not completed a tool call yet |
| OpenCode | 🟡 Connected | `mcp list` shows the server; a full handoff is still pending |

These results come from Windows tests with 0.1.1. Later releases reran the test suite and two-process demos. **Using another client or OS?** Please [report a result](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?title=%5BClient%20test%5D%20). Steps and prompts are in the [guide](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#test-a-handoff-with-two-clients).

## Data and safety

- Project data lives in `.handoff-ledger/` on your machine, backed by SQLite FTS5 and JSONL. Only Python and the official MCP SDK are needed.
- Receipts store hashes and metadata. Notes and summaries are plain text, so **keep secrets out of them**.
- The server never stages, commits or restores files, and the MCP interface offers no approval tool.
- File scope checks are advisory, not a sandbox. To reserve approval for a human, also restrict the agent's shell access in its host.

## Peer projects (new in 0.5.0)

> **Note:** No model process or background service is ever started by default. Automatic mode, `hl service`, independent artifact verification, and offline exchange are all strictly opt-in. Try them first in a trusted empty directory.

```sh
hl --project . team --manual --goal "Design stock allocation queries and test cases for shortages and split orders" --calls 10
hl --project . team-status --run <ID>
```

Manual mode launches no model. Two bound MCP clients advance the run with `team_read` and `team_submit`. **Automatic mode sends the goal and shared work to both model providers and consumes quota.** Check `hl --project . discover` first, then drop `--manual`. Call and input limits cap usage, not cost. Validate the output independently after peer review.

Opt in to [a frozen roster of 2–6 peer IDs](docs/team-roster.en.md) with `--roster examples/team-roster.json`.
Each peer has an explicit supported host/model; shared limits, independent reviews and operator-handled departures apply.
Run `python -X utf8 examples/team_roster_demo.py` for a three-peer offline example with zero provider calls.

Optional [operator-selected artifact verification](docs/verifiers.md) runs the installed read-only JSON verifier against an exact artifact version. Its persistent results stay separate from peer review and final operator acceptance. Try `python -X utf8 examples/artifact_verifier_demo.py` without model calls.

In one fictional fulfillment project, Antigravity claimed allocation and Codex claimed reporting. They exchanged worked examples and reviewed each other's queries. An independent checker matched all 420 view comparisons across 105 datasets. [Run, pause and review a project](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/peers.en.md#peer-projects)

## Run from source

Use Git and a Python 3.10+ virtual environment with SQLite FTS5. From the source root:

```sh
python -m pip install .
python examples/handoff_demo.py
python examples/direction_demo.py
python examples/resume_demo.py
python examples/roles_demo.py
hl doctor
```

Look for `"changed": ["src/auth.py"]` and `PASS`.

## FAQ

<details>
<summary>The two clients report different <code>project</code> paths</summary>

The server searches upward from its startup directory for the Git root. Separate clones and worktrees use separate ledgers, so make sure both clients open the same directory.

</details>

<details>
<summary>A file is missing from the receipt</summary>

Check `coverage`, `skipped_reasons` and `truncated`. Automatic discovery records up to 30 eligible files and skips sensitive paths, oversized files and files already deleted. On a clean tree, pass `files=["src/auth.py"]`. `verified` is true only for a nonempty, complete receipt in which every recorded file matches.

</details>

<details>
<summary>How is this different from memory servers such as basic-memory?</summary>

Memory servers focus on long-term knowledge retrieval across projects. Handoff Ledger focuses on **task handoff state and file evidence within one repository**: who got how far, which files changed since the note, and which changes were accepted. You can use both.

</details>

<details>
<summary>My notes disappeared after upgrading to 0.3.0</summary>

Since 0.3.0, named formats such as `hl config --format cursor` default to their client name; `generic` keeps the legacy default. Existing configs stay unchanged, but notes remain under the previous name. Check `handoff_status` before switching names.

</details>

<details>
<summary>Separating developer and reviewer in one harness</summary>

Give each role its own `--instance` and bind archive calls with `--archive-task`. See [independent roles](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#independent-roles-in-one-harness). For workers that should never share notes, start `hl --project . serve --agent codex --isolated-instance` per worker. Private data is removed on normal exit, so save progress with `task_handoff` first. A shared server connection is a single identity; this separates tool access among cooperating clients, not OS users.

</details>

<details>
<summary>Build and test from source</summary>

```sh
python -m unittest discover -s tests
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

</details>

## Documentation

- [Client guide](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md): five client configurations, first handoff and strict review
- [Release notes and upgrade guidance](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CHANGELOG.md)
- [Demo script](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/examples/handoff_demo.py) · [MCP tool definitions](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/server.py) · [Regression tests](https://github.com/Klika-Wong/handoff-ledger-mcp/tree/main/tests)
- [Model Desk Workbench](https://github.com/Klika-Wong/model-desk-workbench): a Windows desktop for multi-agent work. This server also runs on its own.

## Contributing and feedback

I have access to a limited set of agents and environments. **The most useful thing you can do is run one handoff in your own client** and tell me how it went.

- [Report a client test](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?title=%5BClient%20test%5D%20) with the client version, OS and commit you tested
- [Report a bug](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=bug_report.yml) with expected behavior, actual behavior and a short reproduction
- [Request a feature](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=feature_request.yml) · [Pick a first task](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CONTRIBUTING.md#first-contributions)

We prioritize client integrations, search and handoff verification. Remove secrets, private paths and project content before posting logs.

If it saved you from re-explaining a task, a ⭐ or a [share](https://twitter.com/intent/tweet?text=One%20project%20ledger%20shared%20by%20Claude%20Code%20and%20Codex.%20Switch%20agents%20mid-task%20and%20see%20which%20files%20changed%20since%20the%20last%20handoff.&url=https%3A%2F%2Fgithub.com%2FKlika-Wong%2Fhandoff-ledger-mcp) helps others find it.

[![Handoff Ledger MCP Star History](https://api.star-history.com/svg?repos=Klika-Wong/handoff-ledger-mcp&type=Date)](https://www.star-history.com/#Klika-Wong/handoff-ledger-mcp&Date)

<!-- mcp-name: io.github.Klika-Wong/handoff-ledger-mcp -->
