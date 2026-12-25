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
