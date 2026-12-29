# 自适应交接与运行统计 / Adaptive handoffs

## 接手

服务自动识别接入场景，优先复用当前连接中已经读取的内容。下列参数供兼容已有集成时参考。

```json
{"task_id":"demo","context_usage":{"used":8200,"size":10000},"remaining_chars":1800,"previous":{}}
```

- 根据目标、文件、验收项和交接长度选择 240、600 或 1200 字符的可选记忆正文预算。客户端可传相同单位的已用量和容量。达到 80% 时降至 240，再受剩余字符四分之一限制。project_brief 也接受这两项。没有客户端用量时不猜测真实上下文窗口。该限制只管记忆正文。
- 有警告、未决问题或重要约束无法完整保留时回退全文。summary_truncated 为 true 时使用相同 task_id、adaptive=false 并省略 previous 取全文。自适应模式下历史同版正文若有 summary_ref，读取本次响应的 summary。
- 保留上一份结果，按[同步协议](light-mcp.md)传回 sync_receipt。上下文丢失后省略 previous。复用只减少重复返回，仍然核对当前文件。
- 继续使用原有事件日志、确认、替代、有效期和证据重查。自动召回只加载项目和当前任务。代码提示按任务、文件夹、项目选取明确共享的偏好。同层同范围重复项合并，同标题不同内容暂不注入。在 `hl board --memory` 核对并修订冲突。关闭代码共享只限制自动注入，不提供私密存储。私密内容应使用专用私有分区。

## 恢复

`hl code` 仍需明确指定 `--yes --auto-resume` 才允许后台恢复。额外指定 `--retry-preflight` 后，只有确认尚未提交的客户端不可用错误才扩展到等待队列。沿用原候选和项目校验，单个等待作业最多 6 轮，最迟 24 小时后停止开启新轮次。每轮可以尝试多个原候选。这不是费用上限。等待时不接收残缺回复。

用 `hl recovery list` 查看、`hl recovery cancel TOPIC` 取消、`hl recovery revive` 唤醒本项目等待项。进程中断且提交状态不明时，唤醒会转为 needs-review。先检查原宿主回执和 `hl resume TOPIC`，确认后再决定是否继续。

## 用量

`hl board` 的任务页显示本项目累计统计。净省字符按相同记忆预算和本次读取的未摘录完整结果，减去包含同步回执的实际结果。使用紧凑 JSON 字符数，排除 MCP 外层封装和工具定义。负值显示为额外开销。平均接手字符仅统计 task_resume。记忆命中为 memory_search 非空调用数除以搜索次数。旧搜索记录可计入，交接字符从启用统计时开始累计。

Token 直接复用现有 token_usage 已结算记录。完整供应商实报与部分或全部估算分列。无数据用横线表示。未入账的外部调用不在统计中。新增统计仅保存工具、响应模式、次数和字符合计。

## Standalone usage

Use the installed Ledger package without a workbench service. The server selects safe excerpts automatically for everyday handoffs. Pass adaptive=false without previous to read the complete handoff. Optional context_usage takes used and size in matching units. Memory budgets tighten at 80% occupancy. Keep sync receipts only within the same context.

The optional --retry-preflight flag requires --auto-resume. Recovery starts at most six rounds within 24 hours and never replays uncertain submissions. Check hl recovery list before reviving. The board separates reported and estimated token totals. Compact JSON character counts include sync overhead and do not measure tokens.
