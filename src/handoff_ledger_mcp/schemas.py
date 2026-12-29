"""Typed output schemas for MCP tool responses.

All schemas inherit from ``_ToolOutput(BaseModel)`` with ``extra="allow"`` and
``exclude_unset=True`` on dump so both mcp 1.x (FastMCP) and mcp 2.x (MCPServer)
publish complete, documented JSON ``outputSchema`` definitions while preserving
every runtime key without injecting ``None`` for omitted optional fields.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _ToolOutput(BaseModel):
    model_config = ConfigDict(extra="allow", defer_build=True)

    def model_dump(self, *args: Any, exclude_unset: bool = True, **kwargs: Any) -> dict[str, Any]:
        return super().model_dump(*args, exclude_unset=exclude_unset, **kwargs)


class HandoffStatusOutput(_ToolOutput):
    project: str | None = Field(default=None, description="Resolved local repository root bound to this server.")
    agent: str | None = Field(default=None, description="Configured --agent name, or null when anonymous.")
    identity: str | None = Field(default=None, description="Effective bound actor identity (agent or agent:instance).")
    instance: str | None = Field(default=None, description="Optional worker instance suffix from --instance.")
    private_scope: str | None = Field(default=None, description="Private note scope: persistent or connection.")
    context_scope: str | None = Field(default=None, description="Context archive scope: project or connection.")
    archive_task: str | None = Field(default=None, description="Locked task_id from --archive-task, if set.")
    archive_policy: str | None = Field(default=None, description="Archive scoping policy: bound, task_required, or legacy_project.")
    handoffs: list[dict[str, Any]] | None = Field(default=None, description="Active handoff topics with latest revision and summary preview.")
    tasks: list[dict[str, Any]] | None = Field(default=None, description="Formal strict-mode tasks with ID, state, title, and worker.")
    directions: list[dict[str, Any]] | None = Field(default=None, description="Directed Quick topics with operator scope and revision.")
    modes: dict[str, str] | None = Field(default=None, description="Summary of default zero-friction vs opt-in strict workflows.")
    peers: dict[str, Any] | None = Field(default=None, description="Active peer listener presence summary (online, recent, subscriptions).")
    teams: list[dict[str, Any]] | None = Field(default=None, description="Recent multi-peer team runs recorded in this repository.")
    acceptance: str | None = Field(default=None, description="Authority boundary (controller_only: only the human accepts work).")
    team_peer: str | None = Field(default=None, description="Roster peer alias when bound via --team-peer.")


class TeamReadOutput(_ToolOutput):
    run: str | None = Field(default=None, description="Team run identifier.")
    board: dict[str, Any] | None = Field(default=None, description="Current team board state (revision, phase, tasks, work, roster).")
    manual: bool | None = Field(default=None, description="True when peers submit turns manually via team_submit.")
    budget: dict[str, Any] | None = Field(default=None, description="Shared turn budget state (state, used, limit).")
    turns: list[dict[str, Any]] | None = Field(default=None, description="Turn history ordered by revision and actor.")
    pending: list[str] | None = Field(default=None, description="Peer IDs still expected to submit in the current round.")
    acceptance: str | None = Field(default=None, description="Boundary notice (peer review only; never operator acceptance).")
    independent_verification: dict[str, Any] | None = Field(default=None, description="Latest independent verification status per task artifact.")
    turn_timeout_seconds: int | None = Field(default=None, description="Per-turn timeout in seconds on roster runs.")
    blocked: list[str] | None = Field(default=None, description="Roster peers currently in running or uncertain status.")
    interrupted_answers: dict[str, Any] | None = Field(default=None, description="Partial uncompleted answers when phase is needs_operator.")
    past_answers: dict[str, Any] | None = Field(default=None, description="Published peer answers for the requested historical revision.")
    turn: dict[str, Any] | None = Field(default=None, description="Prompt packet for the bound actor when its manual turn is active.")
    format: str | None = Field(default=None, description="Human-readable JSON format specification for the answer argument in team_submit.")


class TeamVerificationReceipt(_ToolOutput):
    id: str | None = Field(default=None, description="Verification receipt identifier.")
    seq: int | None = Field(default=None, description="Monotone receipt sequence; pass the last seq as before to paginate.")
    run: str | None = Field(default=None, description="Team run identifier.")
    task: str | None = Field(default=None, description="Task artifact key verified by this receipt.")
    status: str | None = Field(default=None, description="Effective verification status: verified, failed, or not_run.")
    stale: bool | None = Field(default=None, description="True if the current artifact digest no longer matches the verified snapshot.")
    effective_reason: str | None = Field(default=None, description="Effective reason for status (e.g. artifact_changed, revoked, cancelled, deadline_expired).")
    operator_acceptance: str | None = Field(default=None, description="Always not_granted; verification never grants operator acceptance.")
    isolation: str | None = Field(default=None, description="Runner isolation disclosure (separate_process_not_os_sandbox).")


class TeamSubmitOutput(_ToolOutput):
    published: bool | None = Field(default=None, description="True if this turn completed and published the current round.")
    revision: int | None = Field(default=None, description="Board revision after recording the turn.")
    phase: str | None = Field(default=None, description="Team workflow phase after recording the turn.")


class _SyncOutput(_ToolOutput):
    sync: str | None = Field(default=None, description="full, delta or unchanged when previous is supplied.")
    sync_receipt: dict[str, str] | None = Field(default=None, description="Pass as previous on the next matching read.")
    removed: list[str] | None = Field(default=None, description="Drop these fields before merging a delta.")


class ProjectBriefOutput(_SyncOutput):
    schema_version: int | None = Field(default=None, alias="schema", description="Brief payload schema version.")
    project: str | None = Field(default=None, description="Resolved local repository root path.")
    source: str | None = Field(default=None, description="Brief source filename (PROJECT_CONTEXT.md).")
    available: bool | None = Field(default=None, description="True when PROJECT_CONTEXT.md exists and was read cleanly.")
    summary: str | None = Field(default=None, description="Opening summary text (up to 4000 chars), or null if absent.")
    sha256: str | None = Field(default=None, description="SHA-256 hex digest of PROJECT_CONTEXT.md, or null if absent.")
    bytes: int | None = Field(default=None, description="Byte size of PROJECT_CONTEXT.md, or null if absent.")
    token_count: int | None = Field(default=None, description="Always null; token counts are never guessed.")
    automatic_injection: bool | None = Field(default=None, description="Always false; context reads are explicit.")
    memory_body_budget: int | None = Field(default=None, description="Character budget applied to recalled memory bodies.")
    pinned_memory: list[dict[str, Any]] | None = Field(default=None, description="Confirmed pinned project memory entries.")
    decisions: list[dict[str, Any]] | None = Field(default=None, description="Confirmed active decisions and agreements within budget.")
    decisions_omitted: int | None = Field(default=None, description="Number of active decisions omitted by budget; page via memory_search(decisions_only=true).")
    related_memory: list[dict[str, Any]] | None = Field(default=None, description="Top active memory entries relevant to question.")
    active_handoffs: list[dict[str, Any]] | None = Field(default=None, description="Up to 10 most recently updated handoff topics.")


class TaskRecordOutput(_ToolOutput):
    id: str | None = Field(default=None, description="Unique 32-hex formal task ID.")
    state: str | None = Field(default=None, description="Task lifecycle state: draft, queued, running, review, blocked, accepted, or cancelled.")
    body: dict[str, Any] | None = Field(default=None, description="Task specification containing project, title, goal, files, acceptance, and baseline manifest.")
    worker: str | None = Field(default=None, description="Identity of the worker that claimed the task, or null.")
    result: dict[str, Any] | None = Field(default=None, description="Submission summary and SHA-256 file manifest after task_submit, or null.")
    review: dict[str, Any] | None = Field(default=None, description="Operator review verdict and independent evidence after hl review, or null.")


class TaskClaimOutput(TaskRecordOutput):
    claim: str | None = Field(default=None, description="One-time private claim credential; keep secret and pass only to task_submit.")


class TaskHandoffOutput(_ToolOutput):
    task_id: str | None = Field(default=None, description="Handoff topic ID or formal task ID.")
    mode: str | None = Field(default=None, description="Workflow mode: quick (ad-hoc or directed topic) or strict (formal task).")
    revision: int | None = Field(default=None, description="Current optimistic-lock revision number (0 before first checkpoint).")
    author: str | None = Field(default=None, description="Actor identity that saved this revision.")
    summary: str | None = Field(default=None, description="Full handoff summary text, or null before first save.")
    progress: dict[str, Any] | None = Field(default=None, description="Structured fields: goal, done, decisions, attempts, pending, next, question.")
    checks: list[dict[str, Any]] | None = Field(default=None, description="Agent-reported command checks with command, exit_code, status, and result.")
    receipt: dict[str, Any] | None = Field(default=None, description="Live SHA-256 verification receipt (verified, coverage, changed, missing, skipped_reasons, truncated, fingerprint).")
    recommended_action: str | None = Field(default=None, description="Recommended next step (e.g. continue, recheck, ask_human) based on receipt and questions.")
    recheck_reasons: list[str] | None = Field(default=None, description="Reasons reported checks must be re-verified before relying on them.")
    check_freshness: str | None = Field(default=None, description="Freshness of reported checks relative to current files.")
    check_source: str | None = Field(default=None, description="Provenance of checks (self_reported_at_save, or null when no checks were recorded).")
    saved_at: str | None = Field(default=None, description="UTC ISO-8601 timestamp when this revision was saved.")
    direction: dict[str, Any] | None = Field(default=None, description="Operator direction (scope, acceptance, revision, pending proposal) for directed topics.")
    revisions: list[dict[str, Any]] | None = Field(default=None, description="Up to 50 recent revision previews returned when history=true.")


class TaskResumeOutput(_SyncOutput):
    summary_truncated: bool | None = Field(default=None, description="True when an excerpt replaces the complete summary. Repeat with adaptive=false for the full text.")
    full_summary: str | None = Field(default=None, description="Exact tool request to read the complete summary.")
    summary_original_chars: int | None = Field(default=None, description="Character count before adaptive selection.")
    task_id: str | None = Field(default=None, description="Resumed handoff topic or formal task ID.")
    mode: str | None = Field(default=None, description="Workflow mode: quick or strict.")
    state: str | None = Field(default=None, description="Formal task state, or handoff for Quick topics.")
    revision: int | None = Field(default=None, description="Latest handoff revision number.")
    author: str | None = Field(default=None, description="Author of the latest handoff revision.")
    summary: str | None = Field(default=None, description="Full latest handoff summary text.")
    progress: dict[str, Any] | None = Field(default=None, description="Structured progress fields from the latest handoff.")
    receipt: dict[str, Any] | None = Field(default=None, description="Live SHA-256 file receipt verified against current workspace files.")
    recommended_action: str | None = Field(default=None, description="Action hint from receipt freshness and open questions.")
    next_action: str | None = Field(default=None, description="Concrete next-step guidance incorporating active warnings and workflow state.")
    warnings: list[str] | None = Field(default=None, description="Active risk flags such as handoff_files_changed, evidence_recheck_required, direction_pending, or stalled_handoff_loop.")
    stall_count: int | None = Field(default=None, description="Consecutive unchanged failing handoff revisions at the tail of history (0 when progressing or checks pass).")
    check_freshness: str | None = Field(default=None, description="Freshness of reported checks relative to current workspace.")
    check_source: str | None = Field(default=None, description="Provenance of reported checks (self_reported_at_save, or null when none recorded).")
    check_counts: dict[str, int] | None = Field(default=None, description="Counts of passed, failed, and not_run checks.")
    recheck_reasons: list[str] | None = Field(default=None, description="Reasons checks cannot be trusted without re-running.")
    direction: dict[str, Any] | None = Field(default=None, description="Operator direction scope and revision for directed topics.")
    evidence: list[dict[str, Any]] | None = Field(default=None, description="Currently valid peer-shared findings (verification_status=agent_claim).")
    evidence_recheck: list[dict[str, Any]] | None = Field(default=None, description="Stale shared findings whose source or scope changed and must be rechecked.")
    memory_body_budget: int | None = Field(default=None, description="Character budget applied to recalled memory bodies.")
    pinned_memory: list[dict[str, Any]] | None = Field(default=None, description="Confirmed pinned memory entries.")
    decisions: list[dict[str, Any]] | None = Field(default=None, description="Confirmed active decisions and agreements.")
    decisions_omitted: int | None = Field(default=None, description="Count of active decisions omitted by budget.")
    related_memory: list[dict[str, Any]] | None = Field(default=None, description="Active memory entries relevant to this task.")
    changes: dict[str, Any] | None = Field(default=None, description="Incremental handoff changes since since_revision with next_revision and has_more.")
    task_memory: dict[str, Any] | None = Field(default=None, description="Incremental task-scoped memory events after after_seq with next_seq and has_more.")
    team_provenance: dict[str, Any] | None = Field(default=None, description="Live provenance and independent verification receipt status when drafted from a peer-reviewed team run.")


class ContextPlanOutput(_ToolOutput):
    schema_version: int | None = Field(default=None, alias="schema", description="Context route planner schema version.")
    project: str | None = Field(default=None, description="Resolved repository root path.")
    task_id: str | None = Field(default=None, description="Planned formal task or directed topic ID.")
    available: bool | None = Field(default=None, description="True when PROJECT_CONTEXT.md exists and was parsed cleanly.")
    brief_sha256: str | None = Field(default=None, description="SHA-256 hex digest of PROJECT_CONTEXT.md; pass unchanged to context_read or context_window.")
    summary: str | None = Field(default=None, description="Opening summary from PROJECT_CONTEXT.md.")
    routes: list[dict[str, Any]] | None = Field(default=None, description="Matched route sections with tags, matched_tags, and verified paths.")
    sources: list[dict[str, Any]] | None = Field(default=None, description="Verified candidate files with path, sha256, and bytes (never file bodies).")
    unavailable: list[dict[str, Any]] | None = Field(default=None, description="Skipped pointers with sanitized reasons (missing, symlink, oversized, etc.).")
    evidence: list[dict[str, Any]] | None = Field(default=None, description="Valid peer-shared findings (verification_status=agent_claim) matching current hashes.")
    evidence_recheck: list[dict[str, Any]] | None = Field(default=None, description="Stale shared findings flagged for recheck with recheck_reason.")
    loaded: list[dict[str, Any]] | None = Field(default=None, description="Up to 20 most recent context_reads audit records for this task.")
    loaded_total: int | None = Field(default=None, description="Total audited context reads recorded for this task.")
    loaded_limit: int | None = Field(default=None, description="Maximum rows returned in loaded (20).")
    token_count: int | None = Field(default=None, description="Always null; token counts are never guessed.")


class ContextReadOutput(_ToolOutput):
    task_id: str | None = Field(default=None, description="Formal task or directed topic ID.")
    read_id: str | None = Field(default=None, description="Unique 32-hex audit receipt ID (shareable via context_share for nonempty bound context_window reads).")
    source: str | None = Field(default=None, description="Project-relative path of the source file.")
    sha256: str | None = Field(default=None, description="Verified SHA-256 hex digest of the full source file.")
    brief_sha256: str | None = Field(default=None, description="Verified SHA-256 hex digest of PROJECT_CONTEXT.md.")
    text: str | None = Field(default=None, description="Delivered file text or window excerpt (omitted when unchanged=true).")
    bytes: int | None = Field(default=None, description="UTF-8 bytes delivered in text (0 when unchanged=true).")
    source_bytes: int | None = Field(default=None, description="Total byte size of the source file.")
    excerpt_bytes: int | None = Field(default=None, description="UTF-8 byte size of the matched excerpt or full file.")
    excerpt_sha256: str | None = Field(default=None, description="Scope-bound SHA-256 digest of this excerpt; pass as held_excerpt_sha256 on repeat reads if you still hold it.")
    unchanged: bool | None = Field(default=None, description="True when held_excerpt_sha256 matched and text was omitted to avoid resending.")
    full_excerpt_delivered: bool | None = Field(default=None, description="True when the full requested text was included in this response.")
    returned_bytes: int | None = Field(default=None, description="Serialized UTF-8 byte size of this response payload.")


class ContextWindowOutput(ContextReadOutput):
    found: bool | None = Field(default=None, description="True when query matched or the requested range had content.")
    start: int | None = Field(default=None, description="Zero-based start character offset of the excerpt.")
    end: int | None = Field(default=None, description="Zero-based exclusive end character offset of the excerpt.")
    line: int | None = Field(default=None, description="One-based start line number of the excerpt.")
    last_line: int | None = Field(default=None, description="One-based end line number of the excerpt.")
    next: int | None = Field(default=None, description="Next sequential cursor offset, or null at end of file.")
    next_match: int | None = Field(default=None, description="Next match cursor offset for query, or null.")


class ContextShareOutput(_ToolOutput):
    read_id: str | None = Field(default=None, description="Primary window receipt ID updated.")
    shared: bool | None = Field(default=None, description="True when a finding was published; false when retracted with empty finding.")
    supporting_read_ids: list[str] | None = Field(default=None, description="Additional verified window receipt IDs bound to this finding (0 to 3).")
    verification_status: str | None = Field(default=None, description="Always agent_claim; shared findings never grant approval or independent verification.")


class MemorySearchOutput(_ToolOutput):
    entries: list[dict[str, Any]] | None = Field(default=None, description="Matching memory records (id, kind, stage, title, body, scope, seq, fact_time).")
    items: list[dict[str, Any]] | None = Field(default=None, description="Alias of entries for client compatibility.")
    total: int | None = Field(default=None, description="Total matching records before limit slicing.")
    stage: str | None = Field(default=None, description="Applied stage filter, or null when searching all stages.")
    counts: dict[str, int] | None = Field(default=None, description="Total entries grouped by stage.")
    q: str | None = Field(default=None, description="Evaluated search query string.")
    limit: int | None = Field(default=None, description="Maximum entries returned.")
    fts5: bool | None = Field(default=None, description="True when SQLite FTS5 full-text search index was used.")
    next_offset: int | None = Field(default=None, description="Next offset for decisions_only pagination, or null if exhausted.")
    reference_now: str | None = Field(default=None, description="UTC ISO-8601 timestamp when the index snapshot was built.")


class PrivateNoteOutput(_ToolOutput):
    event_id: str | None = Field(default=None, description="Unique append-only event ID.")
    seq: int | None = Field(default=None, description="Monotone event sequence number in this memory store.")
    ts: str | None = Field(default=None, description="UTC ISO-8601 event timestamp.")
    entry_id: str | None = Field(default=None, description="Created memory entry ID.")
    type: str | None = Field(default=None, description="Event type (propose).")
    kind: str | None = Field(default=None, description="Memory category: fact, decision, agreement, lesson, risk, or preference.")
    actor: str | None = Field(default=None, description="Recorded author identity.")
    scope: str | None = Field(default=None, description="Memory partition: project, task-scoped, or private.")
    fact_time: str | None = Field(default=None, description="Recorded fact validity timestamp or unknown.")
    payload: dict[str, Any] | None = Field(default=None, description="Stored title, body, and optional scope/identifiers payload.")


class MemoryProposeOutput(PrivateNoteOutput):
    duplicates: list[str] | None = Field(default=None, description="Existing entry IDs with matching body and kind.")
    possible_conflicts: list[str] | None = Field(default=None, description="Existing entry IDs with similar topic but different body.")


class MemoryFeedOutput(_ToolOutput):
    reader_id: str | None = Field(default=None, description="Resolved scoped cursor identifier.")
    events: list[dict[str, Any]] | None = Field(default=None, description="Append-only memory events with seq > previous_cursor (includes proposals and approvals).")
    items: list[dict[str, Any]] | None = Field(default=None, description="Alias of events.")
    count: int | None = Field(default=None, description="Number of events returned in this batch.")
    cursor: int | None = Field(default=None, description="Persisted cursor sequence number after this call.")
    next_cursor: int | None = Field(default=None, description="Last returned event seq; pass as ack_seq with advance=false to acknowledge a previewed batch.")
    previous_cursor: int | None = Field(default=None, description="Cursor sequence before this call (or after applying ack_seq).")
    latest_seq: int | None = Field(default=None, description="Highest event sequence number in this scope.")
    advanced: bool | None = Field(default=None, description="True if advance=true persisted an updated cursor.")
    acknowledged: int | None = Field(default=None, description="Value acknowledged via ack_seq, or null.")


class ContextCaptureOutput(_ToolOutput):
    id: str | None = Field(default=None, description="Newly generated 32-hex tier-0 archive block ID.")
    tier: int | None = Field(default=None, description="Archive tier (always 0 for captured originals).")
    task_id: str | None = Field(default=None, description="Bound task scope, or null when unscoped.")
    session_id: str | None = Field(default=None, description="Bound session scope, or null when unscoped.")


class ContextCompressOutput(_ToolOutput):
    id: str | None = Field(default=None, description="Newly generated 32-hex summary block ID.")
    tier: int | None = Field(default=None, description="Summary tier (1, 2, or 3; source tier + 1).")
    source_ids: list[str] | None = Field(default=None, description="Preserved lower-tier source block IDs linked to this summary.")
    task_id: str | None = Field(default=None, description="Scope task_id inherited and verified from source blocks.")
    session_id: str | None = Field(default=None, description="Scope session_id inherited and verified from source blocks.")


class ContextBlockOutput(_ToolOutput):
    id: str | None = Field(default=None, description="32-hex archive block ID.")
    tier: int | None = Field(default=None, description="Hierarchy tier: 0 for original captures, 1 to 3 for summaries.")
    content: str | None = Field(default=None, description="Stored original text or summary body.")
    source_ids: list[str] | None = Field(default=None, description="Direct lower-tier source block IDs (empty list for tier 0).")
    task_id: str | None = Field(default=None, description="Task scope bound to this block, or null.")
    session_id: str | None = Field(default=None, description="Session scope bound to this block, or null.")


class ContextExpandOutput(ContextBlockOutput):
    sources: list[dict[str, Any]] | None = Field(default=None, description="Nested expanded source block trees when recursive=true (up to 100 blocks total).")


class ContextStatusOutput(_ToolOutput):
    project: str | None = Field(default=None, description="Resolved archive storage directory path.")
    task_id: str | None = Field(default=None, description="Applied task scope filter, or null.")
    session_id: str | None = Field(default=None, description="Applied session scope filter, or null.")
    tier_counts: dict[int, int] | None = Field(default=None, description="Archived block counts keyed by tier (0, 1, 2, 3).")
    total_blocks: int | None = Field(default=None, description="Total archived blocks matching the scope filter.")
    sources: list[str] | None = Field(default=None, description="Sorted unique source block IDs referenced by summaries.")
    total_chars: int | None = Field(default=None, description="Total character count across matching blocks (originals and summaries).")
    token_quality: str | None = Field(default=None, description="Always unknown; character counts are never converted into token estimates.")


class SharedCatalogOutput(_ToolOutput):
    scope: str | None = Field(default=None, description="Selected memory snapshot pool: public, parent, or local.")
    tree: dict[str, Any] | None = Field(default=None, description="Directory tree of sanitized cross-project snapshots (empty children list when absent).")
