# 本地订阅与模型唤醒

从仓库源码安装后，在同一个可信的测试工作树内运行以下命令。

- `hl discover` 查看已安装的宿主、可见型号、在线监听器和最近交付。Codex 读取 CLI 型号缓存，反重力查询本机模型目录并在真实 ACP 会话中再次核对。型号可见不代表仍有额度。
- `hl watch --topic checkout --idle 60` 输出换行分隔的 JSON。通知包含任务版本、记忆事件编号、宿主和状态，不含记忆正文。保存已处理的版本号和序号后，可用 `--since-revision` 和 `--after-seq` 继续追读。此模式不调用模型。
- `handoff_status` 的 `peers` 字段提供在线状态和最近 30 条交付。普通 MCP 客户端无法通过工具注册监听器或改变调用上限。

**只有在允许把这个话题的共享摘要和进度发送给所选提供方时才启动监听器。** 同项目里的其他写入者可以触发调用并消耗额度。以下示例使用合成数据，在两个独立终端分别启动。先用本机目录确认示例型号可用。

```sh
hl listen --topic checkout --host antigravity --model gemini-4-neon-high --brief "计算数量和单价的小计" --limit 1 --idle 240
hl listen --topic checkout --host codex --model gpt-6-astra --brief "复核小计并加运费" --follow-up --limit 1 --idle 240
```

两边都显示 listening 后，由绑定 codex 的 MCP 客户端在全新普通话题上写入 `task_handoff(task_id="checkout", summary="数量 37，单价 23，运费 16", revision=0, files=[])`。反重力接收更新并追加结果。Codex 已开启复核，因此再接一次。反向操作时交换两边的职责与复核选项。不要同时用两个不同的客户端重复发布同一笔订单。

- 监听器在前台运行。默认一次调用，空闲 60 秒退出。关闭进程可停止监听。每个项目、话题、宿主仅允许一个活跃监听器。已停机期间不会自动补跑。
- 仅对新写入的无方向约束普通话题唤醒。正式任务、带人工方向的任务、恢复操作、待人决定的问题、私有笔记和单独的记忆变动不触发模型。任务记忆可通过 watch 和 task_resume 主动追读。
- 两端权限对称。排除自己的更新，只在明确指定 `--follow-up` 时对第一轮自动回复再复核一次。积压更新合并到最新版本，旧回复不会覆盖新版本。所有参与方都须使用升级后的写入端。
- 默认只把当前话题标识、摘要、进度与基本版本信息发给宿主。自动回复仅追加文本，最多 1,200 字，并受交接总长度 4,000 字的限制。没有代码执行、审批或验收权限。模型以本机 CLI 的账号运行，受宿主自身设置和数据政策约束。
- 如果写回状态是 uncertain，先核对原宿主回执和账本历史。returned 表示监听器已拿到结构化回复，done 表示回复已写入账本。不要自动重发未知结果。

### 多任务常驻调度

在可信项目上，由操作者在项目外保存并审核计划，例如 `../peers.json`。每条路由限定话题、宿主、精确型号、固定指令、上下文范围和调用次数。下面的计划最多调用两次模型。

```json
{
  "calls": 2, "chars": 240000, "parallel": 2, "ttl": 3600,
  "routes": [
    {"topic":"checkout","host":"antigravity","model":"gemini-4-neon-high","brief":"核对订单","context":"task","limit":1,"follow_up":false},
    {"topic":"audit","host":"codex","model":"gpt-6-astra","brief":"核对验收要求","context":"shared","limit":1,"follow_up":false}
  ]
}
```

```sh
hl authorize --plan ../peers.json
hl guard --plan ../peers.json --approval <ID>
hl control --approval <ID> --action status
hl control --approval <ID> --action pause
hl control --approval <ID> --action resume
hl control --approval <ID> --action revoke
```

用首条命令返回的编号替换 `<ID>`。在另一个终端查看、暂停、恢复或撤回授权。不要让模型自行执行授权命令。计划、数据库和宿主程序都要由可信用户控制。具有本地文件写权限的人仍能改变账本。授权按项目和计划生效，普通 MCP 工具没有授权入口。不同计划独立计量。

