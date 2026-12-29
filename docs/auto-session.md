# 自动接手 / Automatic resume

按正常方式连接，服务启动时会根据项目和绑定信息自动适配。普通交接由连接在本地记住上次读取的指纹。正式任务、团队记录、受指导任务或已绑定的专用环境保留原有协作能力。已有只读权限保持不变。

只有一个任务时自动接手。多个普通话题并存时，仅在全部候选都有完整回执、Git 改动只对应一个话题且没有正式任务或方向约束时自动定位。无法确定时保留候选，不以最近时间猜测。每次读取仍会检查当前文件。有风险或待确认问题时保留提示。跨对话重连不复用上一段对话的指纹。

## 按需加载

新建的普通、团队、独立实例及归档 stdio 连接只公布 handoff_status、task_resume、project_brief 和 task_handoff。服务从本次接手目标、摘要问题、任务状态或正在执行的工具推断所需能力，按需注册正式任务、团队、资料、记忆、私有笔记或归档工具。返回普通交接时收起附加工具。并发调用都结束后释放已收起的工具定义。不同连接不共享工具目录。

服务只使用 MCP 收到的参数和结果，不读取客户端聊天历史。客户端应处理 notifications/tools/list_changed 并重新请求 tools/list。客户端缓存了旧工具名时，仍可直接调用本身份有权使用的原工具。若客户端忽略变更通知，服务会在同一项目、身份和客户端版本下次连接时补入未刷新的工具组，七天后过期。只记录客户端标识摘要、工具组和过期时间，不存参数或正文。本次连接可用 project_brief 的 lookup 读取 task_get、context_plan 或 memory_search。检测到上次忽略更新时，下次连接还会公布 ledger_action，无须选择模式。它可以列出本身份可用的附加工具、查参数名，或执行其中一项。它有写入能力，必须作为独立工具审核，不应加入只读许可清单。第一次完全冻结的清单可能仍需重连。Codex 批处理的固定许可仅包含三个已授权工具。

## 空闲回收和自动接续

默认 stdio 入口为每个连接保留独立的控制进程。SDK 工作进程在约 60 秒无业务调用、没有未完成请求时退出。普通心跳与未失效的目录重复读取可以直接回答。下次请求自动启动 SDK，只重建握手，不重发旧工具调用。活动期间多一个进程，唤醒需要重新载入 SDK。已有显式工具配置、嵌入式服务及无法安全恢复的连接继续直接运行或保持活跃。

具名连接成功读取或保存普通话题后，自动在项目账本记录身份摘要、话题、版本及目录指纹。只保留 128 条，24 小时后失效。私有临时实例不使用跨连接指针。多个普通话题时，用户说“继续”且传入对应 intent，优先采用明确的工作区匹配。只有身份下的记录唯一且目录未变时，才沿用之前的话题。正式任务、方向限制、版本变化和冲突均保留复核。切换话题时也检查上一个话题的已登记文件。保留文件变化信息，不擅自发布交接摘要或采集聊天内容。

## 多对话与升级

每个连接最多保留八组读取指纹，切换话题不共享正文。工作流状态变化、警告或 fresh=true 返回完整读取结果。普通连接每 45 秒及正常退出时检查最近接手或保存的话题中已有回执的文件，只记录变化数量、摘要和时间，最多 128 个话题，七天后不再使用。突然断电可能丢失最后一次观察。该记录不能恢复未保存的代码或聊天。正式交接、授权和测试结果仍须通过原有渠道写入。

重新连接时，只在普通具名连接上恢复此前已授权且仍在等待的代码恢复作业。过期、检查点变化或可能已发出请求时停止并标记需要复核。旧版本未标记的作业沿用原恢复命令。

升级前备份项目账本和用户存储。用 python -m pip install --upgrade handoff-ledger-mcp 更新后，在项目目录运行 hl doctor，可在临时副本上检查现有交换库迁移。交换库初始化失败时事务回滚。不要用旧备份直接覆盖有新记录的数据库。

## 维护

共用模块 src/handoff_ledger_mcp/ledger_context_v1.py 是版本 1 的源文件，仅依赖 Python 标准库。中台在协作核心内携带同名副本。发布前运行以下只读检查，若内容不同，先检查两边的改动并升级版本，再运行双方测试。主版本不兼容时使用新模块名。运行时不从另一仓库加载代码。

```sh
python tools/check_context_core.py PATH_TO_WORKBENCH_CORE
```

## English

Ordinary connections start with four tools. The server registers related tools on demand and notifies the client to refresh tools/list. After an ignored change notification, the next connection can pick up the requested groups for the same project, identity and client version. Hints expire after seven days. Frozen clients can query task_get, context_plan or memory_search via project_brief.lookup. An ignored update also enables ledger_action on the next connection. This separate tool can write. Grant it only if the client should have access to all additional tools registered for the current identity. The first frozen list can still require a reconnect. A sole handoff can be read directly. Ambiguous changes require an exact ID. A unique Git match can select a fully covered informal topic. Repeated reads verify live files. The server retains no conversation text for deduplication. Explicit access restrictions remain in force.


Each connection retains eight read fingerprints at most. An observation checks previously recorded paths every 45 seconds and on clean exit. It stores a digest, a change count and a timestamp, never file contents. It cannot recover unsaved code. A regular named connection may revive a previously authorized waiting recovery job. Uncertain in-flight calls require review. Back up local storage before upgrading. Run hl doctor to rehearse exchange migrations on a temporary copy.

Default stdio workers sleep after about a minute without business requests. The controller retains the connection and compact session state. Active use costs an extra process and the next request after sleep pays SDK startup time. No completed tool call is replayed. A matching continuation intent can pick a single unambiguous informal topic from a named client's checkpoint. This pointer expires after 24 hours and is invalidated by revision changes. No native chat history is read.
