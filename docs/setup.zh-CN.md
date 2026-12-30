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
