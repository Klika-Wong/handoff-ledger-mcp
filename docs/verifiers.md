# Operator-selected artifact verification (source preview)

`peer_reviewed` records the two peers' judgment. Optional independent verification
checks a **published team artifact**, using an installed verifier chosen by the
operator. Neither result grants final operator acceptance or changes strict tasks.
Existing teams continue without verification; their verification status is `not_run`.

## Deterministic local fixture

In the installed environment, run:

```sh
python -X utf8 examples/artifact_verifier_demo.py
```

This creates disposable synthetic data, uses the actual operator CLI and the
two-peer Python API, and starts three trusted verifier processes. It checks success,
failure, replacement/staleness and revocation without contacting model providers.
The regression suite additionally checks timeout, cancellation and concurrency.

## Select, execute and inspect

Read `board.work` with `hl team-status --run RUN`. Select a task's exact `version`
and `digest`; the digest includes its ID, artifact and evidence, as in peer review.
The receipt also records SHA-256 of the artifact's exact UTF-8 bytes.

```sh
hl team-verifier authorize --run RUN --task a --verifier json-object --version 1 --digest DIGEST --timeout 5
hl team-verifier run --receipt RECEIPT
hl team-verifier receipt --receipt RECEIPT
hl team-verifier history --run RUN
hl team-verifier history --run RUN --before SEQ
hl team-verifier cancel --receipt RECEIPT
hl team-verifier revoke --receipt RECEIPT
hl team-status --run RUN
```

Use the authorization response's `id` as `RECEIPT`. The receipt exists before
execution, so another operator terminal can cancel or revoke an in-flight run.
Authorization is **one-shot**, pinned to that artifact, installed verifier identity
and version, and deadline. It persists until consumed, cancelled or revoked; the
deadline starts when execution is reserved, not at authorization time. Changes
require a new authorization. It never accepts a runner path, command or model-provided
fixture. `run` returns exit 0 only for a currently effective `verified` result,
3 for a completed non-verifying attempt, and 1 for an unavailable/invalid request.

`team_read` / `team-status` includes `independent_verification`, the latest operator
selection for each artifact. An unexecuted newer selection reports `not_run` even
if an older selection passed. Read-only MCP `team_verification_receipts(run_id,
before=None)` and CLI `history` return up to 50 receipts, newest first; pass the last
`seq` as `before` for older rows. `receipt` retrieves one exact ID. These lookups
do not run workers or write audit/cursor state. No MCP authorization, revocation,
cancellation or execution tool is added.

### Receipt interpretation

- `status`: currently effective `verified`, `failed`, or `not_run`.
- `outcome` and `reason`: retained historical attempt result, even after later
  revocation or replacement. Never use `outcome` alone as a current verification.
- `stale`: the current artifact no longer matches the receipt's exact version,
  digest and byte hash. Its effective status is `not_run`, even if it once passed.
- `effective_reason`: current reason, such as `artifact_changed`, `revoked`,
  `timeout`, `cancelled`, or `invalid_json`.
- `state`: `authorized`, `running`, or `finished`. A running attempt has no success
  status. A crashed supervisor's overdue running record reads `failed` /
  `deadline_expired`, without claiming the worker was successfully terminated.
- `verifier`, `verifier_version`, `artifact_version`, `artifact_digest`,
  `artifact_sha256`, authorization/start/deadline/end times, cancellation/revocation
  times and bounded `output_bytes` identify what was approved and observed.
- `operator_acceptance` is always `not_granted`.

A later revocation withdraws current verification while preserving historical
success. An in-flight revocation records failure and cannot publish success.
Cancellation before execution prevents launch; cancellation during execution
records failure. Cancelling an already finished attempt records the request but
does not change its historical outcome. Use revocation to withdraw trust.

## What `json-object` version `1` checks

The artifact must be a UTF-8 JSON object, at most 64,000 bytes, without duplicate
keys, non-finite numbers or lone surrogate escapes. Number tokens have at most
128 characters; floating-point values must be finite in Python's float
representation. Object/array nesting is at most 32 containers (root depth 1).
This is a deterministic format check, **not validation of the goal, business rules,
schema, generated program behavior or peer-supplied evidence**.

Only artifact bytes reach the worker's stdin. Goal, replies, evidence and ledger
commands are never interpreted as code or runner selection. JSON strings containing
commands remain data. The parent handles SQLite receipt writes; the worker reads
stdin and emits a fixed verdict, without opening project files or using the network.

