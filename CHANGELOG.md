# Changelog · 版本记录

## Handoff Ledger MCP 0.3.0

Set a goal, a file list and acceptance criteria once. Agents can investigate and retry within that scope. If a change needs your judgment, compare the current and proposed values, the reason and the risk. Other work can continue while you decide.

- Use `hl direct` to set a direction, `hl direction` to inspect it and `hl decide` to resolve a specific proposal. The MCP tools cannot issue approvals.
- Use `hl resume` to recheck a checkpoint. History, Git HEAD and file receipts help the next agent identify stale work. Test outcomes are self-reported.
- Existing quick topics need no configuration. Strict tasks keep their own approval and review. Limit shell access separately.

## 中文说明

人定目标、可改文件和验收标准，助手自主实现、调试和重试。需要调整方向时，助手列出建议、理由和风险，人只决定这一项。下一位助手可以沿用已确认的决定。普通轻交接仍然无需配置，正式工单继续独立验收。

## Upgrade / 升级

Stop writers and back up the local ledger first. Upgrade all clients writing to directed topics. Older installations may only retain the last checkpoint. Existing private notes stay under the original client name.

先关闭写入进程并备份本地账本。使用方向设置前，统一升级各写入端。旧版已经覆盖的记录无法找回。更新客户端名称前请核对原有笔记分区。

```sh
python -m pip install --upgrade handoff-ledger-mcp==0.3.0
hl --help
```

[中文手册](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/v0.3.0/README.zh-CN.md) · [English guide](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/v0.3.0/docs/guide.en.md) · [Help us build it / 参与开发](https://github.com/Klika-Wong/handoff-ledger-mcp/blob/main/CONTRIBUTING.md)
