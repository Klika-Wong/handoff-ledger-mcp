"""Typed output schemas for MCP tool responses.

All schemas use ``total=False`` with ``extra="allow"`` so FastMCP / MCPServer
publishes complete JSON ``outputSchema`` documentation while preserving every
runtime field (including mode-specific and optional keys) across mcp 1.x and 2.x.
"""
from __future__ import annotations

from typing import Annotated, Any

from pydantic import ConfigDict, Field
from typing_extensions import TypedDict

_ALLOW_EXTRA = ConfigDict(extra="allow")


class HandoffStatusOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    project: Annotated[str, Field(description="Resolved local repository root bound to this server.")]
    agent: Annotated[str | None, Field(description="Configured --agent name, or null when anonymous.")]
    identity: Annotated[str | None, Field(description="Effective bound actor identity (agent or agent:instance).")]
    instance: Annotated[str | None, Field(description="Optional worker instance suffix from --instance.")]
    private_scope: Annotated[str, Field(description="Private note scope: persistent or connection.")]
    context_scope: Annotated[str, Field(description="Context archive scope: project or connection.")]
    archive_task: Annotated[str | None, Field(description="Locked task_id from --archive-task, if set.")]
    archive_policy: Annotated[str, Field(description="Archive scoping policy: bound, task_required, or legacy_project.")]
    handoffs: Annotated[list[dict[str, Any]], Field(description="Active handoff topics with latest revision and summary preview.")]
    tasks: Annotated[list[dict[str, Any]], Field(description="Formal strict-mode tasks with ID, state, title, and worker.")]
    directions: Annotated[list[dict[str, Any]], Field(description="Directed Quick topics with operator scope and revision.")]
    modes: Annotated[dict[str, str], Field(description="Summary of default zero-friction vs opt-in strict workflows.")]
    peers: Annotated[dict[str, Any], Field(description="Active peer listener presence summary (online, recent, subscriptions).")]
    teams: Annotated[list[dict[str, Any]], Field(description="Recent multi-peer team runs recorded in this repository.")]
    acceptance: Annotated[str, Field(description="Authority boundary (controller_only: only the human accepts work).")]
    team_peer: Annotated[str, Field(description="Roster peer alias when bound via --team-peer.")]


class TeamReadOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    run: Annotated[str, Field(description="Team run identifier.")]
    board: Annotated[dict[str, Any], Field(description="Current team board state (revision, phase, tasks, work, roster).")]
    manual: Annotated[bool, Field(description="True when peers submit turns manually via team_submit.")]
    budget: Annotated[dict[str, Any], Field(description="Shared turn budget state (state, used, limit).")]
    turns: Annotated[list[dict[str, Any]], Field(description="Turn history ordered by revision and actor.")]
    pending: Annotated[list[str], Field(description="Peer IDs still expected to submit in the current round.")]
    acceptance: Annotated[str, Field(description="Boundary notice (peer review only; never operator acceptance).")]
    independent_verification: Annotated[dict[str, Any], Field(description="Latest independent verification status per task artifact.")]
    turn_timeout_seconds: Annotated[int, Field(description="Per-turn timeout in seconds on roster runs.")]
    blocked: Annotated[list[str], Field(description="Roster peers currently in running or uncertain status.")]
    interrupted_answers: Annotated[dict[str, Any], Field(description="Partial uncompleted answers when phase is needs_operator.")]
    past_answers: Annotated[dict[str, Any], Field(description="Published peer answers for the requested historical revision.")]
    turn: Annotated[dict[str, Any], Field(description="Prompt packet for the bound actor when its manual turn is active.")]
    format: Annotated[str, Field(description="Human-readable JSON format specification for the answer argument in team_submit.")]


