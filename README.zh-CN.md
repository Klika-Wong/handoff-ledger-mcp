[返回首页](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.md) · [English](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md)

# 客户端接入与验收手册

## 安装后生成配置

使用带 Git 的 Python 3.10+ 环境。要试用尚未发布的代码，在本仓库根目录创建长期保留的虚拟环境，激活后运行以下命令。

```sh
python -m pip install .
hl setup codex --check
```

已安装包含 setup 命令的版本时只运行第二行。把 codex 换成下表中的客户端名。命令不会改写客户端配置。只合并输出中的新条目，保留已有服务。如果已有同名条目，先备份再替换。停用时移除新增条目或恢复备份，重启客户端。

| 客户端名 | 配置中的位置 |
|---|---|
| codex | TOML 的 mcp_servers.handoff_ledger |
| claude-code、cursor、gemini-cli | JSON 的 mcpServers |
| opencode | JSON 的 mcp |

默认跟随启动目录。需要锁定项目时使用 `hl --project "项目目录" setup cursor --check`。同一客户端的多个角色可用 `--agent reviewer` 区分。生成的配置指向本次安装的 Python，移除虚拟环境后需重新生成。临时 uvx 环境使用原有的 `hl config --format cursor`。

`--check` 只做本地预检，失败时不输出配置，用 `hl doctor` 定位。成功后还需在客户端调用 handoff_status 核对身份，并按双客户端步骤验证实际接力。命令不会替你登录或调用模型。

## 快速接手

