# Contributing to Handoff Ledger MCP

For memory changes, run `python examples/roles_demo.py` in the installed test environment. Check separate worker connections, restart behavior, late events and legacy clients. Share only synthetic examples. Never attach a real ledger, private notes or pool contents.

[中文说明](#参与贡献) · [Open an issue](https://github.com/Klika-Wong/handoff-ledger-mcp/issues)

Help two coding assistants resume work in one Git working tree. A useful handoff tells the next person what changed, what evidence to inspect and which decisions are still pending.

## First contributions

We welcome ongoing collaborators as well as first-time contributors. Start with one small case. For larger changes, describe the user problem in an issue before building it.

- **Test an operator decision across two agents.** Run `examples/direction_demo.py`, then try the same sequence with your own clients. Check that a pending request survives an unrelated save and that a second agent can read the decision. Report any repeated prompt with a minimal reproduction.

- **Try a new client pair.** Use a scratch repository. Report the OS, client versions and launch arguments. Check that `handoff_status` shows the same project and distinct agent names. Change a file between handoffs and verify the second client sees it under `changed`. Distinguish a configuration check from a real handoff.
- **Improve receipt diagnostics.** Pick one skipped-file case. Show how to identify incomplete coverage and retry with an explicit file. Add a reproducible test that incomplete evidence never produces a verified receipt.
- **Design a read-only client profile.** Discuss it in an issue first. Inventory side effects including cursor advancement in `memory_feed`. Define tests for rejected writes and unchanged state before proposing a CLI flag. This is a proposal, not an available mode.

## Review boundaries

Everyday handoffs can be written directly. For strict work, the assistant drafts a scope and acceptance criteria. The operator approves the baseline, the worker claims and submits evidence, and the operator reviews the diff and tests before accepting. A proposed project memory becomes active only after confirmation. Keep approvals out of the MCP tool list. Never grant broader permissions as a side effect of generating a configuration.

Agent names partition notes by convention. They do not authenticate users. Review checks detect changes to covered files and cannot confine a process. A human-only workflow also needs host controls on terminal and file access.

## Test a change

With Git and Python 3.10+ in a fresh virtual environment, run these commands from the repository root.

```sh
python -m pip install -e .
python -X utf8 -m unittest discover -s tests
python -X utf8 examples/handoff_demo.py
python -X utf8 examples/direction_demo.py
hl doctor
python -X utf8 examples/resume_demo.py
python -X utf8 examples/offline_exchange_demo.py
python -X utf8 examples/context_benchmark.py
```

Keep each PR focused. Include the original problem, before and after behavior, tests run, remaining gaps and any permission or migration impact. Remove private paths, credentials, project data and claim values from examples. Keep local ledgers out of commits.

## 参与贡献

上下文对照脚本使用临时副本和已知关键词，核对相同答案后比较完整读取与分段读取的 JSON 字符数。可在独立环境安装 `tiktoken`，再用 `--tokens` 按 `o200k_base` 计数。首次运行可能下载公开词表。结果仅覆盖返回内容，不代表完整对话或实际账单。

我们在找愿意长期协作的开发者，也欢迎第一次参与开源的朋友。可以从一个小例子开始。先跑 `examples/direction_demo.py`，再用自己熟悉的两个客户端接力。检查待决提案能否跨会话保留、第二个助手是否重复请求已经给过的决定。复现问题可以先发 Issue，附上最小步骤。涉及协议或权限的改动，请在动手前先讨论设计。

先在临时仓库试一次跨客户端交接。可以补充一组真实接入记录，改进回执跳过文件时的提示，或讨论只读客户端方案。只读模式仍在提议阶段。请写明系统、客户端版本、复现步骤和验证结果，区别配置检查与实际交接。

普通交接直接记。严格任务先批准范围，后验收结果。项目记忆提案经确认后生效。新增能力请说明读写范围、失败时如何处理，以及谁有权批准。客户端名称用于区分笔记，不承担身份认证。审批权需要配合宿主的终端和文件权限管理。

请在独立虚拟环境运行上面的测试和演示。一个 PR 解决一个问题，附上改动前后表现、实测范围和未验证事项。不要上传本地账本、私人路径、凭据或真实项目内容。