- `head` 默认只发送当前交接。`task` 增加本话题历史和生效记忆，按置顶、决定和风险优先。`shared` 额外发送最多 5 条已置顶的项目记忆，正文总预算为 1,200 字符。历史最多检查最近 100 版，按 20,000 字符选取。任务记忆最多 200 条、80,000 字符。省略数量见 `omitted_history` 和 `omitted_memory`。请勿把隐私内容写进共享区。
- `calls` 限制计划内总尝试数，`limit` 限制单路由，`parallel` 限制并行数。`chars` 统计发送的任务 JSON 字符，不含固定提示词和输出，不能代替提供方的费用或 Token 限额。调用前原子扣减，结果未知时不返还。暂停期间继续排队。撤回阻止后续派发和写回，已发出的请求可能计费。
- 如需按任务共享 Token 预算，可在计划中额外显式设置可选字段 `"tokens"`（以及可选的 `"token_output_reserve"`，默认 400）。每次派发前会在事务内按 `utf8_bytes_div_4_ceil` 预扣输入估算与输出预留；若下一次派发将超出余量，调度会自动暂停并在 `pause_reason` 中说明原因，仅允许操作者通过 `hl control --approval <ID> --action add-tokens --tokens <N>` 追加额度后再 `resume`，普通 MCP 工具无法提额。用 `hl usage [--topic <话题>] [--approval <ID>]` 可查看各智能体与任务汇总，且提供方实测计数、本地估算与缺失（`null`，区别于 `0`）分开展示，缓存命中 Token 不会重复计入总计。
- **缺计量策略**：完整提供方计数用于结算；已返回有效答复但部分计数缺失时，保留已知计数并用本地估算补齐缺项（`partial_estimate`），全部缺失时使用 `estimated`。已知缓存计数不会丢弃，包含在输入中的缓存计数也构成缺失输入总量的下界。`cached_input_tokens` 是输入子集，等值的 `cache_read_tokens` 别名不会改变其含义；单独的 `cache_read_tokens` 默认与输入分离，可用 `cached_included_in_input` 显式指定。`cache_write_tokens` 按独立计数相加。未知调用结果将整个预留额度记入已用预算，不自动重试或返还额度。本地输出未知时，估算总计为 `null`，并标注 `partial` 和未知输出次数。
- **可观测边界**：此报表覆盖话题 listener（`listen`、`guard`、`supervise`）派发，暂不覆盖 `team`。无法观测账本之外的独立宿主调用、手动命令行/界面会话或外部重试。内置宿主适配器目前只返回文本；提供方计数来自返回 `ReplyWithUsage` 的 responder，离线演示使用合成计数。输入估算只覆盖任务 JSON，输出估算只覆盖有效摘要，不含宿主提示词、操作者 brief 或隐藏输出；输出预留也不是宿主生成上限。本地估算仅作运维参考，不构成精确计费承诺。
- 追加额度会更新现有授权；重启仍使用原计划文件与原授权 ID。用 `python -X utf8 examples/token_budget_demo.py` 离线验证并发预留、重复答复、缺计量与未知结果。
- `ttl` 从授权时开始计秒，最长 7 天。授权后产生的新事件可离线排队，同一话题只处理最新版本。`guard` 在前台守护工作进程，异常退出最多重启三次。`supervise` 适用于已有外部进程管理器的环境。停止整个守护进程不会撤权，重新运行原命令可继续。没有安装系统服务或开机启动项。
- `staged` 表示模型答复已暂存，恢复只提交已有答复。版本冲突、记忆改变和撤权都会阻止旧答复写回。`uncertain` 表示缺少可提交的回执，需要核查宿主，不自动补发。`hl listen` 是临时授权，硬退出后租约过期即失效。需要跨重启恢复时用持久计划。

### 可选后台常驻与自动恢复（`hl service`）

安装依赖包、启动 MCP 服务（`hl serve`）或运行普通 CLI 命令**绝不会**自动注册系统服务或写入开机启动项。只有在操作者为已授权的持久计划显式选择后台常驻时，才通过 `hl service` 管理用户级后台服务目录（默认 `~/.handoff-ledger/services/<name>`，可用 `--home` 隔离）并生成可移植的平台服务定义（Linux `systemd --user`、macOS `launchd` LaunchAgent、Windows Task Scheduler XML）：

```sh
hl service install --name nightly --plan ../peers.json --approval <ID>
hl service start --name nightly
hl service status --name nightly
hl service stop --name nightly
hl service restart --name nightly
hl service disable --name nightly
hl service remove --name nightly          # 追加 --revoke 可同步撤回授权
```

