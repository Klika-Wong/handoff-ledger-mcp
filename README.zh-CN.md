[返回首页](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.md) · [English](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/docs/guide.en.md)

# 客户端接入与验收手册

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
| 确认绑定、查看摘要、交接 | `handoff_status`、`project_brief`、`task_handoff` |
| 正式工单 | `task_propose`、`task_get`、`task_claim`、`task_submit` |
| 按 PROJECT_CONTEXT.md 路由并核对文档哈希 | `context_plan`、`context_read` |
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