## Execution and trust boundary

- The parent starts the fixed installed worker with the current Python executable,
  `-I -S`, `shell=False`, a fresh temporary working directory, closed inherited
  descriptors, and a minimal environment (only Windows system-directory variables
  when present). The snapshot is bounded before launch.
- This is **separate-process isolation, not an OS sandbox**. Python's isolated
  mode disables project/user import paths and site initialization; it does not
  remove filesystem or network privileges. Trust the installed Python runtime,
  standard library, worker source, operator terminal and local ledger permissions.
  Names and local CLI access do not authenticate a human. Restrict agent shell
  access externally if operator-only approval must be enforced against that agent.
- The operator chooses a 1–30 second deadline, default 5, including worker startup.
  The supervisor uses a monotonic deadline and polls at most every 50 ms during
  execution; OS scheduling and process cleanup can add latency. SQLite checks use
  a 50 ms busy timeout so a locked ledger fails closed instead of delaying the
  worker deadline by the normal database timeout.
- Combined stdout/stderr is read with a hard 4,096-byte cap plus one overflow
  sentinel byte. Overflow, malformed verdicts, unexpected exits, launch errors,
  timeouts and cancellation fail closed. Unexpected raw output and exception text
  are not stored in the receipt. `output_bytes` is bounded observed output, not
  the number of bytes a faulty process attempted to emit.
- Launch is serialized with ledger changes; authorization and artifact identity
  are rechecked during execution and in the final transaction. Revocation,
  cancellation or a changed artifact cannot promote a successful worker verdict.
  The supervisor kills and reaps its worker on cancellation/deadline/overflow.
  This worker never spawns children; there is no general process-tree sandbox.
- Ctrl-C and a local Python `threading.Event` cancellation record failure.
  Abrupt supervisor/host termination or an unavailable ledger can leave a
  `running` receipt. It never becomes verified and is never retried automatically.
  Inspect it, cancel/revoke it, then authorize a new attempt if appropriate.
  Hard-killing the supervisor is not a guaranteed process-tree cancellation.

Python callers can use `artifact_verifier.run(exchange, receipt_id, cancel=event)`,
`read`, and paginated `history`. `authorize` and `control` are the trusted
operator CLI's backing APIs, not client capabilities.

### Extension boundary

New verifiers require a reviewed installed-code change with a stable identity and
version, bounded snapshot input, fixed verdict schema, and documented read/write,
network, cancellation and child-process behavior. `_spawn` is a private,
fixed-command boundary, not a plugin or arbitrary-command API. Preserve exact
binding, one-shot authorization, deadline/output enforcement, final transactional
rechecks and operator-only approval. Do not load runners from artifacts, model
responses, goal text, ledger fields or a project path. Code execution would need
a separately designed host isolation policy; this format verifier does not
authorize or provide it.

## 中文摘要

`peer_reviewed` 只记录双方复核；`independent_verification` 单独记录操作者选定的
验证器结果，两者均不授予最终验收。默认不运行验证器。

先用 `team-status` 读取产物的精确 `version` 和 `digest`，再通过上面的
`team-verifier authorize` 授权一次执行。审批、撤权、取消与运行仅由操作者 CLI
提供；MCP 只能读当前摘要和分页回执。操作者权限仍依赖宿主终端与数据库文件权限。

首个内置验证器是 `json-object` v1，只验证受限 JSON 格式。回执绑定团队、任务、
产物版本、原摘要、UTF-8 字节摘要及验证器版本。`outcome` 保存历史结果，
`status` 才是当前有效结果；产物改变后显示 `stale=true` 和 `status=not_run`，
撤权也撤销当前验证效力。验证失败与双方复核通过可以同时存在。

验证器运行于独立 Python 子进程，**不是操作系统沙箱**。使用固定安装代码、
隔离导入参数、临时工作目录、受限输入输出与最小环境；不执行目标、产物、
证据或账本中的命令。默认 5 秒截止，可选 1–30 秒；合并输出最多 4,096 字节。
超时、取消、撤权、版本改变、异常或过大输出都不能产生有效成功回执。
突然杀死主管进程可能遗留运行记录；它不会自动重试或变成成功，需要检查并取消/
撤权后重新授权。完整语义与限制见上文；离线演示使用临时合成数据，不调用提供方。
