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
| opencode | OpenCode 2.4.2 的 `mcp.<name>`（v1 兼容格式） |

OpenCode 2.4.2 的 `--standalone mcp list` 实际按 v1 平面结构发现服务，因此运行 `hl setup opencode` 生成 `mcp.handoff-ledger`。这不是 `mcp.servers` 结构；后者是较新 V2 配置，需显式运行 `hl config --installed --format opencode-v2`。不要把 `enabled` 放进 `mcp.servers`，也不要把 `disabled` 放进 2.4.2 的平面条目。若 `debug config` 能看到但 `--standalone mcp list` 为空，先检查配置文件中是否写成了 `mcp.servers`。

默认跟随启动目录。需要锁定项目时使用 `hl --project "项目目录" setup cursor --check`。同一客户端的多个角色可用 `--agent reviewer` 区分。生成的配置指向本次安装的 Python，移除虚拟环境后需重新生成。临时 uvx 环境使用原有的 `hl config --format cursor`。

`--check` 只做本地预检，失败时不输出配置，用 `hl doctor` 定位。成功后还需在客户端调用 handoff_status 核对身份，并按双客户端步骤验证实际接力。命令不会替你登录或调用模型。

若经常在思考一两分钟后接着提问，可运行 `hl setup codex --check --idle-seconds 180` 后更新配置并重启客户端。默认 60 秒，可选 15 到 900 秒。等得越久越少重载 SDK，期间会占用活动内存。移除该参数恢复默认。真正释放工作进程后仍需要冷启动。

[返回客户端手册](../README.zh-CN.md)
