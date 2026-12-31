**简体中文** · [English](README.en.md)

<p align="center"><img src="docs/readme/logo.png" width="76" height="76" alt="Handoff Ledger"></p>

<h1 align="center">Handoff Ledger MCP</h1>

<p align="center"><b>多个 AI 编程助手共用一本项目账本</b><br>Claude Code 做到一半，换 Codex 接着干，不用从头再讲一遍。</p>

<p align="center">
<a href="https://pypi.org/project/handoff-ledger-mcp/"><img src="https://img.shields.io/pypi/v/handoff-ledger-mcp" alt="PyPI"></a>
<a href="https://pypistats.org/packages/handoff-ledger-mcp"><img src="https://img.shields.io/pypi/dm/handoff-ledger-mcp" alt="PyPI downloads"></a>
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/actions/workflows/ci.yml"><img src="https://github.com/Klika-Wong/handoff-ledger-mcp/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-176B55" alt="Python 3.10+"></a>
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue" alt="MIT License"></a>
<a href="https://glama.ai/mcp/servers/Klika-Wong/handoff-ledger-mcp"><img src="https://glama.ai/mcp/servers/Klika-Wong/handoff-ledger-mcp/badges/score.svg" alt="Glama"></a>
</p>

<p align="center">
<a href="#一分钟接入">一分钟接入</a> ·
<a href="#它能做什么">功能</a> ·
<a href="#支持的客户端">客户端</a> ·
<a href="README.zh-CN.md">完整手册</a> ·
<a href="CHANGELOG.md">更新日志</a> ·
<a href="https://github.com/Klika-Wong/handoff-ledger-mcp/issues">反馈</a>
</p>

![同一条交接中，src/auth.py 已变，测试文件未变](docs/readme/walkthrough.gif)

<p align="center"><sub>约 10 秒。根据本地演示脚本的真实输出制作：两个 MCP 进程共用一个临时 Git 仓库，无需 AI 账号。</sub></p>

## 快速上手

在独立 Python 环境执行 `python -m pip install --upgrade handoff-ledger-mcp`，用 `hl clients` 识别 Antigravity、Codex、Claude Code、Gemini CLI 和 OpenCode。先登录打算使用的客户端。

```bash
hl run "给周末露营列一份五项清单，再复核有没有遗漏"
```