class TeamVerificationReceipt(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    id: Annotated[str, Field(description="Verification receipt identifier.")]
    seq: Annotated[int, Field(description="Monotone receipt sequence; pass the last seq as before to paginate.")]
    run: Annotated[str, Field(description="Team run identifier.")]
    task: Annotated[str, Field(description="Task artifact key verified by this receipt.")]
    status: Annotated[str, Field(description="Effective verification status: verified, failed, or not_run.")]
    stale: Annotated[bool, Field(description="True if the current artifact digest no longer matches the verified snapshot.")]
    effective_reason: Annotated[str | None, Field(description="Effective reason for status (e.g. artifact_changed, revoked, cancelled, deadline_expired).")]
    operator_acceptance: Annotated[str, Field(description="Always not_granted; verification never grants operator acceptance.")]
    isolation: Annotated[str, Field(description="Runner isolation disclosure (separate_process_not_os_sandbox).")]


class TeamSubmitOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    published: Annotated[bool, Field(description="True if this turn completed and published the current round.")]
    revision: Annotated[int, Field(description="Board revision after recording the turn.")]
    phase: Annotated[str, Field(description="Team workflow phase after recording the turn.")]


class ProjectBriefOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    schema: Annotated[int, Field(description="Brief payload schema version.")]
    project: Annotated[str, Field(description="Resolved local repository root path.")]
    source: Annotated[str, Field(description="Brief source filename (PROJECT_CONTEXT.md).")]
    available: Annotated[bool, Field(description="True when PROJECT_CONTEXT.md exists and was read cleanly.")]
    summary: Annotated[str | None, Field(description="Opening summary text (up to 4000 chars), or null if absent.")]
    sha256: Annotated[str | None, Field(description="SHA-256 hex digest of PROJECT_CONTEXT.md, or null if absent.")]
    bytes: Annotated[int | None, Field(description="Byte size of PROJECT_CONTEXT.md, or null if absent.")]
    token_count: Annotated[int | None, Field(description="Always null; token counts are never guessed.")]
    automatic_injection: Annotated[bool, Field(description="Always false; context reads are explicit.")]
    memory_body_budget: Annotated[int, Field(description="Character budget applied to recalled memory bodies.")]
    pinned_memory: Annotated[list[dict[str, Any]], Field(description="Confirmed pinned project memory entries.")]
    decisions: Annotated[list[dict[str, Any]], Field(description="Confirmed active decisions and agreements within budget.")]
    decisions_omitted: Annotated[int, Field(description="Number of active decisions omitted by budget; page via memory_search(decisions_only=true).")]
    related_memory: Annotated[list[dict[str, Any]], Field(description="Top active memory entries relevant to question.")]
    active_handoffs: Annotated[list[dict[str, Any]], Field(description="Up to 10 most recently updated handoff topics.")]


class TaskRecordOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    id: Annotated[str, Field(description="Unique 32-hex formal task ID.")]
    state: Annotated[str, Field(description="Task lifecycle state: draft, queued, running, review, blocked, accepted, or cancelled.")]
    body: Annotated[dict[str, Any], Field(description="Task specification containing project, title, goal, files, acceptance, and baseline manifest.")]
    worker: Annotated[str | None, Field(description="Identity of the worker that claimed the task, or null.")]
    result: Annotated[dict[str, Any] | None, Field(description="Submission summary and SHA-256 file manifest after task_submit, or null.")]
    review: Annotated[dict[str, Any] | None, Field(description="Operator review verdict and independent evidence after hl review, or null.")]


class TaskClaimOutput(TaskRecordOutput, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    claim: Annotated[str, Field(description="One-time private claim credential; keep secret and pass only to task_submit.")]


class TaskHandoffOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    task_id: Annotated[str, Field(description="Handoff topic ID or formal task ID.")]
    mode: Annotated[str, Field(description="Workflow mode: quick (ad-hoc or directed topic) or strict (formal task).")]
    revision: Annotated[int, Field(description="Current optimistic-lock revision number (0 before first checkpoint).")]
    author: Annotated[str | None, Field(description="Actor identity that saved this revision.")]
    summary: Annotated[str | None, Field(description="Full handoff summary text, or null before first save.")]
    progress: Annotated[dict[str, Any], Field(description="Structured fields: goal, done, decisions, attempts, pending, next, question.")]
    checks: Annotated[list[dict[str, Any]], Field(description="Agent-reported command checks with command, exit_code, status, and result.")]
    receipt: Annotated[dict[str, Any], Field(description="Live SHA-256 verification receipt (verified, coverage, changed, missing, skipped_reasons, truncated, fingerprint).")]
    recommended_action: Annotated[str, Field(description="Recommended next step (e.g. continue, recheck, ask_human) based on receipt and questions.")]
    recheck_reasons: Annotated[list[str], Field(description="Reasons reported checks must be re-verified before relying on them.")]
    check_freshness: Annotated[str, Field(description="Freshness of reported checks relative to current files.")]
    check_source: Annotated[str | None, Field(description="Provenance of checks (self_reported_at_save, or null when no checks were recorded).")]
    saved_at: Annotated[str | None, Field(description="UTC ISO-8601 timestamp when this revision was saved.")]
    direction: Annotated[dict[str, Any], Field(description="Operator direction (scope, acceptance, revision, pending proposal) for directed topics.")]
    revisions: Annotated[list[dict[str, Any]], Field(description="Up to 50 recent revision previews returned when history=true.")]


class TaskResumeOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    task_id: Annotated[str, Field(description="Resumed handoff topic or formal task ID.")]
    mode: Annotated[str, Field(description="Workflow mode: quick or strict.")]
    state: Annotated[str, Field(description="Formal task state, or handoff for Quick topics.")]
    revision: Annotated[int, Field(description="Latest handoff revision number.")]
    author: Annotated[str | None, Field(description="Author of the latest handoff revision.")]
    summary: Annotated[str, Field(description="Full latest handoff summary text.")]
    progress: Annotated[dict[str, Any], Field(description="Structured progress fields from the latest handoff.")]
    receipt: Annotated[dict[str, Any], Field(description="Live SHA-256 file receipt verified against current workspace files.")]
    recommended_action: Annotated[str, Field(description="Action hint from receipt freshness and open questions.")]
    next_action: Annotated[str, Field(description="Concrete next-step guidance incorporating active warnings and workflow state.")]
    warnings: Annotated[list[str], Field(description="Active risk flags such as handoff_files_changed, evidence_recheck_required, or direction_pending.")]
    check_freshness: Annotated[str, Field(description="Freshness of reported checks relative to current workspace.")]
    check_source: Annotated[str | None, Field(description="Provenance of reported checks (self_reported_at_save, or null when none recorded).")]
    check_counts: Annotated[dict[str, int], Field(description="Counts of passed, failed, and not_run checks.")]
    recheck_reasons: Annotated[list[str], Field(description="Reasons checks cannot be trusted without re-running.")]
    direction: Annotated[dict[str, Any], Field(description="Operator direction scope and revision for directed topics.")]
    evidence: Annotated[list[dict[str, Any]], Field(description="Currently valid peer-shared findings (verification_status=agent_claim).")]
    evidence_recheck: Annotated[list[dict[str, Any]], Field(description="Stale shared findings whose source or scope changed and must be rechecked.")]
    memory_body_budget: Annotated[int, Field(description="Character budget applied to recalled memory bodies.")]
    pinned_memory: Annotated[list[dict[str, Any]], Field(description="Confirmed pinned memory entries.")]
    decisions: Annotated[list[dict[str, Any]], Field(description="Confirmed active decisions and agreements.")]
    decisions_omitted: Annotated[int, Field(description="Count of active decisions omitted by budget.")]
    related_memory: Annotated[list[dict[str, Any]], Field(description="Active memory entries relevant to this task.")]
    changes: Annotated[dict[str, Any], Field(description="Incremental handoff changes since since_revision with next_revision and has_more.")]
    task_memory: Annotated[dict[str, Any], Field(description="Incremental task-scoped memory events after after_seq with next_seq and has_more.")]


class ContextPlanOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    schema: Annotated[int, Field(description="Context route planner schema version.")]
    project: Annotated[str, Field(description="Resolved repository root path.")]
    task_id: Annotated[str, Field(description="Planned formal task or directed topic ID.")]
    available: Annotated[bool, Field(description="True when PROJECT_CONTEXT.md exists and was parsed cleanly.")]
    brief_sha256: Annotated[str | None, Field(description="SHA-256 hex digest of PROJECT_CONTEXT.md; pass unchanged to context_read or context_window.")]
    summary: Annotated[str | None, Field(description="Opening summary from PROJECT_CONTEXT.md.")]
    routes: Annotated[list[dict[str, Any]], Field(description="Matched route sections with tags, matched_tags, and verified paths.")]
    sources: Annotated[list[dict[str, Any]], Field(description="Verified candidate files with path, sha256, and bytes (never file bodies).")]
    unavailable: Annotated[list[dict[str, Any]], Field(description="Skipped pointers with sanitized reasons (missing, symlink, oversized, etc.).")]
    evidence: Annotated[list[dict[str, Any]], Field(description="Valid peer-shared findings (verification_status=agent_claim) matching current hashes.")]
    evidence_recheck: Annotated[list[dict[str, Any]], Field(description="Stale shared findings flagged for recheck with recheck_reason.")]
    loaded: Annotated[list[dict[str, Any]], Field(description="Up to 20 most recent context_reads audit records for this task.")]
    loaded_total: Annotated[int, Field(description="Total audited context reads recorded for this task.")]
    loaded_limit: Annotated[int, Field(description="Maximum rows returned in loaded (20).")]
    token_count: Annotated[int | None, Field(description="Always null; token counts are never guessed.")]


class ContextReadOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    task_id: Annotated[str, Field(description="Formal task or directed topic ID.")]
    read_id: Annotated[str, Field(description="Unique 32-hex audit receipt ID (shareable via context_share for nonempty bound context_window reads).")]
    source: Annotated[str, Field(description="Project-relative path of the source file.")]
    sha256: Annotated[str, Field(description="Verified SHA-256 hex digest of the full source file.")]
    brief_sha256: Annotated[str, Field(description="Verified SHA-256 hex digest of PROJECT_CONTEXT.md.")]
    text: Annotated[str, Field(description="Delivered file text or window excerpt (omitted when unchanged=true).")]
    bytes: Annotated[int, Field(description="UTF-8 bytes delivered in text (0 when unchanged=true).")]
    source_bytes: Annotated[int, Field(description="Total byte size of the source file.")]
    excerpt_bytes: Annotated[int, Field(description="UTF-8 byte size of the matched excerpt or full file.")]
    excerpt_sha256: Annotated[str | None, Field(description="Scope-bound SHA-256 digest of this excerpt; pass as held_excerpt_sha256 on repeat reads if you still hold it.")]
    unchanged: Annotated[bool, Field(description="True when held_excerpt_sha256 matched and text was omitted to avoid resending.")]
    full_excerpt_delivered: Annotated[bool, Field(description="True when the full requested text was included in this response.")]
    returned_bytes: Annotated[int, Field(description="Serialized UTF-8 byte size of this response payload.")]


class ContextWindowOutput(ContextReadOutput, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    found: Annotated[bool, Field(description="True when query matched or the requested range had content.")]
    start: Annotated[int, Field(description="Zero-based start character offset of the excerpt.")]
    end: Annotated[int, Field(description="Zero-based exclusive end character offset of the excerpt.")]
    line: Annotated[int, Field(description="One-based start line number of the excerpt.")]
    last_line: Annotated[int, Field(description="One-based end line number of the excerpt.")]
    next: Annotated[int | None, Field(description="Next sequential cursor offset, or null at end of file.")]
    next_match: Annotated[int | None, Field(description="Next match cursor offset for query, or null.")]


class ContextShareOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    read_id: Annotated[str, Field(description="Primary window receipt ID updated.")]
    shared: Annotated[bool, Field(description="True when a finding was published; false when retracted with empty finding.")]
    supporting_read_ids: Annotated[list[str], Field(description="Additional verified window receipt IDs bound to this finding (0 to 3).")]
    verification_status: Annotated[str, Field(description="Always agent_claim; shared findings never grant approval or independent verification.")]


class MemorySearchOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    entries: Annotated[list[dict[str, Any]], Field(description="Matching memory records (id, kind, stage, title, body, scope, seq, fact_time).")]
    items: Annotated[list[dict[str, Any]], Field(description="Alias of entries for client compatibility.")]
    total: Annotated[int, Field(description="Total matching records before limit slicing.")]
    stage: Annotated[str | None, Field(description="Applied stage filter, or null when searching all stages.")]
    counts: Annotated[dict[str, int], Field(description="Total entries grouped by stage.")]
    q: Annotated[str, Field(description="Evaluated search query string.")]
    limit: Annotated[int, Field(description="Maximum entries returned.")]
    fts5: Annotated[bool, Field(description="True when SQLite FTS5 full-text search index was used.")]
    next_offset: Annotated[int | None, Field(description="Next offset for decisions_only pagination, or null if exhausted.")]
    reference_now: Annotated[str, Field(description="UTC ISO-8601 timestamp when the index snapshot was built.")]


class PrivateNoteOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    event_id: Annotated[str, Field(description="Unique append-only event ID.")]
    seq: Annotated[int, Field(description="Monotone event sequence number in this memory store.")]
    ts: Annotated[str, Field(description="UTC ISO-8601 event timestamp.")]
    entry_id: Annotated[str | None, Field(description="Created memory entry ID.")]
    type: Annotated[str, Field(description="Event type (propose).")]
    kind: Annotated[str, Field(description="Memory category: fact, decision, agreement, lesson, risk, or preference.")]
    actor: Annotated[str, Field(description="Recorded author identity.")]
    scope: Annotated[str, Field(description="Memory partition: project, task-scoped, or private.")]
    fact_time: Annotated[str, Field(description="Recorded fact validity timestamp or unknown.")]
    payload: Annotated[dict[str, Any], Field(description="Stored title, body, and optional scope/identifiers payload.")]


class MemoryProposeOutput(PrivateNoteOutput, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    duplicates: Annotated[list[str], Field(description="Existing entry IDs with matching body and kind.")]
    possible_conflicts: Annotated[list[str], Field(description="Existing entry IDs with similar topic but different body.")]


class MemoryFeedOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    reader_id: Annotated[str, Field(description="Resolved scoped cursor identifier.")]
    events: Annotated[list[dict[str, Any]], Field(description="Append-only memory events with seq > previous_cursor (includes proposals and approvals).")]
    items: Annotated[list[dict[str, Any]], Field(description="Alias of events.")]
    count: Annotated[int, Field(description="Number of events returned in this batch.")]
    cursor: Annotated[int, Field(description="Persisted cursor sequence number after this call.")]
    next_cursor: Annotated[int, Field(description="Last returned event seq; pass as ack_seq with advance=false to acknowledge a previewed batch.")]
    previous_cursor: Annotated[int, Field(description="Cursor sequence before this call (or after applying ack_seq).")]
    latest_seq: Annotated[int, Field(description="Highest event sequence number in this scope.")]
    advanced: Annotated[bool, Field(description="True if advance=true persisted an updated cursor.")]
    acknowledged: Annotated[int | None, Field(description="Value acknowledged via ack_seq, or null.")]


class ContextCaptureOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    id: Annotated[str, Field(description="Newly generated 32-hex tier-0 archive block ID.")]
    tier: Annotated[int, Field(description="Archive tier (always 0 for captured originals).")]
    task_id: Annotated[str | None, Field(description="Bound task scope, or null when unscoped.")]
    session_id: Annotated[str | None, Field(description="Bound session scope, or null when unscoped.")]


class ContextCompressOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    id: Annotated[str, Field(description="Newly generated 32-hex summary block ID.")]
    tier: Annotated[int, Field(description="Summary tier (1, 2, or 3; source tier + 1).")]
    source_ids: Annotated[list[str], Field(description="Preserved lower-tier source block IDs linked to this summary.")]
    task_id: Annotated[str | None, Field(description="Scope task_id inherited and verified from source blocks.")]
    session_id: Annotated[str | None, Field(description="Scope session_id inherited and verified from source blocks.")]


class ContextBlockOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    id: Annotated[str, Field(description="32-hex archive block ID.")]
    tier: Annotated[int, Field(description="Hierarchy tier: 0 for original captures, 1 to 3 for summaries.")]
    content: Annotated[str, Field(description="Stored original text or summary body.")]
    source_ids: Annotated[list[str], Field(description="Direct lower-tier source block IDs (empty list for tier 0).")]
    task_id: Annotated[str | None, Field(description="Task scope bound to this block, or null.")]
    session_id: Annotated[str | None, Field(description="Session scope bound to this block, or null.")]


class ContextExpandOutput(ContextBlockOutput, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    sources: Annotated[list[dict[str, Any]], Field(description="Nested expanded source block trees when recursive=true (up to 100 blocks total).")]


class ContextStatusOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    project: Annotated[str, Field(description="Resolved archive storage directory path.")]
    task_id: Annotated[str | None, Field(description="Applied task scope filter, or null.")]
    session_id: Annotated[str | None, Field(description="Applied session scope filter, or null.")]
    tier_counts: Annotated[dict[int, int], Field(description="Archived block counts keyed by tier (0, 1, 2, 3).")]
    total_blocks: Annotated[int, Field(description="Total archived blocks matching the scope filter.")]
    sources: Annotated[list[str], Field(description="Sorted unique source block IDs referenced by summaries.")]
    total_chars: Annotated[int, Field(description="Total character count across matching blocks (originals and summaries).")]
    token_quality: Annotated[str, Field(description="Always unknown; character counts are never converted into token estimates.")]


class SharedCatalogOutput(TypedDict, total=False):
    __pydantic_config__ = _ALLOW_EXTRA
    scope: Annotated[str, Field(description="Selected memory snapshot pool: public, parent, or local.")]
    tree: Annotated[dict[str, Any], Field(description="Directory tree of sanitized cross-project snapshots (empty children list when absent).")]
