[简体中文](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.md) · **English**

<p align="center"><img src="https://raw.githubusercontent.com/Klika-Wong/handoff-ledger-mcp/main/docs/readme/logo.png" width="76" height="76" alt="Handoff Ledger"></p>

# Handoff Ledger MCP · One project ledger for your coding agents [![Tweet this](https://img.shields.io/badge/Tweet_this-111111?logo=x&logoColor=white)](https://twitter.com/intent/tweet?text=One%20project%20ledger%20for%20Claude%20Code%20and%20Codex.%20Carry%20tasks%2C%20shared%20context%20and%20review%20decisions%20across%20sessions.&url=https%3A%2F%2Fgithub.com%2FKlika-Wong%2Fhandoff-ledger-mcp)

**What’s done, why did the plan change, and which edits passed review?**

Claude Code can leave a task for Codex with the next step and the project decisions behind it. The next agent can check the files and pick up the work. For sensitive changes, you approve the scope and review the result.

Handoff Ledger is a local MCP server. Agents in **the same Git working tree** share tasks, project context and review records. Each named client keeps its private notes separate.

**Start with a goal and a budget.** Codex and Antigravity can negotiate ownership, exchange evidence and review each other's work. Unresolved disputes go back to the operator.

[Try peer projects](#from-a-goal-to-peer-review) · [Subscriptions and recovery](docs/peers.en.md) · [Independent readers and concurrent writers](docs/guide.en.md#independent-readers-and-concurrent-writers)

[![CI](https://github.com/Klika-Wong/handoff-ledger-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Klika-Wong/handoff-ledger-mcp/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/handoff-ledger-mcp)](https://pypi.org/project/handoff-ledger-mcp/)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-176B55)](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/pyproject.toml)
[![MIT License](https://img.shields.io/badge/License-MIT-blue)](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/LICENSE)
[![PyPI downloads](https://img.shields.io/pypi/dm/handoff-ledger-mcp)](https://pypistats.org/packages/handoff-ledger-mcp)
[![Glama](https://glama.ai/mcp/servers/Klika-Wong/handoff-ledger-mcp/badges/score.svg)](https://glama.ai/mcp/servers/Klika-Wong/handoff-ledger-mcp)

**Contributors wanted** · [Test a two-client handoff](#help-test-the-new-handoff) · [Pick a first task](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CONTRIBUTING.md#first-contributions) · [Report a bug](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=bug_report.yml)

Bring a broken handoff, a concurrency test or a documentation fix. Use a scratch project and submit a sanitized issue or PR. Maintainers review changes before merging.

[Download ZIP](https://github.com/Klika-Wong/handoff-ledger-mcp/archive/refs/heads/main.zip) · [Quick start](#quick-start) · [Client setup](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md) · [Tested clients](#clients-tested-with-011)

![Agent B sees that src/auth.py changed while the test stayed the same](https://raw.githubusercontent.com/Klika-Wong/handoff-ledger-mcp/main/docs/readme/walkthrough.gif)

*About 10 seconds. Illustrated from a real demo run with two MCP processes in a temporary Git repository. No AI account required.*

## From a goal to peer review

These features require the repository source and are absent from the PyPI 0.4.0 release. Follow [Quick start](#quick-start) in a fresh virtual environment. In a trusted empty test directory, create a manual project without launching models.

```sh
hl --project . team --manual --goal "Design stock allocation queries and test cases for shortages and split orders" --calls 10
```

Use the returned run ID in `hl --project . team-status --run ID`. Two bound MCP clients can now use `team_read` and `team_submit`.

**Automatic mode sends the goal and shared work to both model providers and can consume quota.** Check `hl --project . discover` before removing `--manual` to start a new automatic run. Calls and input characters cap usage, not cost. Independently validate the output after peer review.

In one fictional fulfillment project, Antigravity claimed allocation and Codex claimed reporting. They exchanged worked examples and reviewed each other's queries. An independent checker matched all 420 view comparisons across 105 datasets. [Run, pause and review a project](docs/peers.en.md#peer-projects)

## Our vision

**People set the direction. Agents work out the details.** When you switch assistants, the project should remember why you made a decision, what remains open and which test results still apply. You should be able to pick up the work without retelling the story in another chat.

Suppose an agent needs a new test file. It can explain the change and its risks, then keep investigating the code already in scope. You decide whether to expand the file list. The next agent can read your decision and see which evidence needs another look.

## How does the next agent spot an outdated note?

Claude Code leaves a note saying “TTL is 60. Check the tests next.” Before Codex opens the project, you change 60 to 90 in another editor. Neither edit has been committed. The note still says 60.

When Codex reads that same note, it sees **`src/auth.py` changed and `src/test_auth.py` stayed the same**. It can open the first file to check the new value. Git shows the actual diff. The SHA-256 receipt tells you which files differ from the moment the note was written.

One call to `task_handoff` saves a note and fingerprints files discovered through Git. Reading by topic checks those paths again. If two agents update the same note, the server rejects a stale revision. [Handoff implementation](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/exchange.py) · [Receipt fields](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#troubleshooting-and-reference)

## Approve the scope and review the delivery

Suppose you want to change the TTL to 120 and allow edits only to the implementation and its test. Ask an agent to draft the file list and acceptance criteria with `task_propose`. Run `hl approve` in the repository and press **y** to capture the baseline. Once the worker claims, edits and submits, run `hl review` for hashes and Git diff statistics. Inspect the code and run your tests. Press **y** to accept, **n** to block or **s** to defer. You can do this without copying a task ID.

In one test we deliberately staged 121 while leaving 120 in the working tree. Review caught the mismatch even though the working file matched the delivery receipt. Review never stages, commits or restores files for you. Restrict the agent’s terminal access separately if only a human should approve tasks. [Review checks](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/git_state.py)

## Choose what the next agent sees

Agents can propose **project decisions** for you to approve and share. **Working notes** are partitioned by project and client name. Start with `project_brief`, then search project memory or expand a summary. Context tiers 0–3 keep references back to the original text.

Project data lives in `.handoff-ledger/` by default, backed by SQLite FTS5 and JSONL. Python and the official MCP SDK are enough. No Docker, vector database or embedding API is required. Receipts store hashes and metadata. Notes and summaries are plain text, so keep secrets out of them.

## Decide the scope once

In a scratch repository with `ttl.py`, run the following commands. The first sets the direction. The second previews a plan without creating a request.

```sh
hl direct ttl-fix --goal "Set TTL to 90" --file ttl.py --accept "Keep public API"
hl direction ttl-fix --plan ttl.py --plan test.py
```

The agent can edit `ttl.py` and retry tests. Adding `test.py` needs a proposal. Run `hl status` to find pending topics, then `hl direction ttl-fix` to inspect the change before using `hl decide`. Ordinary topics need no setup. File checks are advisory and do not restrict shell access.

**Resume in 0.2.0**　Run `hl resume` to recheck the latest checkpoint or `hl resume <topic> --history` for previous revisions. [See how to bind test reports to files and Git HEAD](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#resume-without-repeating-the-whole-task).

**Operator direction in 0.3.0**　Set a goal, files and acceptance once with `hl direct`. Agents debug and retry independently. [Decide only on changes to scope](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#operator-direction-and-autonomous-work).

**Parallel workers in 0.4.0**　Give each worker in one harness its own `--instance` and bind archive calls with `--archive-task`. See [independent roles and memory reuse](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#independent-roles-in-one-harness).

For parallel workers that should never reuse notes, start a separate stdio server per worker with `hl --project . serve --agent codex --isolated-instance`. Notes and raw context are private to that process and removed on normal exit. Save reviewed progress with `task_handoff` before disconnecting. Tasks, handoffs and project memory remain shared. A shared server connection is a single identity. This separates tool access within cooperating clients, not OS users or processes with arbitrary file access.

## Quick start

Use Git and a Python 3.10+ virtual environment with SQLite FTS5. To reproduce the walkthrough, unzip the source archive and run these commands next to `pyproject.toml`.

```sh
python -m pip install .
python examples/handoff_demo.py
python examples/direction_demo.py
python examples/resume_demo.py
python examples/roles_demo.py
hl doctor
```

Look for `"changed": ["src/auth.py"]` and `PASS`. To install the tools from [PyPI](https://pypi.org/project/handoff-ledger-mcp/) without the demo, run `python -m pip install handoff-ledger-mcp` in a virtual environment.

In 0.3.0, named formats such as `hl config --format cursor` default to their client name. For `generic`, pass `--agent` explicitly to override the legacy default. Existing configs stay unchanged. Check `handoff_status` before switching names. Existing notes remain under the previous name.

Starting in 0.1.1, MCP clients can launch the local server with `uvx handoff-ledger-mcp` or `uvx handoff-ledger-mcp serve`. In a terminal, both commands wait for MCP requests on standard input. Use `hl --help` for CLI help. To keep private notes separate, configure each client with its own arguments, such as `serve --agent claude-code` and `serve --agent codex`.

**Connect Claude Code and Codex** from the environment where you installed the tools.

```sh
hl config --installed --agent claude-code --format claude-code
hl config --installed --agent codex --format codex
```

1. Merge the first server entry into `~/.claude.json` and the second into `~/.codex/config.toml`. Preserve other servers. These commands only print snippets. Keep the environment in place and reload both clients.
2. Open the same Git repository in both. Ask each agent to “Call `handoff_status` and show only the project path and client name.” Check that `project` matches. The server searches upward from its startup directory for the Git root. Separate clones and worktrees use separate ledgers.
3. In a practice repository, create `demo.py` with `ttl = 60`. Ask the first agent to “Use `task_handoff` to write ‘TTL is 60. Check the tests next.’ under a new topic `ttl-demo`. Confirm you recorded demo.py.”
4. Change 60 to 90 and save. Ask the second agent to “Read `task_handoff(task_id="ttl-demo")` without a summary. Tell me what changed before editing.” Expect `demo.py` under `changed`.

## Help test the new handoff

Can one coding assistant leave a finding and another catch a changed file? We welcome reports from Claude Code with direct sign-in, Codex, Gemini CLI, OpenCode and Cursor across operating systems. Local checks need no model account. Install from source and include the commit you tested.

[Steps, copyable prompts and report format](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md#test-a-handoff-with-two-clients) · [Report a result](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?title=%5BClient%20test%5D%20)

**Earlier branch tests**　On Windows, two local MCP processes passed the self-test, Claude Code connected, and the native Codex client directly called the resume and window tools. A handoff driven by both models still needs verification. Sanitized failure reports and PRs with regression tests are welcome. Maintainers review contributions before merging.

## Clients tested with 0.1.1

The table records earlier Windows client tests. For 0.3.0, we reran the test suite and both demos with local MCP processes. The new direction workflow still needs testing inside each client.

| Client | What I verified on Windows |
|---|---|
| Claude Code 2.1.335 ↔ Codex CLI 0.178.0-alpha.5 | Handoffs in both directions, changed files and stale writes. Codex drafted a task. Claude Code claimed it, edited the approved files and submitted the result. Approval and review ran in the terminal. |
| OpenCode CLI 2.4.2 | The client reported a connected server in `mcp list`. The model request failed before it could read a handoff. |
| Gemini CLI 0.72.1 | The client reported a connected server in `mcp list`. The model request stopped before calling a tool. |
| Cursor | I started the server from the generated configuration and verified the MCP handshake. Cursor was unavailable on this machine, so testing inside the editor is still pending. |

Claude Code used WorkBuddy’s `hy4flash-free` through a compatible gateway. Codex used `gpt-6.2-astra`. Native Anthropic sign-in was outside this test. Keep your own client’s model settings. Once connected, ask the agent to call `handoff_status` to check that the model can use the tools.

## Documentation and development

- [Release notes and upgrade guidance](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CHANGELOG.md)

- [Five client configurations, first handoff and strict review](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md)
- [Demo script](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/examples/handoff_demo.py) · [MCP tool definitions](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/server.py) · [Regression tests](https://github.com/Klika-Wong/handoff-ledger-mcp/tree/main/tests)
- [Model Desk Workbench](https://github.com/Klika-Wong/model-desk-workbench) provides a Windows desktop for multi-agent work. This MCP server also runs independently.

<details>
<summary>Why is a file missing from the receipt?</summary>

Check `coverage`, `skipped_reasons` and `truncated`. Automatic discovery records up to 30 eligible files and skips sensitive paths, oversized files and files already deleted. On a clean tree, pass `files=["src/auth.py"]`. A true `verified` requires a nonempty, complete receipt with every recorded file matching.

</details>

<details>
<summary>Build and test from source</summary>

After installing from the source root, run the tests and the two-process demo.

```sh
python -m unittest discover -s tests
python examples/handoff_demo.py
python examples/direction_demo.py
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

</details>

## Contributing

Try a handoff in a scratch repository. Can two clients resume the same task, spot a changed file and keep their working notes separate? Post the client versions, steps and redacted results in [Issues](https://github.com/Klika-Wong/handoff-ledger-mcp/issues) or pick a small change in the [contributing guide](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CONTRIBUTING.md).

We welcome client integrations, better search and clearer handoff checks. Everyday notes go straight into the ledger. Strict tasks have separate scope approval and delivery review. Project memory proposals need confirmation before activation. The MCP server offers no approval tool. Restrict shell access separately to reserve those decisions for a human.

## Feedback and Star History

**Using another client?** I have access to a limited set of coding agents and environments, so I can’t test every harness myself. Tell me about yours in [GitHub Issues](https://github.com/Klika-Wong/handoff-ledger-mcp/issues). Include the client version, operating system and the two tools you want to connect. Working configurations and pull requests are welcome. If something failed, add a short reproduction and what you expected to see. Remove secrets, private paths and project content before posting.

[Report a bug](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=bug_report.yml) · [Request a feature](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=feature_request.yml) · [Browse issues](https://github.com/Klika-Wong/handoff-ledger-mcp/issues)

[![Handoff Ledger MCP Star History](https://api.star-history.com/svg?repos=Klika-Wong/handoff-ledger-mcp&type=Date)](https://www.star-history.com/#Klika-Wong/handoff-ledger-mcp&Date)

<!-- mcp-name: io.github.Klika-Wong/handoff-ledger-mcp -->