这会使用模型额度。程序自动选模型，将目标和初稿交给下一端，最后显示复核结果。只传本轮文字，不用改客户端配置。只有一端时只作答一次。先看可识别的客户端用 `hl clients`。[查看用法和边界](README.zh-CN.md#快速接手)

在可信 Git 项目里说清目标，程序会找相关源码和测试，先跑测试，再分批修改和复测。遇到明确的额度耗尽信号时，程序丢弃未完成的回复，从上次完整修改继续，直到测试通过或候选用尽。自动模式可向多个已安装客户端及其可见模型发送片段和共享记忆并消耗额度。可用 `--only` 或 `--fallback` 限定范围。可信项目可用 `hl code "目标" --yes --auto-resume` 在额度恢复后自动续做。[查看等待和取消方式](docs/peers.zh-CN.md#额度恢复后自动续做)。自动模式按需读取代码片段，包含当前未提交的修改。默认每轮给模型最多 48 KiB 源码和测试内容，可用 `--window-kib 24` 调小。

用 `hl board --memory` 在本机查看和编辑长期记忆、短期记忆与文件夹记忆。按需带入的条目需单独勾选，`hl code` 加 `--no-memory` 可临时关闭记忆。

```bash
hl code "给 Cursor 增加 COLUMN 方法，Windows 转换也要支持，保留当前行"
```

程序会沿导入和失败堆栈补充相关依赖，并在识别出常规测试布局时加跑整套测试。加 `--dry-run` 预览文件、候选依赖、客户端和整套测试入口。默认先确认分享范围和每批差异，可信项目加 `--yes` 可免确认执行。[选择模型、限制范围和恢复](docs/peers.zh-CN.md#代码接手)。

```console
hl go "检查导出功能，补齐边界测试" --board
```

这条命令新建一轮手动协作。把页面上的读取请求粘贴给显示的 Codex 或 Antigravity 客户端。两个客户端须事先在同一项目中用各自的身份接入。每次带目标运行都会创建新任务。继续已有工作时直接运行 `hl go` 或 `hl board`。

## 为什么需要它

在两个 AI 之间切换时，最容易丢的是三样东西：

- **进度**：做到哪一步，下一步做什么
- **理由**：为什么这样改，哪些方案已经否掉
- **证据**：上次的测试结论现在还算不算数

手写 `HANDOFF.md` 能记下前两样，但守不住第三样。你或另一个助手改过文件后，旧摘要不会自己报警。Handoff Ledger 在交接时给相关文件记下 SHA-256 指纹，接手的助手一读回交接，就知道哪些文件和当时不一样了。

它是一个本地 MCP 服务，数据只存在你的仓库里，不需要云服务、Docker 或向量数据库。

跨独立设备分享所选交接，可使用[显式离线交换](docs/offline-exchange.md)：
操作者 CLI 配对与导入，冲突进入 inbox，零模型调用。

```text
Claude Code (MCP) ──┐
                    ├──▶ Handoff Ledger (.handoff-ledger/ · SQLite FTS5 + SHA-256)
Codex / Cursor (MCP)┘                    ▲
                                         └── 你在终端：hl approve / hl review / hl direct
```

## 项目自动连接与增量记忆

在可信项目中，使用长期保留的虚拟环境安装本版本。命令中的点代表当前工作目录。前两行分别演示单次汇集和客户端接入，可独立使用。第三行查看候选。

```sh
hl --project . memory sync AGENTS.md .codex/memories
hl --project . setup codex --install --sync-memory AGENTS.md --sync-memory .codex/memories
hl --project . memory list --stage candidate
```

安装前会启动本地 stdio 服务，检查握手、工具、项目路径和客户端身份，可能在项目下初始化账本。检查通过才合并配置。重载客户端并按需确认项目信任。启动服务无需固定端口。项目移动或解释器失效后应检查旧条目并重新接入。配置包含本机绝对路径，请勿提交到共享仓库。

省略 `--install` 时只打印配置。省略 `--sync-memory` 时不自动采集。每个参数只授权一个项目内来源。新文件、修订与重复内容的处理方式见[接入与停用](docs/setup.zh-CN.md#自动接入)。

## 一分钟接入

已有独立安装时，运行 `hl setup codex --check`。它先在临时项目测试两个本地 MCP 进程，成功后只向标准输出写出配置，不修改客户端文件。可将 `codex` 换成 `claude-code`、`cursor`、`opencode` 或 `gemini-cli`。见[安装与双端验证](docs/setup.zh-CN.md)。

已安装 [uv](https://docs.astral.sh/uv/) 时，复制两行即可，`uvx` 会从 PyPI 拉取最新版本：

```sh
claude mcp add -s user handoff-ledger -- uvx handoff-ledger-mcp serve --agent claude-code
codex mcp add handoff-ledger -- uvx handoff-ledger-mcp serve --agent codex
```

重启两个客户端，在**同一个 Git 仓库**里分别对助手说：

> 调用 `handoff_status`，只告诉我项目路径和客户端名。

两边返回的 `project` 相同就接通了。`--agent` 让两个客户端的工作笔记分开保存。

- **需要 `hl` 终端命令**（审批、验收、设方向）：运行 `uv tool install handoff-ledger-mcp` 或 `python -m pip install handoff-ledger-mcp`。
- **Cursor、Gemini CLI、OpenCode 或手动写配置文件**：展开下方配置片段直接粘贴，或运行 `uvx --from handoff-ledger-mcp hl config --format cursor` 生成（支持 `claude-code`、`codex`、`cursor`、`gemini-cli`、`opencode`）。

<details>
<summary>手动配置片段（Cursor / Gemini CLI / OpenCode / JSON &amp; TOML）</summary>

**Cursor / Gemini CLI / Claude Code**（按客户端改 `--agent` 为 `cursor`、`gemini-cli` 或 `claude-code`）：

```json
{
  "mcpServers": {
    "handoff-ledger": {
      "command": "uvx",
      "args": ["handoff-ledger-mcp", "serve", "--agent", "cursor"]
    }
  }
}
```

**Codex**（`~/.codex/config.toml`）：

```toml
[mcp_servers.handoff_ledger]
command = "uvx"
args = ["handoff-ledger-mcp", "serve", "--agent", "codex"]
```

**OpenCode 2**：

```json
{
  "mcp": {
    "servers": {
      "handoff-ledger": {
        "type": "local",
        "command": ["uvx", "handoff-ledger-mcp", "serve", "--agent", "opencode"]
      }
    }
  }
}
```

没有 `uv` 时，先 `python -m pip install handoff-ledger-mcp`，再运行 `hl config --installed --agent codex --format codex` 生成绝对路径配置。更多说明见[客户端接入手册](README.zh-CN.md)。

</details>

### 试一次交接

1. 在练习仓库新建 `demo.py`，写入 `ttl = 60`。
2. 对第一个助手说：「用 `task_handoff` 在新话题 `ttl-demo` 留下摘要『TTL 为 60，接着检查测试』，确认记录了 demo.py。」
3. 把 60 改成 90 并保存。
4. 对第二个助手说：「只读 `task_handoff(task_id="ttl-demo")`，告诉我哪些文件变了，先别改代码。」

你应该看到 `demo.py` 出现在 `changed` 里。

## 它能做什么

| 能力 | 说明 | 入口 |
|---|---|---|
| **交接与变更检测** | 一次调用写下摘要并记录文件指纹；接手时重新核对。两个助手同时更新时，旧版本写入会被拒绝 | `task_handoff` · `task_resume` · `hl resume` |
| **人批范围，人做验收** | 助手列出文件和验收条件；你在终端锁定基线，交付后核对哈希与 Git 差异，再决定通过、打回或暂缓 | `task_propose` · `hl approve` · `hl review` |
| **方向设置** | 一次约定目标、文件范围和验收标准。范围内助手自主调试和重试，需要越界时再请你决定 | `hl direct` · `hl decide` |
| **项目记忆** | 项目决定经你确认后共享；各客户端的工作笔记分开保存；0–3 级摘要保留到原文的引用 | `project_brief` · `memory_search` · `private_note` |
| **并行实例** | 同一宿主下的开发者和审查者各用独立实例，笔记和阅读进度互不干扰 | `serve --instance` · `--isolated-instance` |
| **Token 效率与证据复用** | 源码未变免重传回执（`held_excerpt_sha256`）、带显式过期标记（`evidence_recheck`）与多文件依赖的共享结论、超长上下文按需补读、任务级共享 Token 预算（`hl usage`） | `context_window` · `context_share` · `hl usage` |
| **多端协作与后台运维** | 2–6 成员自由组队、独立 JSON 产物验证、可选用户级后台常驻（`hl service`）、跨设备离线交接包 | `hl team` · `hl team-verifier` · `hl service` · `hl offline` |

0.8.0 的普通连接、团队和独立实例先公布四个常用工具，再根据任务加载相关工具。具体权限由连接身份决定。详见[按需加载](docs/auto-session.md)，工具定义见 [server.py](src/handoff_ledger_mcp/server.py)。

## 交接时怎样发现摘要过时

Claude Code 留下摘要：「TTL 已设为 60，接下来检查测试。」切换到 Codex 之前，你在另一个窗口把 60 改成了 90。两次编辑都没提交，摘要也没更新。

Codex 读回这条交接，看到 **`src/auth.py` 与交接时不一致，`src/test_auth.py` 仍然一致**。它会先打开 `src/auth.py`，发现现在的值是 90。

- 写交接只需调用一次 `task_handoff`，默认从 Git 改动里找文件。
- 接手时只传话题名，服务会重新核对已记录的文件。
- SHA-256 告诉你**哪些文件变了**；具体改了什么，看文件或 Git 差异。

[交接实现](src/handoff_ledger_mcp/exchange.py) · [回执字段说明](README.zh-CN.md#常见问题与参考)

## 重要改动：先批准，再验收

比如要把 TTL 调到 120，并且只允许改实现和测试：

1. 助手用 `task_propose` 列出这两个文件和验收条件。
2. 你运行 `hl approve`，看清范围后按 **y** 锁定基线。
3. 助手领单、修改、提交。
4. 你运行 `hl review` 核对哈希和 Git 差异统计，看过代码、跑完测试后按 **y** 验收、**n** 打回或 **s** 暂缓。

全程不用手抄工单 ID。实测中，我们故意让工作区写 120、暂存区留 121：即使工作区指纹与交付一致，验收也会指出暂存版本不符。[验收检查实现](src/handoff_ledger_mcp/git_state.py)

不想走审批时，用 `hl direct` 一次约定范围即可：

```sh
hl direct ttl-fix --goal "Set TTL to 90" --file ttl.py --accept "Keep public API"
```

助手可以直接修改 `ttl.py` 并重试测试；想新增文件时需要先提出变更，由你用 `hl decide` 决定。[示例](README.zh-CN.md#人定方向助手自主执行)

## 支持的客户端

| 客户端 | 状态 | 实测内容 |
|---|---|---|
| Claude Code ↔ Codex CLI | ✅ 完整验证 | 双向读写交接、识别文件变化、拒绝旧版本覆盖；Codex 起草工单，Claude Code 领单修改提交，终端完成审批和验收 |
| Cursor | 🟡 已握手 | 用生成的配置启动服务并完成 MCP 握手，尚未在编辑器内验证 |
| Gemini CLI | 🟡 已连接 | `mcp list` 显示已连接，模型尚未完成工具调用 |
| OpenCode | 🟡 已连接 | `mcp list` 显示已连接，尚未验证完整交接 |

以上为 Windows 上的实测记录（0.1.1）；后续版本复跑了自动化测试和双进程演示。**你在用其他客户端或系统？** 欢迎[提交测试结果](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?title=%5BClient%20test%5D%20)，复现步骤和提示词见[手册](README.zh-CN.md#用两种-ai-客户端验证接力)。

## 数据与安全

- 项目数据默认在本机 `.handoff-ledger/`，使用 SQLite FTS5 和 JSONL；只依赖 Python 和官方 MCP SDK。
- 文件回执只保存指纹和元数据；摘要和笔记以明文保存，**请勿写入密钥**。
- 工具不会替你暂存、提交或恢复文件；MCP 接口不提供审批工具。
- 文件范围检查是协作提示，不是沙箱。需要把审批权留给人时，请同时在宿主里限制助手的终端权限。

## 多端协作（0.5.0 新增）

> [!NOTE]
> 默认不启动任何模型进程；自动模式、后台常驻（`hl service`）、独立验证器与离线交换均需操作者显式授权。建议先在可信的空白测试目录中试用。

```sh
hl --project . team --manual --goal "设计库存分配查询，给出缺货与跨仓拆单的验收样例" --calls 10
hl --project . team-status --run <ID>
```

手动模式不会启动模型，由两个绑定的 MCP 客户端通过 `team_read` 和 `team_submit` 推进。**自动模式会把目标和共享内容发送给两端模型并消耗额度**：先用 `hl --project . discover` 核对宿主和型号，再去掉 `--manual`。调用次数和输入字符上限不能代替费用上限；双方复核通过后，仍需独立验收产物。

可选 `--roster examples/team-roster.json` 创建 [2–6 个稳定 peer ID 的冻结名单](docs/team.zh-CN.md)，
每人明确宿主与型号，共用额度；离开或缺少复核者交由操作者处理。
`python -X utf8 examples/team_roster_demo.py` 可离线复现三方协作、并发单赢和失联不重发，无提供方调用。

一次虚构多仓订单测试中，Antigravity 认领分配引擎、Codex 认领报表，双方交换样例并复核对方的查询；独立验收程序对 105 组数据做了 420 次视图比对，全部一致。[运行、暂停与争议处理](docs/team.zh-CN.md) · [订阅与离线恢复](docs/peers.zh-CN.md)

## 从源码运行

准备 Git 和带 SQLite FTS5 的 Python 3.10+ 虚拟环境，在源码根目录运行：

```sh
python -m pip install .
python examples/handoff_demo.py
python examples/direction_demo.py
python examples/resume_demo.py
python examples/roles_demo.py
hl doctor
```

看到 `"changed": ["src/auth.py"]` 和 `PASS` 就跑通了。

## 常见问题

<details>
<summary>两个客户端返回的 <code>project</code> 不一样？</summary>

服务从进程启动目录向上查找 Git 根。不同克隆和不同 worktree 各有一本账，请确认两个客户端打开的是同一个目录。

</details>

<details>
<summary>文件没出现在回执里？</summary>

先看 `coverage`、`skipped_reasons` 和 `truncated`。自动扫描最多记录 30 个合格文件，敏感路径、过大的文件和交接前已删除的文件会被跳过。已提交或工作区干净时，可以显式传 `files=["src/auth.py"]`。只有清单非空、覆盖完整并且全部匹配时，`verified` 才为真。

</details>

<details>
<summary>和 basic-memory 这类记忆服务有什么区别？</summary>

记忆服务侧重跨项目的长期知识检索。Handoff Ledger 侧重**同一个仓库里任务交接的状态和文件证据**：谁做到哪一步、哪些文件在交接后变了、哪些改动已经验收。两者可以同时使用。

</details>

<details>
<summary>升级到 0.3.0 后，原来的笔记找不到了？</summary>

从 0.3.0 起，`hl config --format cursor` 等指定客户端的命令默认使用同名身份；`generic` 保留旧默认值。已有配置不会被改写，但更名后旧笔记仍在原分区。请先用 `handoff_status` 核对项目和身份，再决定是否切换。

</details>

<details>
<summary>同一个宿主里怎么分开开发和审查？</summary>

给每个角色配置独立的 `--instance`，并用 `--archive-task` 限定归档范围，详见[角色配置与记忆复用](README.zh-CN.md#在同一个宿主里分开开发和审查)。如果并行智能体不应共用笔记，可各自启动 `hl --project . serve --agent codex --isolated-instance`，正常退出后临时数据会被清理，需接续的进度请先写入共享交接。

</details>

<details>
<summary>从源码构建与验证</summary>

```sh
python -m unittest discover -s tests
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

</details>

## 文档

- [客户端接入手册](README.zh-CN.md)：五种客户端配置、首次交接和严格验收
- [更新日志与升级注意事项](CHANGELOG.md)
- [演示脚本](examples/handoff_demo.py) · [MCP 工具定义](src/handoff_ledger_mcp/server.py) · [回归测试](tests)
- [Model Desk Workbench](https://github.com/Klika-Wong/model-desk-workbench)：多助手协作的 Windows 桌面界面，本服务也可独立运行

## 参与与反馈

我手头能用的 AI 编程助手和运行环境有限，**最需要的是你在自己的客户端里跑一次交接**，告诉我结果。

- [提交客户端测试结果](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?title=%5BClient%20test%5D%20)：附上客户端版本、系统和测试的提交号
- [报告 Bug](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=bug_report.yml)：附上预期结果、实际现象和最短复现步骤
- [提出建议](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=feature_request.yml) · [挑一个开发任务](CONTRIBUTING.md#参与贡献)

我们优先补齐常用客户端接入、检索和交接验证。贴出日志前，请先删去密钥、私人路径和项目内容。

如果它帮你省了一次重复解释，欢迎点个 ⭐，或[分享给朋友](https://twitter.com/intent/tweet?text=%E5%A4%9A%E4%B8%AA%20AI%20%E5%85%B1%E7%94%A8%E4%B8%80%E6%9C%AC%E9%A1%B9%E7%9B%AE%E8%B4%A6%E6%9C%AC%E3%80%82%E5%88%87%E6%8D%A2%20Claude%20Code%20%E5%92%8C%20Codex%EF%BC%8C%E6%8E%A5%E7%9D%80%E4%B8%8A%E6%AC%A1%E7%9A%84%E4%BB%BB%E5%8A%A1%E3%80%81%E9%A1%B9%E7%9B%AE%E8%83%8C%E6%99%AF%E5%92%8C%E9%AA%8C%E6%94%B6%E8%AE%B0%E5%BD%95%E5%BE%80%E4%B8%8B%E5%81%9A%E3%80%82&url=https%3A%2F%2Fgithub.com%2FKlika-Wong%2Fhandoff-ledger-mcp)。

[![Handoff Ledger MCP Star History](https://api.star-history.com/svg?repos=Klika-Wong/handoff-ledger-mcp&type=Date)](https://www.star-history.com/#Klika-Wong/handoff-ledger-mcp&Date)

<!-- mcp-name: io.github.Klika-Wong/handoff-ledger-mcp -->
