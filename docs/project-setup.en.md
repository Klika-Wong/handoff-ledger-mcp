# Automatic project setup

For DeepSeek Harness use `hl --project . setup deepseek --install --sync-memory .dsh/memory`. In this project, launch `dsh headless --patch .dsh/handoff-ledger.cordis.yml` to load the separate overlay. Omit the patch to disconnect. No global profile changes are needed.

Check tool discovery in a fresh client. If project settings are not loaded, OpenCode can read the project file via a process-scoped OPENCODE_CONFIG. Claude Code accepts --mcp-config pointing at .mcp.json. WorkBuddy ACP hosts must supply the server in mcpServers at session/new. Keep project trust and tool approvals enabled. Each sync batch checkpoints Git once after individually flushing new events.

Use `hl --project . setup CLIENT --install` for codex, claude-code, gemini-cli, cursor, opencode (v2), opencode-v1, workbuddy or antigravity. This verifies the installed server over stdio, not the desktop client's login or trust decisions. Existing distinct entries are preserved. Conflicts and OpenCode JSONC require manual review. A dedicated worker may retry once before receiving any client frame. Never replay an interrupted tool call without inspecting its receipt.

Repeat `--sync-memory SOURCE` for exact project notes or supported project folders such as .codex/memories, .claude/memory, .gemini/memory, .opencode/memory, .workbuddy/memory, .antigravity/memory and .dsh/memory. The default named stdio connection scans asynchronously after initialization and every minute until disconnected. Shutdown finishes the current entry. Incomplete sources are retried and deduplicated on reconnect. The same source names work with `hl --project . memory sync SOURCE...`. One level only, up to 128 files, 1 MiB each, 8 MiB of changes and 256 changed sections per pass. Failed files are retried. Review candidates with `hl memory list --stage candidate`. Removing a file never removes ledger history. Remove the flags or the generated server entry and reload to stop collecting.

## Checking a new native session

A successful setup probe verifies the server and project binding. Verify discovery separately in a new client session. After starting it, add a synthetic note to one selected directory in a disposable project, check the candidate list and approve only the test entry. Confirm that a new session calls the actual tool and returns the test value. A model printing tool-call JSON has not executed the tool.

- For Antigravity, use a trusted workspace. Check the project MCP config and review the permission for the specific `handoff-ledger/project_brief` tool. Keep unrelated permissions unchanged.
- In WorkBuddy ACP, capture the session ID and current mode from `session/new`. Handle `session/request_permission` for that session and display the exact server, tool and arguments to the user. Support a one-time approval or refusal. Do not treat an unanswered request as a server failure or retry an uncertain operation.
- For OpenCode, check the appropriate schema and the selected workspace. A process-scoped `OPENCODE_CONFIG` can point to the project configuration without changing other projects.
- For Claude Code and DeepSeek Harness, confirm the selected model supports native tool calls. Check the tool list and a real read separately.

Collection starts after classic initialization completes or after the first correlated successful response on a stateless connection. Idle suspension and subsequent calls do not start extra timers.
