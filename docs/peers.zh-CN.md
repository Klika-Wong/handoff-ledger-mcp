# 本地订阅与模型唤醒

## 一句话接手

`hl run "目标"` 按 antigravity、codex、claude、gemini、opencode 的顺序选择最多两个可识别的客户端，使用已有登录与额度。只有一端时只出初稿。可用 `--only gemini` 单独调用。Claude Code、Gemini CLI 和 OpenCode 默认由各自的客户端选模型。可用 `--from claude:haiku --to opencode:供应商/模型` 指定路线。支持新版 Windows npm 安装的 Claude Code 和 Gemini CLI，以及 OpenCode 2 桌面版内置的命令行程序。无需持久修改客户端配置。

- `hl clients` 只检查本机安装情况。`hl run "目标" --dry-run` 可查询模型目录并预览顺序，不发送目标。
- 两端齐备时默认先显示 Antigravity 初稿，再由 Codex 接手。用 `hl discover` 查询这两端的型号。其他三端的型号和权限由对应 CLI 在实际请求时核验。登录、网关、网络或额度异常会停止，不会自动切换到另一供应商。客户端可能自行保留会话。
- 输入限 1200 字符。目标和回答会写入当前项目账本，命令行可能保留历史。不要输入敏感信息。只发送本轮文字和交接元数据，不附带项目文件、历史话题或记忆。适合文字任务，不能代替代码修改和测试。
- 每次运行生成新话题。用输出中的 `hl resume run-…` 检查结果，或在已绑定的 MCP 客户端用 `task_resume` 读取。遇到错误先检查已保存的版本，不会自动重发。复核只代表第二个模型已回复。加 `--json` 可查看两次答复、接手版本和分段耗时。

## 代码接手

在可信 Git 项目根目录运行。第一次可加 `--dry-run`，只在本机看文件和客户端。默认先确认分享范围，再逐批确认差异。加 `--yes` 会跳过两种确认，允许发送选中的代码片段、写入并在本机直接运行修改后的代码。只对允许共享的可信项目使用。

```bash
hl code "让 Cursor.COLUMN 支持 Windows，保留当前行" --yes
hl code "修复订单金额的取整" --from claude --to codex --fallback gemini --dry-run
hl code "继续修复" --take-over TOPIC --only opencode
```

- 按目标、符号和测试引用给已跟踪的文件排序，最多检查 600 个候选，自动选最多 4 份源码和 4 份测试。可重复传入 `--file` 和 `--test`，最多 64 份源码、16 份测试。只编辑已有源码。自动识别 Python unittest 和使用 node:test 的 JS 文件。
- 不指定路径时，初选之后可再扩展 20 轮，每轮最多 3 份文件，沿用相同的文件数上限。程序比对 Git 索引与工作区中的 Python 导入和 JavaScript 相对引用，提供候选路径。模型可请求其中的文件，复测失败时程序也会从堆栈选择候选。支持按模块名补充对应测试。首次同意分享也授权后续扩展，`--dry-run` 只列首轮候选。手动指定路径会关闭扩展。开头以 # 注释的版权声明留在本机。
- 自动选择的测试全是 `tests/` 下的 Python `test_*.py` 时，加跑 `python -m unittest discover -s tests`。Node 的 `.test.` 文件或 `test/` 目录采用 `node --test`。也可显式指定 `--suite unittest` 或 `--suite node`。未列出 Suite 时只跑所选测试。其他项目命令仍需单独执行。
- 先跑基线，每批改动会备份、写入、复测并记录结果。批量写入失败会尝试恢复本批改动，发现外部改动会停下。全部检查成功才会正常结束。`--relay` 让前一端先改一个层次，复测仍失败就换下一端。
- 自动代码接手从本机已安装的受支持客户端中选择，按需展开 Antigravity 和 Codex 可见的型号，不限制为两个。Claude Code、Gemini CLI 和 OpenCode 采用各自的默认模型。要限定范围，可用 `--from` 和 `--to` 或重复 `--fallback 主机:型号`，也可以指定同一端的其他型号。`--only` 禁止切换。单独使用 `--from` 只指定起点。自动切换可能将当前文件片段和允许分享的记忆发送给多个服务并消耗其额度。
- 自动模式下，同一模型的不同推理强度只取一种。已确认用尽的 Antigravity 第三方共享额度不会重复尝试。模型返回明确额度错误时，丢弃未完成的回复，带着最近完整写入的代码、测试结果、记忆和失败记录接续。Antigravity 的限额提示还须经过 `agy usage --json` 核实。测试通过即停止。每个候选最多两轮编辑，单文件配对及分段交接每个候选一轮。可在发送前跳过确定不可用的候选。普通 429、超时、鉴权错误或无效回复会停止。全部用尽时保留进度，用输出的 TOPIC 恢复。

