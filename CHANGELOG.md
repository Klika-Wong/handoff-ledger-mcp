# Changelog · 版本记录

## Handoff Ledger MCP 0.9.0-rc.4

- 首次汇集按批次保存 Git 版本，每条事件仍独立落盘。中断后下次连接继续导入，已保存的条目不会重复。DeepSeek Harness 支持按项目加载独立配置。
- Incremental imports reuse a locked event history and save one Git checkpoint per changed batch. Each event is flushed separately. DeepSeek Harness can load a project-only overlay.

- 新增可选的项目级 stdio 接入。安装前验证项目、身份和工具列表，同名配置冲突时保留原文件。专属工作进程在转发首帧前启动失败可重试一次。
- 可从指定项目来源增量汇集候选记忆，连接时与后续每分钟检查一次。支持 WorkBuddy 和 DeepSeek Harness 的项目记忆目录。
- Opt-in project setup verifies the stdio handshake and binding before installing. Retry a failed dedicated bootstrap once, never replay a business request.
- Collect changed project notes as review candidates on connect and at one-minute intervals. No global history scan, auto-approval or public sharing.

## Handoff Ledger MCP 0.9.0-rc.3

- Windows 冷启动和空闲唤醒时并行加载 SDK 的传输依赖。单连接在 Windows Job 中直接创建专属工作进程，嵌入式多连接仍可共享。空闲释放、身份绑定和禁止重放业务请求的约束保持不变。
- OpenCode 2.4.2 默认使用 V2 配置。可用 `hl setup opencode-v1` 生成旧格式。V2 搭配 MCP Python SDK 1.x 时可使用 `hl setup opencode --opencode-legacy`。首次列表为空时请在同一后台服务上稍后重查。
- Windows workers overlap transport imports with SDK initialization and avoid an unshareable broker in single-stdio jobs. Explicit OpenCode V1/V2 setup and legacy negotiation are supported. The startup probe records cold, warm and idle-wake timings separately.

## Handoff Ledger MCP 0.9.0-rc.2

- For short breaks use `hl setup codex --check --idle-seconds 180`. Default 60 seconds, range 15–900. This keeps the SDK resident longer and avoids cold loads during the selected window. Fully suspended workers still need to reload the SDK.

- 唤醒时推迟加载未使用的工具模块，工作进程仅在首次导入 SDK 时暂停循环垃圾回收。失败时恢复原设置。保留独立连接、空闲释放和禁止重放业务请求的行为。
- 新增 `hl setup CLIENT --check`，支持 Codex、Claude Code、Cursor、Gemini CLI 和 OpenCode 2，保留 OpenCode 1 的原配置格式。
- The worker defers unused imports and batches startup allocations. Configuration checks use disposable connections. Native verification and latency measurements are reported separately.

## Handoff Ledger MCP 0.9.0-rc.1

- Windows 作业对象内的控制器只在本进程的连接之间共享工作进程，避免一个客户端退出时中断另一个客户端。Windows controllers running inside a Job Object share workers only within that controller, so closing one client cannot reap another client's worker.

## Handoff Ledger MCP 0.8.0

- 默认 stdio 连接空闲时释放 SDK 工作进程，保留连接与读取指纹。Idle workers release the SDK and resume without replaying tool calls.
- 中断后可以按身份及当前版本接续唯一的普通话题。Named clients can recover an unambiguous topic with fresh verification.
- 客户端忽略工具目录更新后，在后续连接提供独立的兼容工具。Frozen catalogs gain a separate write-capable tool on reconnect. Explicit tool restrictions stay in force.
- 默认工具目录测试上限收紧到 760 Token。The default catalog budget is now 760 tokens.

## Handoff Ledger MCP 0.7.0

