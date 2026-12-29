# 自动接手 / Automatic resume

按正常方式连接，服务启动时会根据项目和绑定信息自动适配。普通交接由连接在本地记住上次读取的指纹。正式任务、团队记录、受指导任务或已绑定的专用环境保留原有协作能力。已有只读权限保持不变。

只有一个任务时自动接手。存在多个候选时按明确的任务 ID 读取，避免选错项目内容。每次读取仍会检查当前文件。有风险或待确认问题时保留提示。跨对话重连不复用上一段对话的指纹。

## 按需加载

普通 stdio 连接只公布 handoff_status、task_resume、project_brief 和 task_handoff。服务从本次接手目标、摘要问题、任务状态或正在执行的工具推断所需能力，按需注册正式任务、团队、资料、记忆、私有笔记或归档工具。返回普通交接时收起附加工具。已经生成的定义在当前连接内复用。不同连接不共享工具目录。

服务只使用 MCP 收到的参数和结果，不读取客户端聊天历史。客户端应处理 notifications/tools/list_changed 并重新请求 tools/list。客户端缓存了旧工具名时，仍可直接调用本身份有权使用的原工具。若客户端忽略变更通知，服务会在同一项目、身份和客户端版本下次连接时补入未刷新的工具组，七天后过期。只记录客户端标识摘要、工具组和过期时间，不存参数或正文。客户端完全冻结当前清单时仍需重连。为使用一次性授权清单的既有绑定集成保留原接口。

## 维护

共用模块 src/handoff_ledger_mcp/ledger_context_v1.py 是版本 1 的源文件，仅依赖 Python 标准库。中台在协作核心内携带同名副本。发布前运行以下只读检查，若内容不同，先检查两边的改动并升级版本，再运行双方测试。主版本不兼容时使用新模块名。运行时不从另一仓库加载代码。

```sh
python tools/check_context_core.py PATH_TO_WORKBENCH_CORE
```

## English

Ordinary connections start with four tools. The server registers related tools on demand and notifies the client to refresh tools/list. After an ignored change notification, the next connection can pick up the requested groups for the same project, identity and client version. Hints expire after seven days. A client with a frozen list must reconnect. A sole handoff can be read directly. Multiple candidates require a specific task ID. Repeated reads verify live files. The server retains no conversation text for deduplication. Explicit access restrictions remain in force.
