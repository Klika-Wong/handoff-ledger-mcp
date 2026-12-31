# 安装后生成配置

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
| opencode | OpenCode 2 的 mcp.servers |

[OpenCode 2](https://opencode.ai/docs/mcp-servers/) 使用 `mcp.servers`，运行 `hl setup opencode`。OpenCode 1 仍可用 `hl config --installed --format opencode`。

`hl setup opencode --check` 只检查本地服务。合并配置后，在目标项目中运行 `opencode mcp list`，等待几秒再用同一后台服务复查，直到 `handoff-ledger` 显示 `connected`。2.4.2 首次结果可能为空。反复使用 `--standalone` 会启动新的私有服务，无法观察同一服务的连接进度。若约 30 秒后仍为空，用 `opencode debug config` 在本机检查配置来源，在 [#7](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/7) 反馈版本、模式和脱敏结果。不要上传完整配置。

- `hl setup opencode-v1` 生成旧版平铺配置，`hl setup opencode-v2` 等同于 `hl setup opencode`。
- 若 OpenCode 2 对接的是 Python MCP SDK 1.x，使用 `hl setup opencode --opencode-legacy` 可直接进行经典握手，跳过额外的版本探测。此选项保留 V2 配置结构。SDK 2.x 默认使用[自动协商](https://opencode.ai/docs/mcp-servers/#protocol-version)。
- 在项目目录里配置，切勿为排查单项目问题把带固定项目路径的配置复制到全局。

默认跟随启动目录。需要锁定项目时使用 `hl --project "项目目录" setup cursor --check`。同一客户端的多个角色可用 `--agent reviewer` 区分。生成的配置指向本次安装的 Python，移除虚拟环境后需重新生成。临时 uvx 环境使用原有的 `hl config --format cursor`。

`--check` 只做本地预检，失败时不输出配置，用 `hl doctor` 定位。成功后还需在客户端调用 handoff_status 核对身份，并按双客户端步骤验证实际接力。命令不会替你登录或调用模型。

若经常在思考一两分钟后接着提问，可运行 `hl setup codex --check --idle-seconds 180` 后更新配置并重启客户端。默认 60 秒，可选 15 到 900 秒。等得越久越少重载 SDK，期间会占用活动内存。移除该参数恢复默认。真正释放工作进程后仍需要冷启动。

[返回客户端手册](../README.zh-CN.md)

## 自动接入

`hl --project . setup CLIENT --install` 合并下表中的项目配置。已有同名且相同的条目保持不变。冲突、格式不支持、链接、安装期间文件变动或握手失败时停止。不会自动开启被用户禁用的服务。对已有 JSON 设置会保留其他键值并重新排版。OpenCode 的 JSONC 需要手工合并。卸载时仅移除对应服务条目，重新加载客户端。若只想关闭汇集，移除各对 `--sync-memory` 参数及来源，重新加载客户端。

| CLIENT | 项目文件 |
| --- | --- |
| codex | `.codex/config.toml` |
| claude-code | `.mcp.json` |
| gemini-cli | `.gemini/settings.json` |
| cursor | `.cursor/mcp.json` |
| opencode、opencode-v2、opencode-v1 | `opencode.json` |
| workbuddy | `.workbuddy/mcp.json` |
| deepseek | .dsh/handoff-ledger.cordis.yml |
| antigravity | `.agents/mcp_config.json` |

DeepSeek Harness 使用独立的项目 overlay。进入项目后以 `dsh headless --patch .dsh/handoff-ledger.cordis.yml` 启动，保留原有用户配置。去掉启动参数即可停用。

客户端是否加载项目设置需要在新会话中核对。若 OpenCode 未发现服务，可只为当前进程设置 OPENCODE_CONFIG 指向项目的 opencode.json，关闭进程后恢复原设置。Claude Code 可用 --mcp-config 显式选择 .mcp.json。WorkBuddy 的 ACP 宿主需要在 session/new 的 mcpServers 列表中传入服务器。仅在可信项目中加载配置，保留宿主的信任和工具授权步骤。

汇集保留逐事件写入和磁盘同步。使用 Git 版本管理时，同一轮变化只提交一次，手工写入的版本记录不变。

测试的是服务及绑定，实际客户端是否读取该路径取决于版本、工作区信任和客户端策略。不会启动模型、代替登录或自动重发中断的工具调用。专属进程在接收首帧前启动失败会重试一次。活动连接中断时先核对回执，必要时从客户端重新连接。

### 记忆汇集范围

- `hl --project . memory sync AGENTS.md .workbuddy/memory` 单次汇集。也可在 `setup` 后重复指定 `--sync-memory 来源`。项目内支持 AGENTS.md、CLAUDE.md、GEMINI.md、.claude/CLAUDE.md 及既有发现规则中的单个文件或目录，例如 .codex/memories、.claude/memory、.gemini/memory、.opencode/memory、.workbuddy/memory、.antigravity/memory、.dsh/memory。
- 指定目录只检查第一层匹配文件，包括后续新增的文件。默认 stdio 连接完成握手后异步执行，约每 60 秒再次检查，连接结束时完成正在写入的条目后停止。下次连接会重查未完成的来源并去重。首次读取需要等待采集完成。多个客户端共用项目导入锁。失败来源不会推进摘要，下轮重试。
- 单轮最多 128 个文件、8 MiB 变化内容、256 个变化段落，单个文件最多 1 MiB。只比较本地内容摘要。保持原有按标题与正文去重、来源记录和版本关联。删除源文件不会删除原有记忆。发现疑似凭证、私钥或链接时跳过。请仅选择愿意向当前项目共享的资料。
- `hl --project . memory list --stage candidate` 查看候选，使用 `hl --project . memory approve ID` 逐条确认。旧决定不会被自动覆盖。自动采集不访问全局用户目录中的客户端历史，不向其他项目或公共池发布。

### 新会话核验

- 建议用临时项目写入随机测试值，先查候选，再手动批准测试条目。在新的客户端会话中调用实际工具，核对随机值与读取回执。模型仅输出工具调用示例不能算作完成读取。
- Antigravity 请确认工作区可信，单独核对 `handoff-ledger/project_brief` 权限。WorkBuddy 的 ACP 宿主需保留 `session/new` 返回的会话标识和当前模式。在 `session/request_permission` 时展示对应工具和参数，供用户单次确认或拒绝。未知结果先查回执。
- Claude Code、OpenCode 和 DeepSeek Harness 要分别验证服务发现和模型实际调用。默认连接完成初始化或无状态连接首次成功收到对应请求的响应后启动增量汇集。休眠恢复不会新增定时器。
