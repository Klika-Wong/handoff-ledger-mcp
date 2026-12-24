**简体中文** · [English](README.en.md)

<p align="center"><img src="docs/readme/logo.png" width="76" height="76" alt="Handoff Ledger"></p>

# Handoff Ledger MCP · 多个 AI 共用一本项目账本 [![Tweet this](https://img.shields.io/badge/Tweet_this-111111?logo=x&logoColor=white)](https://twitter.com/intent/tweet?text=%E5%A4%9A%E4%B8%AA%20AI%20%E5%85%B1%E7%94%A8%E4%B8%80%E6%9C%AC%E9%A1%B9%E7%9B%AE%E8%B4%A6%E6%9C%AC%E3%80%82%E5%88%87%E6%8D%A2%20Claude%20Code%20%E5%92%8C%20Codex%EF%BC%8C%E6%8E%A5%E7%9D%80%E4%B8%8A%E6%AC%A1%E7%9A%84%E4%BB%BB%E5%8A%A1%E3%80%81%E9%A1%B9%E7%9B%AE%E8%83%8C%E6%99%AF%E5%92%8C%E9%AA%8C%E6%94%B6%E8%AE%B0%E5%BD%95%E5%BE%80%E4%B8%8B%E5%81%9A%E3%80%82&url=https%3A%2F%2Fgithub.com%2FKlika-Wong%2Fhandoff-ledger-mcp)

**任务做到哪一步，为什么这样改，哪些改动已经验收？**

Claude Code 做到一半，换 Codex 接手，不用从头再讲一遍。上一个助手留下进度和下一步，接手的助手能查到当时的决策依据和验收结果，还能核对哪些文件与交接时不一致。

Handoff Ledger 是一个本地 MCP 服务。多个助手在**同一个 Git 工作目录**里共用任务、项目上下文和验收记录。日常交接写一条摘要，重要改动由你批准范围、检查交付。

**从一个目标开始双端协作**　Codex 和反重力可以协商分工、认领子任务、交换证据并交叉复核。你设定目标和预算，双方无法解决的分歧交给你。

