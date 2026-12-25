# 两个 Agent 自主协作

需要自选 2–6 个 peer 的名单，请看本文末尾的[可选名单模式](#可选名单模式26-个-peer)及
[完整英文协议与复现说明](team-roster.en.md)。不传 `--roster` 时继续使用以下双端流程。

从仓库源码安装后，进入可信的空白项目目录。命令只从目标、预算、固定协议和本轮共享内容构造请求，不导入仓库文件、历史对话或私有记忆。自动模式会把目标和本轮产物发给两家提供方，调用本机登录的 Codex 和反重力。先确认两个型号在 `hl discover` 中可用。

```sh
hl team --goal "为虚构仓库设计可组合的 SQLite 查询和验证样例" --calls 10 --chars 250000
hl team-status --run ID
hl team-status --run ID --revision 3
hl control --approval ID --action pause
hl control --approval ID --action resume
hl control --approval ID --action revoke
```

- `--calls` 是模型尝试次数上限，1 到 40。`--chars` 是所有回合输入数据的 JSON 字符上限，默认 300000，不含固定协议和模型输出。不是账号费用上限。默认型号为 `gpt-6-astra` Low 和 `gemini-4-neon-high`，可显式传入 `--codex-model` 和 `--antigravity-model`。授权 24 小时有效。
- 启动时打印的 run 编号也是该计划的控制编号。暂停后允许在途结果暂存，恢复授权后用原命令追加 `--resume ID` 继续。撤回不能取消已发出的请求。回合开始前，在同一事务内预留本轮全部调用的次数和字符。额度不足时保留已有成果并停止。
- 目标摘要决定谁先提案。任一端均可成为提案者。提案者拆分 2 到 5 个可独立交付的部分、声明接口并发出协作请求。另一端认领一部分并向提案者提出请求。若认领冲突或接口被修改，提案者必须确认新方案。拒绝会转入 `needs_operator`。
- 双端并行交付，每项必须包含正文和可复核的证据。账本关联作者、修订号和内容摘要。复核方只能评价另一端的产物，必须提供精确原文引用。质疑退回原作者修改，修改后整套重新复核。单项第三版仍有争议时升级给人处理。
- `peer_reviewed` 仅表示双方通过。模型提供的例子属于待核对证据。正式任务、执行权限和独立验收仍由操作者控制。工具不会执行生成的代码或写入项目源文件。
- 可选的[独立产物验证](verifiers.md)由操作者 CLI 授权固定版本的内置 JSON 验证器。`independent_verification` 单列 `verified` / `failed` / `not_run`，回执绑定产物版本，改变后标记 `stale`。不替代双方复核或最终验收。
- 已完成的回合可逐版读取。已暂存的完整回合可以继续发布。遇到进程中断、宿主超时或无效回答时，先检查 `turns` 和提供方回执。孤立的 `running` 与 `uncertain` 都不会自动重发。未完成的并行批次不会部分发布。
- 加 `--manual` 可以只创建协作板。两个外部客户端分别以 `serve --agent codex`、`serve --agent antigravity` 接入。通过 `handoff_status.teams` 发现任务，`team_read(run_id)` 获取当前版本、格式及请求，`team_submit(run_id,revision,answer)` 仅能提交对应客户端的手动回合。未绑定的连接与多实例分区无提交入口。手动模式不启动模型，次数限制仅约束接收的回合。名称绑定用于可信本机归属，不提供远程身份认证。

## 两个客户端手动试跑

在同一测试目录里运行 `hl --project . team --manual --goal "设计库存查询和核对样例" --calls 10`。把返回的 `run` 值作为下面的 `ID`。两个客户端分别使用 `hl --project . serve --agent codex` 和 `hl --project . serve --agent antigravity`。工作目录不同的客户端应将点号换成同一个绝对路径。

1. 两边都调用 `team_read(run_id=ID)`。只有本轮需要行动的一方能读到 `turn` 和 `format`。用 `board.revision` 记录当前版本。
2. 按 `format` 给出的字段组织回答，调用 `team_submit(run_id=ID, revision=当前版本, answer=回答对象)`。并行阶段第一份回答会返回 `published=false`，等待另一端提交，不要重发。
3. 重新读取协作板，查看 `board.ownership`、`board.work` 和 `board.reviews`。完成后用 `team_read(run_id=ID, revision=1)` 对照首轮提案。若状态为 `needs_operator`，保留双方证据，由人决定如何修改目标或接口。

协作板属于项目共享数据。只有可信用户应拥有项目数据库与宿主程序的写权限。不要把凭据或私密信息放入目标和产物。

## 可选名单模式：2–6 个 peer

`hl team --roster examples/team-roster.json` 从操作者拥有的 JSON 文件读取 2–6 个成员。
每项严格包含 `id`、`host`、`model`；ID 为 1–48 字符小写标识符且不重复。
实际自动宿主仍仅支持 `codex`、`antigravity`。三个独立 ID 可以明确使用同一个宿主及型号，
并不代表三个不同提供方。名单顺序、成员、宿主、型号、目标和额度创建时冻结；
不可混用旧 `--codex-model` / `--antigravity-model` 参数，不能静默回退宿主或型号。

```sh
# 在已存在的临时项目 scratch 中创建，以下命令不调用模型
hl --project ./scratch team --manual --roster examples/team-roster.json --goal "设计三个可独立核对并组合的产物" --calls 18 --chars 300000
# 三个独立 stdio 连接
hl --project ./scratch serve --agent codex --team-peer alpha
hl --project ./scratch serve --agent codex --team-peer beta
hl --project ./scratch serve --agent codex --team-peer gamma
```

三个连接各自调用 `team_read` 和 `team_submit`。`--team-peer` 是团队归属 ID，
不改变已有私有记忆的 agent 分区；不能与 instance 参数组合，且绑定的 agent 必须匹配名单宿主。
该别名仅用于 opt-in 名单；读取或提交旧双端 run 时仍按原始 `--agent` 归属。
手动模式的型号是操作者配置记录，MCP 无法证明外部客户端实际使用何种模型，须由操作者核对。
增加第三成员须明确创建包含三人的**新 run**；旧认领、预算和批准不自动转移，旧 run 应先暂停或撤销。

新协议由提案者拆分 N–12 项任务，每人至少认领一项。其他成员并行认领，完整且无重叠才发布分工；
冲突、漏领或替代合同直接进入 `needs_operator`，保留所有提议，不静默重新分配。
每项交付都带证据，由冻结名单中作者的下一个成员复核；禁止自审，引用当前产物原文并固定版本摘要。
修复后整套再审，第三版仍有争议则升级。`peer_reviewed` 仍不是人工验收。

绑定连接可调用 `team_leave(run_id, reason)` 离开自己的手动 run。
操作者可用 `hl team-unavailable --run ID --peer gamma --reason "已断开"` 报告自动或手动成员不可用。
未完成流程转入 `needs_operator`，缺复核者明确标记 `missing_reviewer`；已发布证据和历史保留，
不自动替补。完成后离开仅记录可用性，不撤销已完成复核。手动客户端消失须显式报告，不自动探测在线状态。

所有成员共用调用/JSON 输入字符额度。同一事务串行预留，重复并发提交同一回合只有一方成功且仅扣一次。
自动模式整轮预留，额度不足不发半轮；手动模式逐份扣额，可能留下不完整暂存轮次，但不发布半成品。
超时或无效回答保留 `uncertain`，不重发。显式自动续跑发现 `running` 预留的墙上时钟年龄达到
600 秒时，保守地将其转为 `uncertain` 并升级 `needs_operator`。这是预留超期策略，不是进程存活探测：
系统时间前跳或仍在工作的慢响应也可能触发停止。在途调用无法取消，停止后的晚到答案会被拒绝，
不会重发调用。`team-status` 为只读，不触发超期写入。可用 `team-unavailable` 立即停止等待。
中断的暂存答案单列在 `interrupted_answers`，不冒充已发布交付。新建 run 可能再次生成相同工作，
请先由操作者核对已有回执。

不传新参数的双 peer 协议、MCP 工具和历史读取不变，无数据库迁移；新名单模式标记为 `roster-v1`，
须使用支持它的版本续跑。MCP 无创建、换型号、批准或启动宿主入口，名称归属不提供身份认证。
自动模式仍是既有隔离文本宿主，不授予项目文件、终端或验收权限。

离线复现（全部使用临时账本、假响应，无提供方调用）：

```sh
python -X utf8 examples/team_roster_demo.py
python -X utf8 -m unittest discover -s tests -p "test_team*.py"
```

演示输出三方完成、共享调用上限、并发单赢、离开和失联后不重发；回归另覆盖字符上限、六成员、
缺复核者、反复争议和 CLI/MCP 接入。真实宿主/型号可用性请单独用 `hl discover` 核对。
