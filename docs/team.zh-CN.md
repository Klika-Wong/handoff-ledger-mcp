# 两个 Agent 自主协作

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