[试用双端协作](#从目标到交叉复核) · [订阅与离线恢复](docs/peers.zh-CN.md) · [独立追读与并发追加](README.zh-CN.md#两个助手如何独立跟进同一任务)

[![CI](https://github.com/Klika-Wong/handoff-ledger-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Klika-Wong/handoff-ledger-mcp/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/handoff-ledger-mcp)](https://pypi.org/project/handoff-ledger-mcp/)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-176B55)](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/pyproject.toml)
[![MIT License](https://img.shields.io/badge/License-MIT-blue)](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/LICENSE)
[![PyPI downloads](https://img.shields.io/pypi/dm/handoff-ledger-mcp)](https://pypistats.org/packages/handoff-ledger-mcp)
[![Glama](https://glama.ai/mcp/servers/Klika-Wong/handoff-ledger-mcp/badges/score.svg)](https://glama.ai/mcp/servers/Klika-Wong/handoff-ledger-mcp)

**招募协作者** · [实测一次双客户端接力](#邀请协作验证新版交接) · [挑一个开发任务](CONTRIBUTING.md#参与贡献) · [反馈问题](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=bug_report.yml)

欢迎带来失败案例、并发测试或文档改进。先用虚构项目复现，再提交脱敏的 Issue 或 PR，由维护者审核后合并。

[下载源码 ZIP](https://github.com/Klika-Wong/handoff-ledger-mcp/archive/refs/heads/main.zip) · [快速开始](#快速开始) · [客户端接入手册](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.zh-CN.md) · [实测范围](#011-客户端实测范围)

![同一条交接中，src/auth.py 已变，测试文件未变](docs/readme/walkthrough.gif)

*约 10 秒。根据本地演示脚本的真实输出制作，两个 MCP 进程共用一个临时 Git 仓库，无需 AI 账号。*

## 从目标到交叉复核

以下功能随仓库源码提供，PyPI 0.4.0 尚未包含。按[快速开始](#快速开始)在独立虚拟环境安装源码，然后进入可信的空白测试目录。先试手动模式，不会启动模型。

```sh
hl --project . team --manual --goal "设计库存分配查询，给出缺货与跨仓拆单的验收样例" --calls 10
```

命令返回一个 `run` 编号。用 `hl --project . team-status --run ID` 查看协作板，把 `ID` 换成该编号。手动模式由两个绑定的 MCP 客户端通过 `team_read` 和 `team_submit` 推进。

**自动模式会把目标和本轮共享内容发送给两端模型并消耗额度。** 先用 `hl --project . discover` 核对宿主和型号，确认后去掉 `--manual` 创建新的自动任务。调用次数与输入字符上限不能代替费用上限。双方通过复核后，仍需独立验收产物。

一次虚构多仓订单测试中，反重力认领分配引擎，Codex 认领报表。双方交换样例并复核了对方的查询。独立验收程序对 105 组数据做了 420 次视图比对，全部一致。[查看运行、暂停和争议处理方法](docs/team.zh-CN.md)

## 我们的愿景

**让人决定方向，让 AI 自己把细节做完。** 切换助手时，项目应该记得人为什么作出某个决定、哪些问题还没解决、上次的测试结论还能不能用。你不必在两个对话窗口之间反复转述这些信息。

比如，助手想新增一个测试文件。它可以先把理由和风险写下来，继续排查已经允许修改的代码。你只需要决定是否扩大范围。换一个助手接手，它能看到同一份决定，也能查到哪些证据需要重新核实。

## 一次交接，怎么发现摘要已经过时？

Claude Code 留下的摘要说「TTL 已设为 60，接下来检查测试」。切换到 Codex 之前，你在另一个窗口把 60 改成了 90。两次编辑都没提交，摘要也没更新。

Codex 读回这条交接，发现 **`src/auth.py` 与交接时不一致，`src/test_auth.py` 仍然一致**。它先打开 `src/auth.py`，就能看到现在的值是 90。SHA-256 用来核对已记录文件的当前内容，具体改了什么还要看文件或 Git 差异。

写交接时调用一次 `task_handoff`，默认扫描 Git 改动。接手时只传话题名，服务会重新核对已记录的文件。两个助手同时更新摘要时，旧版本写入会被拒绝。[交接实现](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/exchange.py) · [回执字段](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.zh-CN.md#常见问题与参考)

## 重要改动，先批准再验收

例如把 TTL 调到 120，只允许改实现和测试。让助手用 `task_propose` 列出这两个文件和验收条件，你在仓库里运行 `hl approve`，看清范围后按 **y** 锁定基线。助手领单、修改、提交后，你运行 `hl review` 核对哈希和 Git 差异统计。看过实际代码并跑完测试，再按 **y** 验收、**n** 打回或 **s** 暂缓。全程不用手抄工单 ID。

实测中，我们故意让工作区写着 120，暂存区留着 121。即使工作区指纹与交付时一致，验收也会指出暂存版本不符。工具不会替你暂存、提交或恢复文件。需要把审批权留给人时，请同时限制助手的终端权限。[验收检查](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/git_state.py)

## 哪些内容留给下一个助手

**项目决定**可以由助手提出，经你确认后共享。**工作笔记**按项目和客户端名称分开。接手时先用 `project_brief` 看摘要，再按需要检索记忆或展开上下文。0–3 级摘要保留了到原文的引用，可以逐层找回。

默认项目数据在本机 `.handoff-ledger/`，使用 SQLite FTS5 和 JSONL。只需 Python 和官方 MCP SDK，无需 Docker、向量数据库或 Embedding API。文件回执保存指纹和元数据，摘要和笔记以文本保存。请勿写入真实密钥。

## 让人决定范围，让助手处理细节

在有 `ttl.py` 的练习仓库运行下面两行。第一行约定方向，第二行只预览计划，不会发起审批。

```sh
hl direct ttl-fix --goal "Set TTL to 90" --file ttl.py --accept "Keep public API"
hl direction ttl-fix --plan ttl.py --plan test.py
```

助手可以直接修改 `ttl.py` 并重试测试。新增 `test.py` 需要先提出变更。用 `hl status` 找到待决话题，运行 `hl direction ttl-fix` 查看建议，再用 `hl decide` 作决定。普通话题无需设置方向。范围检查提供协作提示，终端权限仍需由宿主管理。

**0.2.0 接手入口**　`hl resume` 查看最近交接，`hl resume <话题> --history` 查看历史。旧报告仍保留，文件或 Git HEAD 变化后会提示重新核实。详见[接手上次的任务](README.zh-CN.md#接手上次的任务)。

**0.3.0 方向设置**　用 `hl direct` 约定目标、文件范围和验收条件。助手自主调试和重试，改变方向时再请你决定。[查看示例](README.zh-CN.md#人定方向助手自主执行)

**0.4.0 并行协作**　同一个宿主下的开发者和审查者可用独立的 `--instance` 保存各自的笔记和阅读进度，并通过 `--archive-task` 限定归档范围。参见[角色配置与记忆复用](README.zh-CN.md#在同一个宿主里分开开发和审查)。

并行智能体可各自启动独立的 `hl --project . serve --agent codex --isolated-instance`。即使任务相同，私有笔记和上下文也分开保存。正常退出后临时数据清理，需接续的进度请先写入共享交接。

## 快速开始

准备 Git 和带 SQLite FTS5 的 Python 3.10+ 虚拟环境。想先看动图里的结果，下载并解压上面的 ZIP，在含 `pyproject.toml` 的目录运行。

```sh
python -m pip install .
python examples/handoff_demo.py
python examples/direction_demo.py
python examples/resume_demo.py
python examples/roles_demo.py
hl doctor
```

看到 `"changed": ["src/auth.py"]` 和 `PASS` 就跑通了。只想装工具时，[PyPI](https://pypi.org/project/handoff-ledger-mcp/) 上的安装命令是 `python -m pip install handoff-ledger-mcp`。

在 0.3.0 中，`hl config --format cursor` 等指定客户端的命令默认使用同名身份。`generic` 保留旧默认值，建议显式填写 `--agent`。已有配置不会被改写。更名后旧笔记仍在原分区，请先用 `handoff_status` 核对项目和身份，再决定是否切换。

从 0.1.1 起，MCP 客户端可以直接用 `uvx handoff-ledger-mcp` 启动本地服务，等效于 `uvx handoff-ledger-mcp serve`。在终端直接运行时，程序会等待客户端从标准输入发来请求。查看用法请运行 `hl --help`。需要私有笔记时，为两个客户端分别配置 `serve --agent claude-code` 和 `serve --agent codex`。

**接入 Claude Code 和 Codex**，在刚安装的环境运行下面两行。

```sh
hl config --installed --agent claude-code --format claude-code
hl config --installed --agent codex --format codex
```

1. 把第一段服务配置合入 `~/.claude.json`，第二段合入 `~/.codex/config.toml`，保留原有服务。命令只打印配置，保留安装环境并重载客户端。
2. 在两端打开同一个 Git 仓库，分别让助手「调用 `handoff_status`，只告诉我项目路径和客户端名」。检查两边的 `project` 相同。默认从进程启动目录向上查找 Git 根，不同克隆和 worktree 各有一本账。
3. 在练习仓库新建 `demo.py`，写入 `ttl = 60`。对第一个助手说「用 `task_handoff` 在新话题 `ttl-demo` 留下摘要『TTL 为 60，接着检查测试』，确认记录了 demo.py。」
4. 把 60 改成 90 并保存。对第二个助手说「只读 `task_handoff(task_id="ttl-demo")`，告诉我哪些文件变了，先别改代码。」你应该看到 `demo.py` 出现在 `changed` 里。

## 邀请协作验证新版交接

如果你有两个 AI 编程客户端，欢迎试一次「A 留下结论，B 发现文件已变」。我们尤其想知道 Claude Code 原生登录、Codex、Gemini CLI、OpenCode 和 Cursor 在不同系统上的结果。没有模型账号也能跑本地自检。请按下方步骤从仓库源码安装，并附上测试的提交号。

[复现步骤、可复制提示词和反馈格式](README.zh-CN.md#用两种-ai-客户端验证接力) · [提交测试结果](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?title=%5BClient%20test%5D%20)

**此前的分支实测**　Windows 上双进程自检通过，Claude Code 已连接，Codex 原生客户端已直接调用接续和分段读取工具。新版的双模型自主接力仍需复核。欢迎提交脱敏失败案例或附回归测试的 PR，维护者审核后合并。

## 0.1.1 客户端实测范围

下表保留此前在 Windows 上的客户端实测记录。0.3.0 复跑了自动化测试和两项本地 MCP 双进程演示。新版方向设置仍欢迎大家在各客户端内实测。

| 客户端 | 在 Windows 上验证了什么 |
|---|---|
| Claude Code 2.1.335 ↔ Codex CLI 0.178.0-alpha.5 | 双向读写交接，识别文件变化，拒绝旧版本覆盖。Codex 起草工单，Claude Code 领单、修改并提交，终端完成审批和验收。 |
| OpenCode CLI 2.4.2 | 客户端的 `mcp list` 显示已连接。本次模型请求未能调用交接工具，尚未验证完整交接。 |
| Gemini CLI 0.72.1 | 客户端的 `mcp list` 显示已连接。本次模型请求在调用工具前停止，尚未验证完整交接。 |
| Cursor | 用生成的配置启动服务并完成 MCP 握手。本机未找到 Cursor，尚未在编辑器内验证。 |

这次 Claude Code 通过兼容网关使用 WorkBuddy 的 `hy4flash-free`，Codex 使用 `gpt-6.2-astra`。这次没有验证 Anthropic 原生登录。你可以继续用自己客户端已有的模型配置。客户端显示已连接后，试着让助手调用 `handoff_status`，确认模型也能实际调用工具。

## 使用与开发文档

- [版本说明与升级注意事项](CHANGELOG.md)

- [五种客户端配置、首次交接和验收步骤](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/README.zh-CN.md)
- [演示脚本](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/examples/handoff_demo.py) · [MCP 工具定义](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/src/handoff_ledger_mcp/server.py) · [回归测试](https://github.com/Klika-Wong/handoff-ledger-mcp/tree/main/tests)
- [Model Desk Workbench · 个人中台](https://github.com/Klika-Wong/model-desk-workbench) 提供多助手协作的 Windows 桌面界面。这个 MCP 服务可以独立运行。

<details>
<summary>文件没出现在回执里怎么办？</summary>

先看 `coverage`、`skipped_reasons` 和 `truncated`。自动扫描最多记录 30 个合格文件，敏感路径、过大的文件和交接前已删除的文件会被跳过。已提交或工作区干净时，可以显式传 `files=["src/auth.py"]`。只有清单非空、覆盖完整并且全部匹配时，`verified` 才为真。

</details>

<details>
<summary>从源码构建与验证</summary>

在源码根目录安装后，运行回归测试和两进程演示。

```sh
python -m unittest discover -s tests
python examples/handoff_demo.py
python examples/direction_demo.py
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

</details>

## 参与开发

欢迎带着真实的交接问题来试用。可以先用一个临时仓库，验证两个客户端能否接着同一项任务工作、识别文件变化、各自保留工作笔记。把客户端版本、步骤和脱敏结果发到 [Issues](https://github.com/Klika-Wong/handoff-ledger-mcp/issues)，或从[贡献指南](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CONTRIBUTING.md)选一个小改动。

我们优先补齐常用客户端接入、检索和交接验证。普通交接可以直接记录。严格任务由人批准文件范围、另行验收，项目记忆提案经确认后生效。MCP 不提供审批工具。若助手能运行终端命令，仍需在宿主中限制权限。

## 反馈与 Star History

**用的是其他客户端？** 我手头能用的 AI 编程助手和运行环境有限，暂时无法逐一适配所有客户端（harness）。欢迎在 [GitHub Issues](https://github.com/Klika-Wong/handoff-ledger-mcp/issues) 告诉我你用的工具、版本、系统，以及想在哪两个工具间接力。跑通了也欢迎分享配置或提 PR。遇到问题时请附上预期结果、实际现象和最短复现步骤，贴出前先删去密钥、私人路径和项目内容。

[报告 Bug](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=bug_report.yml) · [提出建议](https://github.com/Klika-Wong/handoff-ledger-mcp/issues/new?template=feature_request.yml) · [查看已有反馈](https://github.com/Klika-Wong/handoff-ledger-mcp/issues)

[![Handoff Ledger MCP Star History](https://api.star-history.com/svg?repos=Klika-Wong/handoff-ledger-mcp&type=Date)](https://www.star-history.com/#Klika-Wong/handoff-ledger-mcp&Date)

<!-- mcp-name: io.github.Klika-Wong/handoff-ledger-mcp -->