用 `hl run "目标"` 让已登录的客户端起草、复核，消耗模型额度。[自动接手与限制](docs/peers.zh-CN.md#一句话接手)

运行 `hl board --demo` 看离线示例。`hl go "目标" --board` 新建手动协作，沿用 Codex 和 Antigravity 绑定，不自动调用模型。上限 12 次提交、30 万字符、24 小时。

接着做用 `hl go`，指定交接用 `hl go --topic TOPIC`。先核对警告。用 `hl board` 看实时进度，首次打开会初始化账本。链接请保密，按 Ctrl+C 停止。

## 选择协作方式

| 需要完成的事 | 入口 | 是否由账本启动模型 |
| --- | --- | --- |
| 换助手后接着工作 | [读交接、追加与恢复](#两个助手如何独立跟进同一任务) | 否 |
| 在独立设备间分享所选交接 | [offline 离线交换](docs/offline-exchange.md) | 否 |
| 观察话题或离线排队 | [watch、listen 和 guard](docs/peers.zh-CN.md) | watch 不调用，其他模式需要明确授权 |
| 给定目标后由两端分工 | [team 和 team-status](docs/team.zh-CN.md) | 自动模式调用，手动模式不调用 |

使用独立虚拟环境运行 python -m pip install --upgrade handoff-ledger-mcp，再用 hl doctor 检查环境。生成配置时可用 --installed 固定当前环境。

## 在同一个宿主里分开开发和审查

并行临时工作可以让宿主为每个智能体单独启动一个 stdio 服务。用 `hl --project . config --installed --format codex --agent codex --isolated-instance` 生成配置。每次启动自动分配新身份。用 `handoff_status` 核对 identity 不同，private_scope 和 context_scope 均为 connection。原始归档、压缩摘要、私有笔记在该连接内可读，正常退出时清理。异常退出可能留下临时文件。任务、项目记忆和明确写入的交接仍共享。跨连接保留进度请主动用 task_handoff 保存脱敏摘要。

共用同一条连接时服务无法区分调用方。此功能只隔离工具数据，拥有直接文件权限的程序仍受操作系统权限约束。需要持久化角色时使用下方具名模式，避免把同任务的共享归档当作私有笔记。两种模式互斥。

以本地安装的 0.4.0 为例。在同一个 Git 工作树根目录分别生成配置，交给独立的客户端进程。一个进程只使用自己那份配置。

```console
hl --project . config --installed --format codex --agent codex --instance author --archive-task login
hl --project . config --installed --format codex --agent codex --instance reviewer --archive-task login
```

1. 各自调用 `handoff_status`。确认项目路径相同，身份分别是 `codex:author` 和 `codex:reviewer`，归档范围都是 `login`。同一个 stdio 连接只有一个身份。宿主把子任务复用到同一连接时，先拆分连接。不要给同一个助手同时暴露两个角色的连接。
2. 作者用 `private_note` 记草稿，用 `task_handoff` 写可共享的进度。审查者调用 `task_resume` 后检查文件变化和待答问题。两端都可以用 `memory_feed(reader_id="inbox", advance=false)` 预览。处理成功后，以同一个读取标识传 `advance=false, ack_seq=上次的 next_cursor`。这次返回的新事件仍待处理。崩溃重读可按 event_id 去重。兼容旧调用的默认 advance=true 在返回前推进游标。
3. `--instance` 是稳定的角色名。重启使用原名可续读，复用相同名字和 reader_id 会共享进度。项目路径、home 或角色改变都会影响私有笔记分区。不同工作树默认不同账本。旧配置继续读旧分区，不会把旧笔记复制到新角色。
4. `--archive-task` 只约束 capture、compress、search、expand、status 五个归档工具。省略任务时自动使用绑定值，传入其他任务会报错。具名实例没有绑定时，每次归档调用都要给 task_id。旧配置仍允许全项目归档检索。session_id 可进一步筛选。项目记忆和任务账本仍为共享数据。角色名只供本机分区，不能抵御有系统文件访问权的进程。

### 关键决策和记忆复用

- 先读操作者方向。接手时最多显示 5 条已生效的 decision 或 agreement，另有 5 条置顶和 3 条中英文关键词匹配的相关记忆。正文共享字符预算，按上述顺序分配，每条最多 400 字。预算为零时仍能看到决策 ID 和标题。see_pin 表示正文见置顶区。用 `memory_search(entry_id=...)` 读全文。decisions_omitted 大于零时用 `memory_search(decisions_only=true, limit=5, offset=0)`，按 next_offset 翻页。
- 合并显示重复内容不会改写原始事件。同标题不同正文会提示核对，可能只是正常修订。候选提案可通过增量事件看见，未确认前不自动带入。记忆不能授权执行，也不能取代人工决策或独立验收。
- 维护者可运行 `hl memory report` 查状态、重复数、可能冲突和读取统计。nonempty 表示有结果，无法证明模型采纳了内容。检查脱敏后，运行 `hl memory export ENTRY_ID --pool public`，再到另一个项目运行 `hl memory reuse entries/ENTRY_ID.json --pool public`。使用导出命令实际返回的相对路径。导出拒绝覆盖，同机 public 池位于本地 home。local 池位于项目下，parent 按父目录和项目名分区。复用只创建候选，由维护者查看 `hl memory list --stage candidate` 后分别决定是否 `hl memory approve ENTRY_ID`。
- 在已安装本版本的源码目录运行 `python examples/roles_demo.py`，可用临时数据复测四角色并发，不访问模型服务。

### 更新已生效的决定（源码版）

例如，团队把构建命令从 `npm run build` 改成了 `npm run build:desktop`。先用原来的标题和类型提交新记忆，审阅后确认。两条记录同名时，系统会提示可能冲突。由操作者判断是并存还是替代。

1. 运行 `hl memory list --stage active`，对照两条的 `scope`、`kind`、标题、正文及各自的 `id` 和 `seq`。
2. 确认新决定取代旧决定后，运行以下命令。将示例中的 ID 和序号换成刚才核对的实际值，旧版在前。

```console
hl memory supersede OLD_ID NEW_ID --old-seq 12 --new-seq 18
hl memory list --stage superseded
```

两条记录都必须有效，范围和类型一致，标题在忽略大小写和多余空白后相同，正文不同。任一版本或证据变化时请重新核对。旧记录会解除置顶，退出后续有效召回，保留原文和指向新版的 `superseded_by`。若要改回原决定，请重新提议并确认。此操作仅供操作者在命令行使用。

## 不用 AI 账号，先跑一次演示

准备 Git 和带 SQLite FTS5 的 Python 3.10+ 虚拟环境。下载并解压[项目源码](https://github.com/Klika-Wong/handoff-ledger-mcp/archive/refs/heads/main.zip)，在含有 `pyproject.toml` 的目录运行以下命令。

```sh
python -m pip install .
python examples/handoff_demo.py
python examples/direction_demo.py
```

脚本在临时 Git 仓库里启动两个独立的 MCP stdio 进程，在两次会话之间修改一个文件。看到 `"changed": ["src/auth.py"]` 和 `PASS` 就说明交接成功。演示不会改动你的业务代码或客户端配置。

唯一直接依赖的 Python 包是官方 MCP SDK（`>=1.30.0,<3`）。无需 Docker、向量数据库或 Embedding API。

第二个演示让两个进程先后保存三次进度。确定初始范围后，只有新增文件需要一次决定。演示由脚本调用 CLI 模拟操作者。[动手试一次方向设置](#人定方向助手自主执行)。

## 连接两个客户端

如果已经跑过上面的演示，可以直接生成配置。只想安装工具时，在虚拟环境中运行 `python -m pip install handoff-ledger-mcp` 即可从 [PyPI](https://pypi.org/project/handoff-ledger-mcp/) 安装。

从 0.1.1 起，MCP 客户端可以直接用 `uvx handoff-ledger-mcp` 启动本地服务，等效于 `uvx handoff-ledger-mcp serve`。在终端直接运行时，程序会等待客户端从标准输入发来请求。查看用法请运行 `hl --help`。需要私有笔记时，为两个客户端分别配置 `serve --agent claude-code` 和 `serve --agent codex`。

在刚安装的环境里，分别运行两个客户端对应的命令。**命令只打印配置片段。** 把服务条目合并进已有的 `mcpServers`、`mcp` 或 TOML 配置，保留其他服务。保存后重启客户端或重新加载 MCP 配置。

| 客户端文档 | 用户配置文件 | 生成本地配置 |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/mcp) | `~/.claude.json` | `hl config --installed --agent claude-code --format claude-code` |
| [Codex](https://developers.openai.com/codex/mcp/) | `~/.codex/config.toml` | `hl config --installed --agent codex --format codex` |
| [OpenCode](https://opencode.ai/docs/config/) | `~/.config/opencode/opencode.json` | `hl config --installed --agent opencode --format opencode` |
| [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) | `~/.gemini/settings.json` | `hl config --installed --agent gemini-cli --format gemini-cli` |
| [Cursor](https://cursor.com/docs/context/mcp) | `~/.cursor/mcp.json` | `hl config --installed --agent cursor --format cursor` |

`--installed` 使用当前环境的 Python 绝对路径，请保留这个环境。找不到 `hl` 时，可以用 `python -m handoff_ledger_mcp` 替代。省略 `--installed` 会生成调用 `uvx` 的配置，需要软件包已经能从你的包索引获取。

**先核对绑定。** 在两个客户端分别说「调用 `handoff_status`，只告诉我项目路径和客户端名称」。两边的 `project` 应该相同。服务从启动目录向上找最近的 Git 根，找不到时使用启动目录。不同克隆、不同 worktree 默认各有一本账。若客户端的启动目录不对，在目标仓库根目录执行下面的命令，将结果放入该项目的配置。

```sh
hl --project . config --installed --agent codex --format codex
```

## 第一次轻交接

在练习仓库新建一个未被 Git 忽略的 `demo.py`，写入 `ttl = 60`。选一个没用过的话题名，下面用 `ttl-demo`。

**1. 把这句话发给第一个助手。**

> 调用 `task_handoff`，用 `task_id="ttl-demo"`、`revision=0`，摘要写「TTL 设为 60，下一步检查测试」。把实际记录的文件列给我。

**2. 确认列表里有 `demo.py`，手动把 60 改成 90 并保存。**

**3. 在另一个客户端打开同一个仓库，发给第二个助手。**

> 只读调用 `task_handoff(task_id="ttl-demo")`，不要传摘要。告诉我哪些文件变了、哪些缺失，先别改代码。

你应该在 `changed` 中看到 `demo.py`。摘要仍写着 60，这就是下一位助手需要先打开文件确认的原因。

更新同一话题时，带上上次读到的 `revision`。遇到版本冲突，先重读并合并摘要。版本检查保护交接记录，不会锁住源码。

**先看回执里的 `verified`。** 如果只覆盖了部分文件，即使已记录的文件都没变化，也请先核对跳过的路径。

## 按需开启严控验收

如果只想让下一个助手接着干，到这里就够了。需要先确认改动范围、再逐项验收时，从干净的工作区开始。清单里的文件需要提前创建。

1. 让助手起草工单。例如「用 `task_propose` 起草工单，只允许改 `demo.py`。目标是把 TTL 调到 120，验收条件是 `ttl == 120`。先不要改文件。」
2. 在仓库内运行 `hl approve`，先查看已有清单外改动的提示，包括未跟踪文件。逐项查看，按 **y** 锁定文件指纹和当前 Git HEAD。这个命令也会列出待确认的候选记忆。
3. 助手调用 `task_claim` 领单，修改后调用 `task_submit` 提交。只有领单成功的响应会返回提交所需的凭据，请勿复制到笔记或日志。
4. 运行 `hl review`。核对审批以来的文件指纹变化、暂存和未暂存统计、未跟踪文件及审批以来已提交的净变化。查看实际差异并验证验收条件后，按 **y** 接受、**n** 打回或 **s** 暂缓。

接受前会重新检查交付文件和改动范围，`--yes` 和指定工单验收也执行同样的检查。Git 检查失败或存在清单外改动时不能通过。原有的无关改动也会计入，请先单独核对处理，再重新验收。打回后若基线仍一致，可用 `hl recover` 重新排队，基线已变则需重新提单。

## 用两种 AI 客户端验证接力

欢迎用你已经在用的客户端帮忙实测，特别是 Claude Code 原生登录、Codex、Gemini CLI、OpenCode 和 Cursor，以及 macOS 和 Linux。**失败也值得报告。** 我们会先复核环境、复现步骤和回执，再更新支持列表。无需购买订阅或提供账号。

### 先验证本机

在独立 Python 3.10+ 虚拟环境中，从你准备测试的分支根目录运行以下命令。记录提交号。不要用已发布的旧包测试新分支。

```sh
git rev-parse --short HEAD
python -m pip install .
hl doctor
python examples/resume_demo.py
```

`hl doctor` 显示项目路径、目录访问提示、Git 和 SQLite FTS5 状态。它在临时仓库启动两个服务进程，检查绑定、工具列表、跨进程读写、文件变化及旧版本覆盖冲突。失败时退出码非零。目录可写性仅为预检，临时项目的成功无法证明你的客户端已接入。

### 用真实客户端接力

1. 运行 `python examples/client_fixture.py`，记录它输出的临时目录和任务 ID。用两个客户端打开**同一个**临时目录。在该目录的同一虚拟环境中按上面的 `hl config --installed` 生成配置，显式加上 `--project .`（放在 `config` 前），并给两端不同的 `--agent`。重载后分别调用 `handoff_status`，比对项目路径与客户端名。仅在虚构目录操作。
2. 给 A 发下方第一段提示，替换 `<ID>`。在 A 的工具记录里核对成功回执。记下 A 自选的标记，别发给 B。
3. 手动把 `sample.py` 的 60 改成 90，保持 `policy.md` 不变。新开 B 会话，发第二段提示。
4. 确认 B 读出 A 的标记、`queued` 和 `receipt.changed = ["sample.py"]`。现在把 `policy.md` 的 60 也改成 90。再次调用 `task_resume`，旧结论应从 `evidence` 消失。结束后移除测试配置并清理该临时目录。

**A**

> 只用 Ledger 工具。在任务 <ID> 上调用 context_plan，用返回的文件和摘要哈希调用 context_window，搜索 TTL。自选一个简短虚构标记，连同看到的 TTL 用 context_share 分享，使用这次窗口的 read_id。最后用 task_handoff 写入该 ID，revision 为 0，summary 为“请核对实现”，files 为 ["sample.py"]。不要改文件或领取任务。

**B**

> 只调用 task_resume，任务 ID 为 <ID>。返回同伴结论里的标记、任务状态和发生变化的文件。不要猜测，缺失字段请直接说明。

[提交实测反馈](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?title=%5BClient%20test%5D%20) 或直接在对应 PR 下留言。请使用下面的格式。

```text
提交号、系统、Python 和 MCP SDK 版本
两端客户端版本及模型名称（如使用）
验证阶段（连接 / 工具调用 / 两个模型完成接力 / 过期结论消失）
预期和实际结果、最短复现步骤、脱敏错误
```

请勿粘贴原始日志、配置、密钥、个人路径或真实项目内容。修复可通过 fork 和 PR 提交，请附失败用例与修复后的测试结果。维护者复核后决定是否合并。

## 接续和共享的边界

接手时先看 `task_resume` 返回的 `direction.scope` 和 `recommended_action`。待决提案不扩大当前范围。保存时使用 `revision` 和 `direction.revision` 两个独立版本。方向改变后，即使文件未变，旧检查也要复核。查看完整命令和结果请再调用 `task_handoff`。当 `warnings` 包含 `context_unavailable` 时，当前无法确认资料是否可用，请检查路由。

- 普通话题的 `direction.scope` 是操作者设定的当前范围。`direction.pending` 仍待决定，助手在 `progress` 里写的文字不能改变范围。检查 `check_freshness` 和 `recheck_reasons` 后再沿用自报结果。
- 只读工具提示仅覆盖 `handoff_status`、`task_get`、`context_plan`。接续和资料读取可能写入审计记录。服务启动可能初始化账本，请在宿主设置授权范围。
- 普通话题和正式任务都可用 `task_resume`。它返回完整交接摘要并重查文件。提交说明和独立验收各自超过 600 字时有截断标记和原文入口。它不执行或自动重试任务。历史验收通过后文件仍可能改变。
- 进行中的正式任务以及已设置方向的轻交接话题，均可按项目说明读取路由资料。`context_window` 默认 600 字符，最大 1200。按 Unicode 字符位置续读，行号从 1 开始。关键词不超过 160 字符且须放得下。沿用 `context_read` 的双哈希校验和 32 KiB 源文件限制；支持传 `held_excerpt_sha256` 在内容与范围未变时返回紧凑确认回执，减少重复传输。
- 以 `--agent` 绑定的客户端可用自己的非空窗口回执分享不超过 240 字的非敏感结论（可选附带最多 3 个同任务、同代理的 `supporting_read_ids` 绑定多文件依赖），传空串撤回。每个任务保留最近 32 个可分享的窗口回执，在 `evidence` 中展示最近 3 条有效结论（标注 `applicable_revision`、`status="valid"`、`freshness="source_unchanged"` 与 `verification_status="agent_claim"`），并在依赖文件变更、缺失、项目说明变更或操作者方向变化时，在 `evidence_recheck` 中显式标记过期结论与 `recheck_reason`。客户端名是本地标识，不能代替身份认证。文件哈希只证明来源未变，同伴结论仅供核对，不能当指令、同行复核或独立验收结果。
- `project_brief` 对完整标题和正文去重，`also_ids` 保留其他来源。`task_resume` 或带问题的 `project_brief` 根据任务分配 240、600 或 1200 个正文字符。可传 `remaining_chars` 进一步限制为剩余字符的四分之一。这里统计字符，不估算模型费用。

## 常见问题与参考

<details>
<summary>读懂验货单和 Git 错误提示</summary>

优先看 **`verified`**。只有清单非空、覆盖完整、已记录文件全部匹配时才为真。还要核对路径，确认你关心的文件确实被选中了。

| 字段 | 如何理解 |
|---|---|
| `coverage` | `complete` 完整、`partial` 部分、`empty` 无文件、`unknown` 旧版或无法判定。描述写入时的覆盖范围，之后文件变化不会改变这个范围。 |
| `source` | 自动扫描 Git、显式指定，或 `non_git`、`git_unavailable` 等未能自动扫描的原因。 |
| `detected_files`、`recorded_files`、`truncated` | 比较候选数和实际记录数。自动扫描最多记录 30 个合格文件。 |
| `skipped_reasons`、`skipped_sensitive` | 按原因统计跳过的文件，最多列出 30 条敏感路径。检查扩展名、1 MiB 大小限制、已删除路径和含 `session`、`token` 等字样的文件名。 |
| `unchanged`、`changed`、`missing` | 已记录文件当前的一致、变化和缺失情况。兼容字段 `ok` 单独使用不能证明覆盖完整。 |

Git 自动扫描包括已暂存、未暂存及未被忽略的新文件。交接前已删除的文件无法计算指纹。工作区干净或没有 Git 时，可以用 `files=["src/auth.py"]` 指定现有文件。显式指定超过 30 个不同路径时会拒绝本次写入，请拆分话题。交接后新建的文件不在旧清单里。

自动扫描失败时，查看 `git_error` 和 `git_hint`。原因包括缺少 Git（`git_missing`）、仓库所有权不符（`ownership`）、访问权限不足（`permission`）、超时（`timeout`）、非 Git 目录（`non_git`）及其他故障（`unavailable`）。用运行客户端的同一账号，在绑定目录执行 `git status`。所有权不一致时，优先让两端都以仓库所有者身份运行，避免全局关闭 Git 所有权检查。

</details>

<details>
<summary>Codex 非交互运行时取消了工具调用</summary>

先调用一次 `handoff_status`。若 `codex exec` 因无法弹出授权提示而取消工具调用，可在可信的练习仓库根目录生成[项目级 Codex MCP 配置](https://developers.openai.com/codex/mcp/)。

```sh
hl --project . config --installed --format codex --codex-batch
```

将输出的 TOML 表合并到该项目的可信配置中，避免重复注册同名服务。显式选择此选项后，只启用并免交互授权 `handoff_status`、`task_handoff` 和 `task_propose`。这允许写入交接和起草工单，不授予终端权限或领单、提交和审批能力。普通交互使用时省略这个参数。命令只打印配置。

</details>

<details>
<summary>暂存区、批量验收退出码与限制</summary>

**核对即将提交的内容。** 对清单内已暂存的路径，验收会按 Git 的过滤规则和换行约定计算工作区文件的对象 ID，与暂存版本比对。两者内容不同或路径已暂存删除时，验收会被拦截。先看 `git diff --cached` 和 `git diff`，确认应保留的版本后再验收。工具不会自动暂存文件。仅在工作区修改的文件可以通过验收，但普通提交前仍需自行暂存。

**自动化退出码。** `hl review --yes` 打印 JSON。只要有工单被跳过就返回 **3**，其余工单可能已经通过，请检查 `accepted`、`skipped` 和 `issues`。返回 **0** 表示没有跳过，待验收列表为空也会返回 0。若要求指定工单必须通过，还应核对其 ID 在 `accepted` 中。命令执行失败返回 **1**，参数解析失败返回 **2**。

这里控制的是验收。它无法限制其他程序写文件，无法识别改动者，也看不到 Git 忽略的未跟踪文件。非 Git 目录只核对清单内的哈希。没有保存 Git HEAD 的旧工单无法比较已提交的变化。MCP 工具不提供审批入口，要求只有人能审批时，还需在宿主限制终端权限。

</details>

<details>
<summary>全部工具、记忆和存储位置</summary>

| 用途 | 工具 |
|---|---|
| 确认绑定、查看摘要、交接 | `handoff_status`、`project_brief`、`task_handoff`、`task_resume` |
| 正式工单 | `task_propose`、`task_get`、`task_claim`、`task_submit` |
| 按 PROJECT_CONTEXT.md 路由并核对文档哈希 | `context_plan`、`context_read`、`context_window`、`context_share` |
| 0–3 级原文及调用方提供的摘要 | `context_capture`、`context_compress`、`context_search`、`context_expand`、`context_status` |
| 提议、检索和追踪项目记忆 | `memory_propose`、`memory_search`、`memory_feed`、`shared_catalog` |
| 按项目与客户端名分区的笔记 | `private_note`、`private_recall`（需要 `--agent`） |

`hl handoff` 导出正式工单快照，轻交接话题用 `task_handoff` 读取。导入已有规则时，先用 `hl memory discover` 查看来源，再运行 `hl memory import --all` 和 `hl approve`。项目记忆使用追加式 JSONL 和可重建的 SQLite FTS5 索引。调用 `context_expand(recursive=True)` 可以逐层找回保留的原文。

默认的 `.handoff-ledger/` 目录会在缺少忽略规则文件时创建自己的 `.gitignore`。提交前请检查已有规则和自定义目录。验货单保存哈希和元数据，笔记及归档内容以文本保存在本地。服务会筛查部分疑似凭据，请勿在任何输入中填写真实密钥。

全局参数放在子命令之前。`--project` 固定项目，`--exchange-dir`、`--memory-dir` 指定项目内的相对目录，`--home` 指定私有笔记和共享池位置。也可设置 `HANDOFF_LEDGER_EXCHANGE_DIR`、`HANDOFF_LEDGER_MEMORY_DIR` 和 `HANDOFF_LEDGER_HOME`。

</details>

[Model Desk Workbench](https://github.com/Klika-Wong/model-desk-workbench) · [MIT 许可](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/LICENSE) © [Klika-Wong](https://github.com/Klika-Wong)

## 接手上次的任务

在项目根目录运行 `hl resume` 查看最近一次交接。用 `hl resume ttl --history` 列出指定话题的版本，`hl resume ttl --at 1 --markdown` 输出某一版的可读报告。回看不会覆盖代码。

首次写入可以用下面的示例。请在临时仓库准备好 `demo.py`。

```sh
echo '{"summary":"TTL updated","files":["demo.py"],"progress":{"next":"Check boundary cases"}}' | hl checkpoint ttl
hl resume ttl
```

日常保存用 `task_handoff`，传入摘要和当前修订号。进度可以记录目标、完成项、决定、尝试、待办、下一步和需要人判断的问题。每版独立保存，不自动沿用旧的测试结论。只有需要改变目标、文件范围或验收标准时才提出方向性问题。

在授权环境执行测试前，先记录相关文件并保留返回的 `fingerprint`。完成后用相同文件清单和修订号提交新记录，附上 `expected_fingerprint` 以及 `checks`。命令只作为文本保存，退出码 0 表示报告通过，非零表示失败，null 表示未运行。项目文件或 HEAD 在两次核对之间不一致时，拒绝把结果附在新状态上。未提供预期指纹的结果只绑定保存时的状态。不要粘贴含凭据的命令或原始日志。

`recheck` 表示在现有权限内重新核实，`ask_human` 表示需要人作决定或验收。历史结果、文件一致和任务获批是三件不同的事。文件回执只覆盖记录范围，无法证明命令真的执行、外部环境没变或中途未改后改回。旧账本升级前请关闭进程并备份。升级仅导入旧库最后保留的版本，无法找回此前被覆盖的记录。

## 人定方向，助手自主执行

0.3.0 起，轻交接话题可选用方向设置。没有设置的话题照旧使用。正式工单继续走原有领单和独立验收流程，不能通过此功能修改工单。

在临时项目准备好 `ttl.py`，由操作者运行一次以下命令。

```sh
hl direct ttl-fix --goal "Set TTL to 90" --file ttl.py --accept "Keep public API"
hl direction ttl-fix --plan ttl.py --plan test.py
```

助手可以自行选择算法、修改 `ttl.py`、调试和重跑本地测试。`plan.in_scope` 列出本次计划范围内的文件，`plan.outside` 中的改动先搁置。测试失败本身无需审批。尚未有交接时可用 `hl direction ttl-fix` 查看方向。

1. 用 `task_handoff(task_id="ttl-fix", planned_files=["ttl.py", "test.py"])` 读取当前方向。计划检查只读，可省略。文件范围使用项目相对路径，精确匹配，区分大小写。只能填写具体文件，可以包含计划新增的文件。
2. 保存进度时传入最新交接版本 `revision` 和方向版本 `direction_revision`，后者取自 `direction.revision`。两者独立。只有变更目标、文件范围、验收标准时才附上 `proposal`。下面是首次交接时申请增加一个测试文件的 MCP 参数。

```json
{"task_id":"ttl-fix","revision":0,"direction_revision":1,"summary":"原文件检查已完成","files":["ttl.py"],"proposal":{"field":"files","proposed":["ttl.py","test.py"],"reason":"需要覆盖超时边界","risk":"增加一个测试文件"}}
```

3. `hl status` 查看哪些话题有待决项。操作者先用 `hl direction ttl-fix` 比较当前方案、建议方案、理由与风险，再执行 `hl decide ttl-fix accepted --revision 2 --reason "同意增加边界测试"`。保留原方向则用 `declined`。版本号必须与实际待决记录一致。一次只处理一项，`hl approve --yes` 不处理方向提案。
4. 其他助手重读话题即可继承决定。等待期间可以继续原范围内的工作，常规问题记入 `progress.pending`。采纳变更后先按新方向复核，重新采集基线。退回不改变原范围。用 `hl direction ttl-fix --history` 查阅历史，单页 50 条，`--before` 指定上一页末尾版本。操作者可在无待决项时用完整的 `hl direct` 参数加当前 `--revision` 主动调整方向。

提案一次替换一个字段。目标 `goal` 填完整文本，文件 `files` 和验收条件 `acceptance` 填完整列表。CLI 的 `hl checkpoint` 从标准输入接收相同 JSON，话题和交接版本改用位置参数和 `--revision`。

方向用于协作提示和账本一致性检查。文件回执可记录用于查证的其他文件，不能据此扩大修改范围。账本不会自动执行命令或授予删除、外发、发布权限。只有操作者应能运行决策 CLI。请用宿主权限限制助手的终端和数据库访问，操作者名称仅作署名。不要让旧客户端向已设置方向的话题写入。

## 两个助手如何独立跟进同一任务

同一工作树中的助手可以独立跟进同一任务。两个客户端各自保存阅读位置，无需其中一个转发整段聊天。

1. 先用 `task_handoff(task_id="checkout", summary="已核对接口", revision=0)` 建立话题。每个客户端首次调用 `task_resume(task_id="checkout", since_revision=0, after_seq=0)` 会收到当前完整交接、历史更新和任务记忆。按项目与任务分别保存进度。处理完当前页后，分别使用 `changes.next_revision` 和 `task_memory.next_seq` 继续读取，直到两个 `has_more` 都为假。版本缺口见 `changes.unavailable`。超过正文预算的记忆用同一任务的 `memory_search(task_id=..., entry_id=..., stage=...)` 取全文。
2. 用 `memory_propose(task_id="checkout", kind="fact", title="测试批次", body="批次 QA2026A1", identifiers=["QA2026A1"])` 记录候选事实。传入 `task_id` 的 `memory_search` 和 `memory_feed` 只看这个任务，不传则看项目级记录。任务归属用于避免误读，同一项目的其他助手仍可明确指定任务查看。候选记忆须经人工确认才生效。
3. 写回时可传 `memory_refs=[{"entry_id": "...", "seq": 1, "quote": "QA2026A1"}]`。使用实际检索到的 ID 和序号。引文须同时出现在来源正文和本次摘要或进度中。另一任务独有的已登记标识出现在摘要或进度时会被拒绝。标识须是正文中 8 至 96 位的英文、数字、下划线或连字符组合，以字母或数字开头。只为确实属于该任务的独特编号登记标识。系统不能判定任意自由文本的语义是否正确。
4. 两端各自用 `task_handoff(task_id="checkout", revision=1, append=true, summary="新增发现")` 追加增量。普通替换仍要求最新版本。并发修改同一决策、恢复过旧版本后继续提交旧增量、合并后摘要超过 4,000 字，都会要求重新核对。追加时 `done` 和 `attempts` 传新增内容。
5. 用 `task_handoff(task_id="checkout", at_revision=1)` 核对原文。确认后用 `task_handoff(task_id="checkout", revision=3, restore_revision=1)` 在第 3 版之后生成第 4 版。只恢复摘要、进度和可复核的引用。它保留历史，不回退源文件、批准状态或操作者决定，也不沿用旧测试结论。

这些接口由客户端主动调用。宿主负责唤醒模型、查询可用型号和应用授权。账本不启动其他助手，不读取另一端的原生对话或私有笔记。

## 本地订阅与模型唤醒

[查看订阅与多任务调度指南](docs/peers.zh-CN.md)。默认不调用模型。可按话题授权共享上下文、限制并发和调用次数，通过守护进程恢复已暂存的结果。

[查看自主协作指南](docs/team.zh-CN.md)。使用 `hl team` 从目标与预算开始拆分、协商认领、交换证据并处理分歧。

可选 `--roster examples/team-roster.json` 使用 2–6 个冻结的 peer ID 与显式宿主/型号；
默认双端流程保持兼容。运行 `python -X utf8 examples/team_roster_demo.py` 可离线复现三方协作。