### 额度恢复后自动续做

只在可信项目中运行 `hl code "目标" --yes --auto-resume`。这会授权之后在无人值守时继续发送选定片段和已允许的记忆、修改本地代码及运行测试。候选用尽且有明确额度错误时，前台退出码 2 表示已转入等待，不能当作测试通过。后台仅重新检查原来明确耗尽的候选。Antigravity 和 Codex 使用只读额度查询，等待从 1 分钟逐步增加至 15 分钟。状态读不到时不会推断已恢复。尚无只读额度接口的客户端至少等 15 分钟后用原任务试一次，间隔逐步增加到一小时，可能产生用量。

在同一个项目运行 `hl recovery list` 查看任务，`hl recovery status 任务编号` 查看详情，`hl recovery cancel 任务编号` 取消。已发出的请求仍可能计费，取消后不再发新请求，尚在等待的回复会在应用前丢弃。等待进程意外退出时，使用 `hl recovery restart 任务编号` 或 `hl recovery revive` 唤醒本项目等待中的任务。不会注册系统服务或开机启动项。电脑需要开机联网。中断时已在执行的任务需复核，避免重复发送。

目标、项目路径、型号、状态和检查点摘要保存在仓库外的用户账本目录。每个任务只允许一个后台进程。恢复前重新核对文件、版本和范围。记录失效、返回结果不明，或所有候选都已尝试且没有待恢复额度时，停止并保留进度。普通测试失败不会无限重试。未启用此选项的命令仍按原来的前台模式运行。

### 按需读取与记忆

- 同一任务按路径、大小和哈希校验文件，单份文件上限 1 MiB。每次给模型最多 8 个片段，默认总共 48 KiB，`--window-kib` 可设为 8 到 96。模型可按文件名和行号再读，最多追加 8 次。未展示的内容不能由模型直接替换。读取和校验会流式扫描文件，片段预算不等于整个进程的内存上限。
- `hl board --memory` 只在本机启用编辑器。长期条目按目标和文件名匹配，短期条目只对当前任务生效，文件夹条目随当前代码片段的目录生效。项目和文件夹条目会固定保留，短期条目遵循当前项目保留设置。旧规则和受保护决策仍走原有审核流程。
- 每条新记忆默认不参与自动代码接手。只有手动勾选的有效条目才可带入，一次最多 4 条、同类最多 2 条，每条正文最多 500 字。关闭整类或使用 `--no-memory` 可停止带入，任务本身的进度仍保留。此开关管辖 `hl code`，其他共享记忆工具仍按原有权限运行。不要保存私密资料。看板显示最近一次检索的标题，不能据此判断模型是否采纳。

### 手动指定单个文件

在可信项目中指定一份待修改的源码和一个现有测试文件。小文件模式会将两份文件的正文发给所选客户端，先确认内容可以共享。测试文件不能成为模型的编辑目标。每轮查看差异后按 y，程序会保存备份、应用修改、执行测试并把结果写入交接。第二端收到的是当前文件、上一轮摘要和测试结果。已有的未提交改动也会作为输入。

```bash
hl code "补齐边界条件，继续修复失败的用例" --file totals.py --test test_totals.py --from claude --to gemini
```

也可以第一轮加 `--only claude`，关闭终端后再接手。下一条命令把 TOPIC 换成第一轮显示的 code- 开头的编号。

```bash
hl code "接着修复" --take-over TOPIC --to opencode --file totals.py --test test_totals.py
```

- 每份不超过 32 KiB 的单文件配对沿用小文件模式。更大的文件自动按片段读取。使用 UTF-8 和项目相对路径。限现有文件。链接、敏感路径、非唯一匹配、重叠修改或版本变化都会阻止写入。备份在项目账本内，注意其访问权限。
- 支持 Python unittest 和 Node 内置测试。测试在本机项目目录执行，可运行项目及模型生成的代码，具有当前用户的本地权限。请先审阅差异，建议使用可丢弃的工作树。`--yes` 会跳过逐轮确认，只能用于可信任务。`--dry-run` 仅检查路径和路线。
- 首轮测试失败可以移交第二端，最后一轮未通过返回非零状态。出现冲突、客户端异常或测试超时时先用 `hl resume TOPIC` 检查，避免重复调用。不会提交或推送 Git 变更。

## 订阅指定话题

从仓库源码安装后，在同一个可信的测试工作树内运行以下命令。

- `hl discover` 查看已安装的宿主、可见型号、在线监听器和最近交付。Codex 优先读缓存，首次登录无缓存时查询 CLI 目录，反重力查询本机模型目录并在真实 ACP 会话中再次核对。型号可见不代表仍有额度。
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