- 普通及绑定连接按需加载工具，Codex 固定批处理只注册授权的三项。Fresh connections advertise four tools, with a separate three-tool Codex batch grant.
- 归档流式检索，按任务筛选记忆，限制每个连接内的指纹数量。Stream archive searches and bound per-connection memory.
- 自动定位明确的 Git 改动，记录已有文件的变化，复核暂存区与检查结果。Use unambiguous Git matches and recheck recorded work.
- 仅唤醒此前已授权的等待作业。Resume armed waiting jobs without replaying uncertain calls.
- 交换库升级事务回滚，诊断命令在副本上验证迁移。Rehearse upgrades with hl doctor.

## Handoff Ledger MCP 0.6.0

- 未刷新工具清单的连接可在下次启动时恢复最近请求的工具组。Reconnecting clients can discover requested tool groups even when they ignored a list change.

- 普通 MCP 连接从四个常用工具开始，按任务加载其他能力。Lazy tool registration and dynamic discovery for standard MCP sessions.

- [自动接手和共用上下文核心 / Automatic resume and shared context core](docs/auto-session.md) · 普通连接自动适配，无需手动配置

- [自适应交接、记忆分层、受限恢复与项目用量 / Adaptive handoffs, memory, bounded recovery and metering](docs/adaptive-ledger.md)

- [精简 MCP 工具与增量回执 / Lightweight profiles and conditional reads](docs/light-mcp.md) · project_brief 和 task_resume 支持 previous，默认行为保持不变。

- `hl code --yes --auto-resume` 在额度恢复后从校验过的进度续做，支持查询、取消和唤醒等待任务。
- Resume verified code checkpoints after quota recovery. Use `hl recovery` to inspect, cancel or revive waiting tasks.

- 自动代码接手支持多客户端、多型号连续切换。生成中断时丢弃不完整回复，从上次校验过的进度继续。
- Continue code work across multiple clients and models after confirmed quota failures. Reject partial replies and preserve the last verified checkpoint.

- Antigravity 以普通文本提示第三方额度用尽时，核实对应模型组剩余额度为零后自动交接。
- Verify Antigravity third-party quota notices against live usage before switching clients.

- 按需读取代码片段，按校验值接续大文件。在本地看板管理长期、短期和文件夹记忆。
- Read bounded source windows on demand and manage project, task and folder notes with `hl board --memory`.

- `hl code` 可跟踪本地依赖和测试失败位置，自动扩大文件范围，跨客户端保留进度并复测。新增 `--relay`、`--suite`。
- Expand code handoffs along tracked dependencies and failure traces. Keep the expanded scope and suite across client switches. Add `--relay` and `--suite`.

- `hl code "目标"` 自动选择多份 Git 源码和测试，批量备份与复测，额度耗尽时从当前版本切换客户端。
- Discover tracked sources and tests with `hl code "goal"`, verify batches locally and continue on another client after explicit quota exhaustion.

- `hl run` 和 `hl code` 支持 Claude Code、Gemini CLI 和 OpenCode。代码模式支持核对差异、备份、逐轮测试和跨进程接手。
- Add Claude Code, Gemini CLI and OpenCode adapters for `hl run` and `hl code`. Review edits, back up work, test each turn and resume a verified checkpoint in another process.

- 新增 `hl clients` 本机识别和 `hl run "目标"`。已登录的 Codex 和 Antigravity CLI 可直接交接本轮文字，复用 Antigravity 会话。
- Detect installed clients with `hl clients`. Use `hl run "goal"` for a text handoff with signed-in Codex and Antigravity CLIs, reusing the Antigravity session.

- 新增 `hl go` 快速接手、单句创建手动协作、`hl board` 本地进度页及离线示例。普通 CLI 命令按需加载 MCP 服务端。
- Add `hl go` for quick resumption or a manual team from one goal, plus a local `hl board` with an offline demo. Defer server imports until serving MCP.

- 操作者可用 `hl memory supersede` 核对两个版本后替代旧记忆。历史保留，已替代记录退出有效召回。
- Operators can supersede a reviewed memory entry after checking both versions. Superseded entries remain in history and leave active recall.

## Handoff Ledger MCP 0.5.0

