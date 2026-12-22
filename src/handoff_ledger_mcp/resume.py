"""Read-only cross-agent progress from public ledger records. No native chat access."""

from .evidence import verify_manifest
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
    if not formal and not note["revision"]:
        raise ConnectorError("unknown task or handoff topic")
    task = exchange.get(task_id) if formal else {}
    state = task.get("state", "handoff")
    receipt = note["receipt"]
    result = dict(
        task_id=task_id,
        mode=note["mode"],
        state=state,
        revision=note["revision"],
        author=note["author"],
        receipt=receipt,
        next_action=_NEXT[state],
        warnings=[],
    )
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
        if state in ("queued", "running", "review", "blocked"):
            result["evidence"] = exchange.context_plan(task_id)["evidence"]
    # Keep handoff text, submission and independent review separate. A successful
    # check of recorded files never upgrades a task or certifies test results.
    for name, value in (
        ("summary", note["summary"]),
        ("submission", (task.get("result") or {}).get("summary")),
        ("independent_evidence", (task.get("review") or {}).get("independent_evidence")),
    ):
        if value:
            result[name] = value[:600]
            if len(value) > 600:
                result[name + "_truncated"] = True
                result[name + "_tool"] = "task_handoff" if name == "summary" else "task_get"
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
    if result["warnings"]:
        result["next_action"] = (
            "Check warnings and original records first. " + result["next_action"]
        )
    return result
