"""Read-only cross-agent progress from public ledger records. No native chat access."""

from . import checkpoints
from .context_routes import ContextRouteError
from .evidence import verify_manifest
from .integrity import provenance
from .exchange import ConnectorError, Exchange

_NEXT = {
    "draft": "Wait for controller approval.",
    "queued": "Check the task and baseline before claiming.",
    "running": "Reconcile outstanding work with the current worker before retrying.",
    "review": "Wait for independent review. Submission is not acceptance.",
    "blocked": "Read the review and ask the controller about recovery.",
    "accepted": "Review complete. Confirm current files before relying on old results.",
    "cancelled": "Stopped. Do not resume execution.",
    "handoff": "Read the handoff and confirm the next step.",
}


def resume(exchange: Exchange, task_id: str) -> dict:
    note = exchange.task_handoff(task_id)
    formal = note["mode"] == "strict"
    if not formal and not note["revision"] and not note.get("direction"):
        raise ConnectorError("unknown task or handoff topic")
    task = exchange.get(task_id) if formal else {}
    state = task.get("state", "handoff")
    if formal and note["task_state"] != state:
        raise ConnectorError("task changed during resume; read the task again")
    receipt = note["receipt"]
    stalled = (
        exchange.handoff_stall_count(task_id, up_to=note["revision"])
        if note["revision"]
        else 0
    )
    result = dict(
        task_id=task_id,
        mode=note["mode"],
        state=state,
        revision=note["revision"],
        author=note["author"],
        receipt=receipt,
        progress=note["progress"],
        saved_at=note["saved_at"],
        recommended_action=note["recommended_action"],
        check_freshness=note["check_freshness"],
        check_source=note["check_source"],
        check_counts={status: sum(c["status"] == status for c in note["checks"])
                      for status in ("passed", "failed", "not_run")},
        recheck_reasons=note["recheck_reasons"] if note["revision"] else [],
        stall_count=stalled,
        next_action=_NEXT[state],
        warnings=[],
    )
    result.update(provenance(note))
    # Share the current operator record without clipping it to a preview or mixing
    # it with the worker's statements. Check commands stay in the full handoff.
    if "direction" in note:
        result["direction"] = note["direction"]
    for key in ("question", "next", "pending"):
        if note["progress"].get(key):
            result[key] = note["progress"][key]
    if not formal:
        if not note["revision"]:
            result["next_action"] = "Read the direction and capture the first checkpoint."
        elif result["recommended_action"] == "ask_human":
            result["next_action"] = "Ask the operator about the open question."
        elif result["recommended_action"] == "recheck":
            result["next_action"] = "Recheck the evidence in scope before relying on it."
        if note.get("direction", {}).get("pending"):
            result["warnings"].append("direction_pending")
            result["next_action"] += " Continue within the current scope only while the proposal is pending."
        if "direction" in note:
            try:
                plan = exchange.context_plan(task_id)
                if plan["available"] or plan["evidence"] or plan["evidence_recheck"]:
                    result["evidence"] = plan["evidence"]
                    result["evidence_recheck"] = plan["evidence_recheck"]
                    if result["evidence_recheck"]:
                        result["warnings"].append("evidence_recheck_required")
            except ContextRouteError:
                result["evidence"] = []
                result["evidence_recheck"] = []
                result["warnings"].append("context_unavailable")
    if formal:
        body = task["body"]
        result.update(
            title=body["title"],
            goal=body["goal"],
            acceptance=body["acceptance"],
            files=body["files"],
            worker=task.get("worker"),
            recoveries=len(body.get("recovery_history", [])),
        )
        if result["recoveries"]:
            result["warnings"].append("recovered_task_check_handoff_revision")
        if body.get("team_provenance"):
            from . import team
            prov = team.provenance_status(exchange, body["team_provenance"])
            if prov is not None:
                result["team_provenance"] = prov
                for warning in prov["warnings"]:
                    if warning not in result["warnings"]:
                        result["warnings"].append(warning)
        if state in ("queued", "running", "review", "blocked"):
            try:
                plan = exchange.context_plan(task_id)
                result["evidence"] = plan["evidence"]
                result["evidence_recheck"] = plan["evidence_recheck"]
            except ContextRouteError:
                result["evidence"] = []
                result["evidence_recheck"] = []
                result["warnings"].append("context_unavailable")
            if exchange.get(task_id) != task:
                raise ConnectorError("task changed during resume; read the task again")
            if result["evidence_recheck"]:
                result["warnings"].append("evidence_recheck_required")
    if formal and state in ("queued", "running") and result.get("question"):
        result["next_action"] = "Ask the operator about the open question before proceeding."
    # Keep handoff text, submission and independent review separate. A successful
    # check of recorded files never upgrades a task or certifies test results.
    for name, value in (
        ("summary", note["summary"]),
        ("submission", (task.get("result") or {}).get("summary")),
        ("independent_evidence", (task.get("review") or {}).get("independent_evidence")),
    ):
        if value:
            if name == "summary":
                result[name] = value
                if len(value) > 600:
                    result.update(summary_tool="task_handoff", summary_truncated=False)
                continue
            result[name] = value[:600]
            if len(value) > 600:
                result[name + "_truncated"] = True
                result[name + "_tool"] = "task_get"
    if task.get("result"):
        result["submission_matches"] = verify_manifest(
            exchange.project, task["result"]["manifest"]
        )["ok"]
        if not result["submission_matches"]:
            result["warnings"].append("submission_changed")
    if note["revision"] and not receipt["verified"]:
        result["warnings"].append(
            "handoff_files_changed"
            if receipt["changed"] or receipt["missing"]
            else "handoff_coverage_unverified"
        )
    if note["revision"] and any(c["status"] != "passed" for c in note["checks"]):
        result["warnings"].append("checks_incomplete_or_failed")
    if result["recheck_reasons"] and receipt["verified"]:
        result["warnings"].append("recheck_snapshot")
    if stalled >= checkpoints.STALL_WARNING_THRESHOLD:
        result["warnings"].append("stalled_handoff_loop")
        if state not in ("accepted", "cancelled"):
            result["next_action"] = (
                "Pause and ask the operator to re-scope before writing another handoff. "
                + result["next_action"]
            )
    if result["warnings"]:
        result["next_action"] = (
            "Check warnings and original records first. " + result["next_action"]
        )
    return result