- 新增有证据结论复用协议层与离线示例（`#14`）：`context_share` 支持 `supporting_read_ids` 多文件依赖及方向话题；`context_plan` / `task_resume` 显式区分 `evidence` 与 `evidence_recheck`（含 `recheck_reason`、`applicable_revision`、`verification_status="agent_claim"`），文件哈希仅证明新鲜度，不授予审批或验收。
- Add evidence-backed finding reuse protocol and offline example (`#14`): `context_share` supports multi-source `supporting_read_ids` and directed topics; `context_plan` / `task_resume` explicitly flag stale claims in `evidence_recheck` (`recheck_reason`, `applicable_revision`, `verification_status="agent_claim"`), keeping source freshness distinct from peer review, independent verification and approval.

- 新增源码防重传回执（`#13`）：`context_read` / `context_window` 支持可选 `held_excerpt_sha256`，内容与任务范围未变时返回 `unchanged: true` 且免重传正文。
- Add unchanged excerpt receipts (`#13`): optional `held_excerpt_sha256` on `context_read` / `context_window` omits unchanged text when source, range, brief and task scope still match.

- 新增任务级共享 Token 预算与用量查询（`#15`）：调度计划支持可选 `"tokens"` 预算、超限自动暂停与 `hl control --action add-tokens` 提额；`hl usage` 分开统计提供方实测与本地估算。
- Add opt-in shared task token budgets and `hl usage` reporting (`#15`), separating provider counts from local estimates with operator-only top-ups.

- 新增超长上下文按需补读（`#10`）：自动监听器在 `task` / `shared` 模式下附带省略来源引用，并支持受预算与版本校验约束的分页补读。
- Add bounded on-demand omitted context reads (`#10`) for `task` / `shared` listeners with strict scope, freshness and cumulative character guards.

- 新增可选后台常驻与重启恢复（`#11`）：`hl service` 管理用户级后台服务与平台单元文件（`systemd --user`、`launchd`、Task Scheduler XML），默认不写入自启动项，重启后仅恢复 `staged` 结果且零重复调用。
- Add opt-in background service lifecycle (`#11`, `hl service`) with portable user-level units, single-worker locking, staged-reply recovery and zero model calls after revocation or expiry.

- 新增可选 2–6 成员冻结名单、显式宿主/型号、共享额度和手动 peer 绑定；冲突认领、缺复核者或不确定调用升级给操作者。默认双端协议及历史读取兼容。
- Add opt-in frozen 2–6 peer rosters, explicit host/models, shared budgets and manual peer bindings; conflicting claims, missing reviewers and uncertain calls require operator action. Legacy pair runs remain compatible.

- Add opt-in operator-selected JSON artifact verification with exact-version receipts, deadlines, cancellation and revocation; independent results never grant operator acceptance.
- 新增操作者选定的 JSON 产物验证，回执绑定精确版本，支持截止、取消和撤权；独立结果不授予最终验收。

- 新增操作者选择的跨设备离线交接交换：稳定项目/设备 UUID、配对与撤销、冲突 inbox、幂等历史和撤回墓碑。
- Add opt-in offline note bundles with replica provenance, pairing epochs, conflict inboxes and terminal withdrawals. No model calls or live SQLite synchronization.

- 新增双端自主分工、协作请求、认领、证据复核和争议处置。
- Add bounded peer projects with negotiated claims, cited reviews and dispute escalation.

- 新增按计划授权、跨任务预算、离线排队、工作进程守护、分层上下文和暂存结果恢复。
- Add plan-scoped quotas, offline queues, worker supervision, bounded shared context and durable reply recovery.

- 新增本机宿主发现、话题通知和可选的双端唤醒。默认不启动模型。
- Add local host discovery, topic notifications and bounded opt-in Codex / Antigravity listeners.

- 完整交接摘要、按任务追读、记忆来源校验、并发追加和保留历史的恢复。已有客户端仍按版本检查替换写入。
- Full handoff summaries, independent task catch-up, scoped citations, additive updates and forward-only recovery. Replacement writes still require the current revision.

