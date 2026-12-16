**English** · [简体中文](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.zh-CN.md)

# handoff-ledger-mcp

**See which files changed between coding agents.**

The handoff says “TTL is 60. Check the tests next.” Before the next agent opens the project, another editor changes it to 90. Neither version was committed. What should the next agent read first?

```text
auth-fix · revision 1
changed     src/auth.py
unchanged   src/test_auth.py
```

Start with `src/auth.py`. When an agent writes a note, this local MCP server saves SHA-256 fingerprints for the files on its receipt. Reading the same topic checks those paths against the moment of handoff. Use Git or your editor to inspect the actual changes.

**For everyday handoffs**, leave one note. **For changes you want to review**, approve a file list and check the delivery in your terminal. Both workflows use the same local ledger. Open the same working directory in both clients.

[Try the demo](#try-it-without-an-ai-account) · [Tested clients](#which-clients-have-been-tested) · [First handoff](#make-your-first-handoff) · [Strict review](#optional-strict-review)

## Try it without an AI account

You need Git and a Python 3.10+ virtual environment with SQLite FTS5. Unzip the [source archive](https://github.com/Klika-Wong/handoff-ledger-mcp/archive/refs/heads/main.zip) and run these commands in the directory containing `pyproject.toml`.

```sh
python -m pip install .
python examples/handoff_demo.py
```

Two independent MCP stdio processes share a temporary Git working tree. The script changes one file between sessions and prints both receipts. Look for `PASS` and `"changed": ["src/auth.py"]` in the result. Your code and client settings stay untouched.

The only direct Python dependency is the official MCP SDK (`>=1.30.0,<3`). No Docker, vector database or embedding API is needed.

## Which clients have been tested?

I tested all five configurations on one Windows machine. The table distinguishes running the server from a snippet, connecting inside a client and completing a handoff with a model.

| Client | What I verified on Windows |
|---|---|
| Claude Code 2.1.335 ↔ Codex CLI 0.178.0-alpha.5 | Handoffs in both directions, changed files and stale writes. Codex drafted a task. Claude Code claimed it, edited the approved files and submitted the result. Approval and review ran in the terminal. |
| OpenCode CLI 2.4.2 | The client reported a connected server in `mcp list`. The model request failed before it could read a handoff. |
| Gemini CLI 0.72.1 | The client reported a connected server in `mcp list`. The model request stopped before calling a tool. |
| Cursor | I started the server from the generated configuration and verified the MCP handshake. Cursor was unavailable on this machine, so testing inside the editor is still pending. |

Claude Code used WorkBuddy’s `hy4flash-free` through a compatible gateway. Codex used `gpt-6.2-astra`. Native Anthropic sign-in was outside this test. Keep your own client’s model settings. Once connected, ask the agent to call `handoff_status` to check that the model can use the tools.

**Using another client?** I have access to a limited set of coding agents and environments, so I can’t test every harness myself. Tell me about yours in [GitHub Issues](https://github.com/Klika-Wong/handoff-ledger-mcp/issues). Include the client version, operating system and the two tools you want to connect. Working configurations and pull requests are welcome. If something failed, add a short reproduction and what you expected to see. Remove secrets, private paths and project content before posting.

## Connect two clients

Already ran the demo? You’re ready to generate the snippets. For a tools-only install, run `python -m pip install handoff-ledger-mcp` in a virtual environment once the [PyPI package](https://pypi.org/project/handoff-ledger-mcp/) is available.

Run the command for each client in the environment you installed into. **These commands print configuration snippets.** Merge the named server into your existing `mcpServers`, `mcp` or TOML table, preserve other servers, then restart the client or reload its MCP configuration.

| Client guide | User configuration | Generate a local snippet |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/mcp) | `~/.claude.json` | `hl config --installed --agent claude-code --format claude-code` |
| [Codex](https://developers.openai.com/codex/mcp/) | `~/.codex/config.toml` | `hl config --installed --agent codex --format codex` |
| [OpenCode](https://opencode.ai/docs/config/) | `~/.config/opencode/opencode.json` | `hl config --installed --agent opencode --format opencode` |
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
| Inspect and hand off | `handoff_status`, `project_brief`, `task_handoff` |
| Formal tasks | `task_propose`, `task_get`, `task_claim`, `task_submit` |
| Read hash-pinned sources from PROJECT_CONTEXT.md | `context_plan`, `context_read` |
| Archive original blocks and caller-written summaries at tiers 0–3 | `context_capture`, `context_compress`, `context_search`, `context_expand`, `context_status` |
| Propose, search and follow project memory | `memory_propose`, `memory_search`, `memory_feed`, `shared_catalog` |
| Notes partitioned by project and agent name | `private_note`, `private_recall` (requires `--agent`) |

`hl handoff` exports a formal task snapshot. Read quick topics with `task_handoff`. To import project instructions, run `hl memory discover`, inspect the sources, then `hl memory import --all` and `hl approve`. Project memory uses append-only JSONL and a rebuildable SQLite FTS5 index. Use `context_expand(recursive=True)` to retrieve preserved source blocks.

The default `.handoff-ledger/` directory creates its own Git ignore rule if absent. Check existing rules and custom locations before committing. File receipts contain hashes and metadata. Notes and archived content are stored locally as text. Some suspected credentials are filtered, but keep secrets out of all inputs.

Set global options before the subcommand. Use `--project` for binding, `--exchange-dir` and `--memory-dir` for project-relative storage, and `--home` for private notes and pools. Storage variables are `HANDOFF_LEDGER_EXCHANGE_DIR`, `HANDOFF_LEDGER_MEMORY_DIR` and `HANDOFF_LEDGER_HOME`.

</details>

[Model Desk Workbench](https://github.com/Klika-Wong/model-desk-workbench) · [MIT License](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/LICENSE) © [Klika-Wong](https://github.com/Klika-Wong)

<!-- mcp-name: io.github.Klika-Wong/handoff-ledger-mcp -->
