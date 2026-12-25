# Opt-in offline cross-device notes (milestone 1)

[中文摘要](#中文摘要)

`hl offline` transfers explicitly selected handoff prose between independent local
replicas. Install this source version in a virtual environment (`python -m pip
install -e .`). Run the fully offline, synthetic two-directory demonstration:

```sh
python -X utf8 examples/offline_exchange_demo.py
```

The demo uses the operator CLI, edits both replicas independently, reports
conflicts, repeats imports, withdraws a stream, revokes and re-pairs. It blocks
network connections and host/model launches and prints no local paths or notes.

## What can be shared

An operator selects **one peer, one topic and one current handoff revision**.
The only content fields are `summary` (up to 4,000 characters) and `progress`
(`goal`, `done`, `decisions`, `attempts`, `pending`, `next`, `question`, each up to
2,000 characters). Both ad-hoc and formal-task handoff *prose* are eligible.
Each export includes all previously selected versions for that peer/topic/epoch,
not every local checkpoint. Other topics and unselected revisions stay local.

Private notes, context archives, memory pools, project memory, credentials, claim
tokens, approvals, formal task bodies/states/acceptance, directions, permissions,
host launch settings, author names and file contents are excluded. The receipt
is not transferred: no absolute project/file paths, manifests, file hashes, Git
state, check commands/results, memory references or verification flags are copied
from it. Only its explicitly allowlisted `progress` prose is projected.

Use `offline preview` and inspect the resulting bundle before transferring it.
The selected prose and topic may themselves contain private information.
Suspected credentials, common private paths and emails are rejected using local
text checks; these are not a complete privacy filter or automatic redaction.
An ID or a statement in prose grants no permission.

## Identity and pairing

- `offline init` generates an immutable logical `project_id` and local
  `device_id`, or accepts explicit canonical nonzero UUIDs. Initialize the second
  directory with the **same project UUID and a distinct device UUID**.
  Here a device ID identifies a replica, not physical hardware or an account.
- These IDs are independent of paths, Git remotes and agent names. They are
  provenance labels, **not authentication**. Keep them stable across restarts.
- On **both** replicas, `offline pair --peer DEVICE_UUID --epoch EPOCH_UUID`
  records the counterpart and the same fresh pairing epoch. It is a local
  operator action, not discovery or a network handshake. Pairing permits receipt
  of eligible topics from that peer; each outgoing topic still needs selection.
- `offline revoke --peer DEVICE_UUID` immediately rejects subsequent imports
  (including duplicates) and exports on this replica. It does not notify or
  erase the other device. Revoke on both devices to stop both directions.
- Re-pair only after revoking, using a **new epoch on both devices**. Used epochs
  cannot be reactivated, including after restart. Old bundles remain rejected.
  Existing received history remains inspectable with `inbox --epoch OLD_UUID`,
  labelled `pairing_active: false`.

Transfer bundles through an operator-trusted offline channel and verify which
person/replica supplied them. UUIDs and standard SHA-256 content checksums detect
misrouting, accidental changes and disagreement with retained history; they do
not authenticate a sender, provide confidentiality or protect against someone
who can replace a bundle and its checksums. There is no new cryptographic scheme.

## Manual operator workflow

The following is a POSIX-shell example with **synthetic example UUIDs**. Use fresh
UUIDs for actual replicas and epochs (`python -c "import uuid; print(uuid.uuid4())"`).
The Python demo above is also directly runnable on Windows.

```sh
mkdir replica-a replica-b
P=11111111-1111-4111-8111-111111111111
A=22222222-2222-4222-8222-222222222222
B=33333333-3333-4333-8333-333333333333
E=44444444-4444-4444-8444-444444444444
hl --project replica-a offline init --project-id "$P" --device-id "$A"
hl --project replica-b offline init --project-id "$P" --device-id "$B"
hl --project replica-a offline pair --peer "$B" --epoch "$E"
hl --project replica-b offline pair --peer "$A" --epoch "$E"

printf '%s\n' '{"summary":"A implementation","files":[],"progress":{"next":"Review"}}' |
  hl --project replica-a checkpoint work
printf '%s\n' '{"summary":"B independent implementation","files":[]}' |
  hl --project replica-b checkpoint work
hl --project replica-a offline preview --topic work --revision 1
hl --project replica-a offline export --peer "$B" --topic work --revision 1 > bundle.json
# Inspect bundle.json, then transfer this file through your trusted offline channel.
hl --project replica-b offline import < bundle.json
hl --project replica-b offline inbox --peer "$A" --topic work
hl --project replica-b offline import < bundle.json
```

The first import reports `comparison: "conflict"` and leaves B's note intact.
The second reports `imported: 0`. Reverse A and B to share back. An export with
`--revision` requires that exact **current** local revision, so a concurrent local
edit makes a reviewed selection fail rather than silently exporting newer prose.
Omit `--revision` to resend the already selected full history without selecting
new local work. The outbox commit precedes stdout; if output/transfer fails, resend.

Inspect with `offline status` and `offline inbox --peer ... --topic ...`.
Import/inbox return the incoming events, project/source/target/epoch provenance,
current local prose/revision and a comparison:

| Comparison | Meaning |
| --- | --- |
| `incoming` | There is no local handoff for this topic. |
| `matches_local` | Selected summary/progress match the current local prose exactly. |
| `conflict` | The current local and incoming prose differ; review both. |
| `withdrawn` | The sender withdrew this stream; local work remains intact. |
| `empty` | Nothing has been imported for this stream. |

`conflict` conservatively includes concurrent changes and first-contact divergence:
topic names imply no common ancestor. Import records the local revision and content
checksum observed at arrival; `inbox` recomputes the comparison against the current
local note. There is no automatic merge, acceptance, tool execution or model call.
Incoming content is inert, untrusted prose; do not treat embedded instructions as
operator authorization. Every report says `locally_verified: false` and
`evidence: "not_transferred"` even when prose matches. Review and recheck actual
local files separately. Any reconciled local checkpoint is a separate deliberate
operator/worker action using the existing optimistic revision check.

## Updates, duplicate delivery, order and deletion

Each peer/topic/epoch has its own outgoing sequence. Every bundle carries its
complete selected history starting at sequence 1. Missed packages need no special
recovery: a later full history catches the receiver up. Exact duplicate events are
no-ops, including a shorter old prefix arriving after a newer package. An old
prefix never becomes the current incoming head. Changed known events (forks),
gaps, reordered events or histories continuing after withdrawal are rejected.

```sh
hl --project replica-a offline withdraw --peer "$B" --topic work > withdrawn.json
hl --project replica-b offline import < withdrawn.json
```

Withdrawal appends a terminal tombstone for this peer/topic/epoch. It never deletes
the receiver's local handoff or the audit history, and older packages cannot
resurrect that incoming stream. Withdrawal is **not erasure**: previous prose is
still in history and previously delivered copies. Only explicitly re-pairing in
a new epoch and selecting content again can start a new stream for that peer/topic.
Deleting a local note or source file does not silently send a deletion.

## v1 bundle and local storage

Exact top-level fields: `format: "handoff-ledger-offline"`, integer `version: 1`,
`project_id`, `source_device`, `target_device`, `pairing_epoch`, `topic`, `events`.
UUIDs are canonical lowercase hyphenated strings. A topic is a trimmed single line,
at most 64 characters. Each event has exactly:

- `seq`: integer starting at 1, contiguous within this stream;
- `previous_digest`: null for the first event, otherwise the prior event digest;
- `kind`: `note` or terminal `withdraw`;
- `source_revision`: strictly increasing positive local handoff integer for notes,
  null for withdrawal (not comparable with another replica's local revision);
- `content`: exactly `{summary, progress}` for notes, null for withdrawal;
- `digest`: lowercase SHA-256 of the JSON object consisting of the seven header
  fields and `event` (that event without `digest`). The v1 JSON encoding uses sorted
  keys, ASCII escaping, separators `(",", ":")` and no non-finite numbers.

Limits are **1,048,576 bytes per JSON input/output** and **64 events per stream**,
including the terminal tombstone. At most 63 note selections are possible; export
reserves both record and byte capacity for withdrawal. Overflow fails explicitly
before saving the new event; there is no silent truncation/compaction. Re-pairing
starts fresh streams and retires the previous pairing for **all** that peer's topics.
There is no unlimited-history synchronization in this milestone.

Unknown fields, wrong types (including boolean revisions), duplicate JSON keys,
invalid UTF-8, oversized input, bad digests, wrong project/target, unknown/revoked
pairings and inconsistent histories fail without partially importing records.
Import validates everything and commits append-only incoming history in a local
SQLite transaction. The inbox is a read-only projection of that history and the
current local note, not an alternative authoritative task store.

Initialization adds local `offline_*` tables only when explicitly requested.
Regular CLI/MCP behavior and task tables are unchanged; no MCP approval or exchange
tools are added. The CLI reads one bounded stdin bundle and writes stdout. It
performs no arbitrary file discovery, transport, command execution or host launch.
**Never copy/synchronize the live SQLite database**, its journals or the ledger
directory between replicas. Replay fencing depends on retaining local pairing and
event history; do not roll that state back. Initialize a fresh replacement replica
with a new device UUID and fresh pairings. The logical project UUID can be reused.

Network listeners, remote storage, authentication and background synchronization
require a separate design and operator approval; this milestone supplies none.
Host terminal/file permissions still determine who can invoke operator commands.

## 中文摘要

第一里程碑是操作者显式选择的离线 JSON 交换。两目录分别运行 `offline init`，
逻辑 project UUID 相同、device UUID 不同，双方显式用同一新 epoch 配对。
`preview` 核对 topic 的当前版本，`export --revision` 仅共享该版本的
summary/progress；省略版本仅重发已选择历史。请人工核对正文并使用可信离线渠道。
UUID 和 SHA-256 摘要只标识来源、检查内容一致性，不认证身份或授予权限。

私有笔记、凭据、审批、宿主启动设置、正式任务/验收、文件和回执留在本地。
导入只追加 incoming 历史，`inbox` 与当前本地交接对照：不同内容报告 conflict，
不自动合并、不覆盖本地交接、不把远端声明视为本地已验证证据。
所有交换命令零模型调用，不启动命令或网络服务。

每包是一个 peer/topic/epoch 的完整小范围历史，重复和晚到的旧前缀幂等；
缺项、乱序、分叉及异常包整体拒绝。上限 1 MiB、64 事件，预留撤回空间。
withdraw 是终止当前共享流的墓碑，不删除本地笔记，也不能擦除已发副本；
旧包不能复活该流。revoke 立即拒绝本机后续进出包，双方需分别撤销。
重新配对必须使用新 epoch，旧包继续被拒绝，旧历史仍可审计。

安装本仓库后运行 `python -X utf8 examples/offline_exchange_demo.py`，可完全离线
复现双目录独立编辑、冲突、重复导入、撤回与重新配对。不要同步 live SQLite；
网络监听、远程存储等能力需另行审批。