### Upgrade · 升级

Back up the ledger and pause active writers or background services before upgrading. Existing `0.4.0` databases remain compatible; new tables (`task_finding_meta`, token usage, verifier receipts, offline exchange) initialize automatically on demand.

升级前请先备份账本，并暂停正在写入的客户端或后台服务。兼容 `0.4.0` 原有数据库，新表按需自动初始化。

```sh
python -m pip install --upgrade handoff-ledger-mcp==0.5.0
hl doctor
```

## Handoff Ledger MCP 0.4.0

- 新增 `--isolated-instance`，每个 stdio 进程使用独立的临时笔记和上下文。Windows 回执可核验同一目录的两种卷标识。
- Added process-private notes and archives for parallel agents. Windows receipts now recognize both volume serial formats after checking the same directory handle.

- 同一客户端可在独立连接中按角色分开笔记和增量进度。归档支持启动时绑定任务，旧配置保留原有行为。
- 接手时单列决策，支持按 ID 查全文、翻页读取决策、提示重复与可能的冲突。新增本地统计和维护者控制的记忆池复用。
- Added named instances, task-bound archive tools, explicit feed acknowledgements, decision-first recall, retrieval metrics and reviewed local pool transfers. See the four-process roles demo. No new MCP approval tools.

### Task handoffs · 任务交接

- `task_resume` reads the current operator direction, check freshness, open questions and formal review state. Inspect full records with `task_handoff`.
- `context_window` reads a short passage of a planned source. Named clients can share or retract an observation with `context_share`. Pinned memory is deduplicated before clipping.
- `hl doctor` checks two disposable local MCP processes. Existing batch approvals stay unchanged.
- 方向决定、过期提示与审批状态随交接一起显示。按需读取资料片段，支持分享和撤回有来源的结论。自检使用临时仓库，不调用外部模型。

### Upgrade · 升级

Back up the ledger and stop writers before upgrading. Keep existing project paths, agent names and storage locations. Use one process per worker for temporary isolation. A shared connection has one identity.

升级前先备份账本，暂停写入。保留项目路径、客户端名称及存储位置。需要隔离临时笔记时，每个智能体单独启动一个服务进程。共用连接会共用身份。

```sh
python -m pip install --upgrade handoff-ledger-mcp==0.4.0
hl doctor
```

## Handoff Ledger MCP 0.3.0

Set a goal, a file list and acceptance criteria once. Agents can investigate and retry within that scope. If a change needs your judgment, compare the current and proposed values, the reason and the risk. Other work can continue while you decide.

- Use `hl direct` to set a direction, `hl direction` to inspect it and `hl decide` to resolve a specific proposal. The MCP tools cannot issue approvals.
- Use `hl resume` to recheck a checkpoint. History, Git HEAD and file receipts help the next agent identify stale work. Test outcomes are self-reported.
- Existing quick topics need no configuration. Strict tasks keep their own approval and review. Limit shell access separately.

## 中文说明

人定目标、可改文件和验收标准，助手自主实现、调试和重试。需要调整方向时，助手列出建议、理由和风险，人只决定这一项。下一位助手可以沿用已确认的决定。普通轻交接仍然无需配置，正式工单继续独立验收。

## Upgrade / 升级

Stop writers and back up the local ledger first. Upgrade all clients writing to directed topics. Older installations may only retain the last checkpoint. Existing private notes stay under the original client name.

先关闭写入进程并备份本地账本。使用方向设置前，统一升级各写入端。旧版已经覆盖的记录无法找回。更新客户端名称前请核对原有笔记分区。

```sh
python -m pip install --upgrade handoff-ledger-mcp==0.3.0
hl --help
```

[中文手册](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/v0.3.0/README.zh-CN.md) · [English guide](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/v0.3.0/docs/guide.en.md) · [Help us build it / 参与开发](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CONTRIBUTING.md)
