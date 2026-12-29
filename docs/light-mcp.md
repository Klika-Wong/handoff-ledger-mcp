# 接续协议兼容性 / Integration compatibility

日常接入由服务[自动适配](auto-session.md)。下列显式回执协议仅供维护已有集成使用。

The server adapts automatically. The explicit receipt protocol below is for existing integrations.

```json
{"task_id":"demo","previous":{}}
```

向 task_resume 传上面的参数，或向 project_brief 传 {"previous":{}}。省略 previous 始终使用原始完整响应。按项目、身份、工具、任务和查询参数分别保留结果，切换上下文或丢失本地副本后重新请求完整结果。

1. full 用本次完整结果替换旧内容，保存 sync_receipt。
2. unchanged 沿用上一次结果和回执。
3. delta 先删除 removed 列出的字段，再整体替换返回的业务字段和 sync_receipt。数组整组替换。sync、removed 和 sync_receipt 仅用于同步。

Use previous={} on the first read. Pass the latest sync_receipt as previous on subsequent matching reads. Replace on full, retain on unchanged, and delete removed keys before replacing returned fields on delta. Keep the new stamp. Omit previous after context loss. Changes to workflow state or verification trigger a full response. Each read still verifies current files and authorization. The sync stamp never replaces receipt, revision, since_revision or after_seq.

回执只用于减少重复文本。文件变化、流程状态变化会触发完整返回。写交接仍需当前 revision，分页仍按 changes.next_revision 和 task_memory.next_seq 前进。打开增量同步会增加首包大小，单次读取建议沿用默认参数。