- **自启动严格显式开启。** 默认不加 `--autostart` 时，只把平台单元文件保存在 `~/.handoff-ledger/services/<name>/units/` 下，不改动任何系统启动目录；显式传入 `--autostart` 也只写入用户级目录（或 `--unit-dir`），并打印对应的 `systemctl --user` / `launchctl` / `schtasks` 启用与移除命令。
- **停用与卸载。** `hl service disable --name <name>` 删除用户级自启动单元文件并保留服务记录；`hl service remove --name <name>` 会先优雅停止后台进程，再清理自启动单元与服务目录（若已手动注册到系统管理器，先按提示执行对应的 disable/bootout/Delete 命令）。
- **跨进程与重启安全边界。** 每次启动/重启都会重新校验绑定项目、计划文件 SHA-256、剩余调用/字符预算、过期时间与撤权状态；内核文件锁 + SQLite 租约围栏确保单 worker 独占；崩机或重启后仅提交已 `staged` 的答复（零重复模型调用）；存在 `uncertain` 交付时拒绝盲目重放；撤权后拒绝启动（零模型调用）。

### 超长上下文按需补读

`task` / `shared` 的自动包会附带 `omitted_memory_refs`、`omitted_history_refs`，以及共享模式下的 `omitted_project_refs`。引用包含来源、精确范围、版本与省略原因，也覆盖压缩的历史和截断的项目置顶内容。每类引用最多 100 条；整数 `omitted_memory_refs_truncated`、`omitted_history_refs_truncated`、`omitted_project_refs_truncated` 分别统计未列出的额外来源引用数，也计入压缩或截断的来源。大于零表示引用覆盖不完整，监听器没有引用列表分页能力，不能补读未发出的引用。历史引用只在当前包的话题内解析。

引用缺失时可在既有权限下手动按范围查阅：用 `task_resume(task_id="north", after_seq=0)`，沿 `task_memory.next_seq` 分页，再用 `memory_search(task_id="north", entry_id="...", stage="active")` 读取被截断的记录；历史用 `task_handoff(task_id="north", history=true)` 配合 `before` 翻页，再指定 `at_revision`。项目记忆仅在已获准共享项目内容时使用不带 `task_id` 的 `memory_search`。这些是独立手动接口，不增加监听器权限，也不代表所有省略来源均可自动读取。

Codex 和反重力监听适配器除接受 `{"summary":"..."}`，也接受一次只读一个来源的请求：

```json
{"read_omitted":{"ref":"memory:<entry-id>","cursor":0,"size":1200,"query":"关键词"}}
```

`size` 为 1–4,000 个来源文本字符，默认 1,200；`query` 为可选的、不区分大小写的字面搜索，最多 200 字符。记忆和项目置顶内容的游标以正文原文计量。历史引用与片段标记 `text_format="handoff_json"`，来源文本为含 `revision`、`author`、`summary`、完整 `progress` 的确定性 JSON；其 `chars`、搜索、游标、`next_cursor` 和 `next_match` 均以该 JSON 文本（含转义）计量，分页可能切开 JSON，可按游标顺序拼接还原。下一次调用收到原始包及 `omitted_reads`，其中保留来源版本和有界片段。模型只能选择包内已经发出的引用，不能改话题、上下文模式、版本或预算。`head` 不允许补读，不打开私有笔记库。

每轮派发前重新检查记忆、交接版本、监听租约和操作者授权。完整补读包在扣除计划额度和调用宿主之前，执行与初始包相同的校验，包括拒绝疑似凭据或私钥；被拒绝的续轮不会新增计划调用或输入字符计费。每次宿主调用均扣除原计划 `calls` 和路由 `limit`；一次补读后回答至少需要两次额度。重发的原始包和已有片段也重复计入 `chars`，并受单次交付累计 150,000 JSON 字符上限约束；不含固定提示词和输出。超限、来源过期或撤回、授权撤回都会停读，不发布部分答复，也不自动重试。

可信 Python 集成可使用 `OmittedContextReader` 固定来源版本并累计预算；用 `initial_input_chars` 计入已发送的 JSON，用 `charge_input` 计入其他或重复输入。独立 `read_omitted` 仅是单页底层接口，调用者负责维护剩余预算和版本约束。这两者都不是 MCP 工具或跨进程持久授权。运行 `python -X utf8 examples/omitted_context_demo.py` 查看超长合成材料示例；离线监听测试另覆盖真实适配器调用链。
