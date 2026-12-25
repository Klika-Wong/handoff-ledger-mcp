"""Offline example: shared task-level token budget and per-peer usage report.

Uses synthetic usage events (provider-reported counters with cached tokens,
missing metrics, duplicate replies, concurrent dispatches approaching one
shared limit, operator-only top-up, and an uncertain timeout). No live model
calls or credentials are used.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import time

from handoff_ledger_mcp import Exchange, schedules, token_budget
from handoff_ledger_mcp.token_budget import ReplyWithUsage


def main() -> dict:
    with tempfile.TemporaryDirectory(prefix="hl-token-budget-demo-") as tmp:
        ex = Exchange(Path(tmp).resolve())
        plan = {
            "calls": 6,
            "chars": 200000,
            "parallel": 2,
            "ttl": 300,
            "tokens": 590,
            "token_output_reserve": 220,
            "routes": [
                {
                    "topic": "checkout",
                    "host": "codex",
                    "model": "gpt-sim",
                    "brief": "check subtotal",
                    "context": "head",
                    "limit": 3,
                    "follow_up": False,
                },
                {
                    "topic": "audit",
                    "host": "antigravity",
                    "model": "gemini-sim",
                    "brief": "check totals",
                    "context": "head",
                    "limit": 3,
                    "follow_up": False,
                },
            ],
        }
        approval = schedules.authorize(ex, plan)

        # Step 1: Single dispatch with provider-reported usage including cached input tokens.
        ex.task_handoff("checkout", "item_count=12 unit_price=19", 0, "tester", [])

        def round_one(packet):
            return ReplyWithUsage(
                summary="subtotal=228",
                usage={
                    "input_tokens": 220,
                    "cached_input_tokens": 100,
                    "output_tokens": 90,
                },
            )

        after_round_one = schedules.supervise(ex, plan, approval, idle=1, factory=lambda *_: round_one)

        # Duplicate reply reconciliation for the same dispatch must be a no-op.
        duplicate_applied = token_budget.reconcile_dispatch(
            ex,
            approval,
            "checkout",
            "codex",
            1,
            reply_text="subtotal=228",
            raw_usage={"input_tokens": 220, "cached_input_tokens": 100, "output_tokens": 90},
        )

        # Step 2: Two concurrent dispatches approach the remaining 280-token allowance.
        # Each reservation is ~265 tokens, so only one can proceed; the second pauses the plan.
        ex.task_handoff("checkout", "apply shipping=15", 2, "tester", [])
        ex.task_handoff("audit", "verify shipping rules", 0, "tester", [])

        invoked = []
        lock = threading.Lock()

        def round_two(packet):
            with lock:
                invoked.append((packet["task_id"], packet["agent"]))
            time.sleep(0.15)
            # Missing provider metrics: ledger records local estimate separately and keeps provider=null.
            return ReplyWithUsage(summary=f"reviewed {packet['task_id']}", usage=None)

        paused_state = schedules.supervise(ex, plan, approval, idle=1, factory=lambda *_: round_two)

        # Step 3: Operator inspects pause_reason, increases token allowance, and resumes.
        schedules.increase_tokens(ex, approval, 900)
        schedules.control(ex, approval, "resume")

        def round_three(packet):
            return ReplyWithUsage(
                summary=f"completed {packet['task_id']}",
                usage={"input_tokens": 140, "cache_read_tokens": 40, "output_tokens": 60},
            )

        resumed_state = schedules.supervise(ex, plan, approval, idle=1, factory=lambda *_: round_three)

        # Step 4: An uncertain outcome (timeout) must keep its reserved tokens charged.
        before_timeout = schedules.control(ex, approval)
        latest_rev = ex.task_handoff("audit")["revision"]
        ex.task_handoff("audit", "trigger timeout check", latest_rev, "tester", [])

        def timeout_responder(_packet):
            raise TimeoutError("simulated host timeout")

        after_timeout = schedules.supervise(ex, plan, approval, idle=1, factory=lambda *_: timeout_responder)

        usage_report = token_budget.report(ex, approval=approval)
        return {
            "round_one_remaining_tokens": after_round_one["token_remaining"],
            "duplicate_reply_applied": duplicate_applied,
            "concurrent_step": {
                "invoked_hosts": invoked,
                "state": paused_state["state"],
                "pause_reason": paused_state["pause_reason"],
                "remaining_tokens": paused_state["token_remaining"],
            },
            "after_operator_top_up": {
                "state": resumed_state["state"],
                "token_limit": resumed_state["token_limit"],
                "token_spent": resumed_state["token_spent"],
                "token_remaining": resumed_state["token_remaining"],
            },
            "uncertain_outcome": {
                "remaining_before_timeout": before_timeout["token_remaining"],
                "remaining_after_timeout": after_timeout["token_remaining"],
                "uncertain_jobs": after_timeout["jobs"].get("uncertain", 0),
                "budget_not_restored": after_timeout["token_remaining"] < before_timeout["token_remaining"],
            },
            "usage_report": usage_report,
        }


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2))
