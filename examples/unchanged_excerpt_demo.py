"""Offline example: avoid resending unchanged source excerpts on context_window.

Run from the repository root:
    python examples/unchanged_excerpt_demo.py

Measures compact JSON ledger return values and full excerpts delivered per step.
Rejected Python calls return no payload (0 bytes); exception text and MCP framing
are not measured. Client-side file reads, workspace setup and edits are excluded.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile

from handoff_ledger_mcp.context_routes import ContextRouteError
from handoff_ledger_mcp.exchange import Exchange


def _measure_step(name: str, result: dict) -> dict:
    return {
        "step": name,
        "rejected": False,
        "unchanged": result["unchanged"],
        "full_excerpt_delivered": result["full_excerpt_delivered"],
        "text_bytes": result["bytes"],
        "excerpt_bytes": result["excerpt_bytes"],
        "returned_bytes": result["returned_bytes"],
    }


def _rejected_step(name: str) -> dict:
    return {
        "step": name,
        "rejected": True,
        "unchanged": False,
        "full_excerpt_delivered": False,
        "text_bytes": 0,
        "excerpt_bytes": 0,
        "returned_bytes": 0,
    }


def run_demo() -> dict:
    with tempfile.TemporaryDirectory(prefix="hl-unchanged-excerpt-") as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        source = root / "src" / "pricing.py"
        original_line = "TAX_RATE = 0.07  # standard rate\n"
        edited_line = "TAX_RATE = 0.09  # standard rate\n"
        assert len(original_line) == len(edited_line)

        padding = "\n".join(f"# rule {i:03d}: keep pricing deterministic and auditable" for i in range(1, 25))
        source.write_text(
            f"def compute_total(subtotal: float) -> float:\n    {original_line}\n{padding}\n",
            encoding="utf-8",
        )
        brief = root / "PROJECT_CONTEXT.md"
        brief.write_text(
            "# Pricing Service\n\nSynthetic project for unchanged excerpt demo.\n\n"
            "### match: pricing tax total\n- src/pricing.py\n",
            encoding="utf-8",
        )

        ex = Exchange(root)
        task_a = ex.enqueue(
            title="Audit pricing tax rate",
            goal="Inspect pricing tax calculation in src/pricing.py",
            files=["src/pricing.py"],
            acceptance=["Confirm tax rate and behavior"],
        )["id"]
        task_b = ex.enqueue(
            title="Second task on pricing",
            goal="Independently inspect pricing tax calculation in src/pricing.py",
            files=["src/pricing.py"],
            acceptance=["Confirm task isolation"],
        )["id"]

        plan_a = ex.context_plan(task_a)
        src_a = plan_a["sources"][0]
        steps: list[dict] = []

        # 1. Cold read: full excerpt delivered.
        r1 = ex.context_read(
            task_a,
            src_a["path"],
            src_a["sha256"],
            plan_a["brief_sha256"],
            window_options=dict(cursor=0, size=900),
            reader="agent:demo",
        )
        assert r1["full_excerpt_delivered"] and "TAX_RATE = 0.07" in r1["text"]
        steps.append(_measure_step("1_initial_window_read", r1))
        held = r1["excerpt_sha256"]

        # 2. Repeat same window with held digest: compact unchanged receipt, body omitted.
        r2 = ex.context_read(
            task_a,
            src_a["path"],
            src_a["sha256"],
            plan_a["brief_sha256"],
            window_options=dict(cursor=0, size=900),
            reader="agent:demo",
            held_excerpt_sha256=held,
        )
        assert r2["unchanged"] and "text" not in r2
        assert r2["returned_bytes"] < r1["returned_bytes"]
        steps.append(_measure_step("2_repeat_same_window_with_held_digest", r2))

        # 3. Different range with old digest: delivers full excerpt for the new range.
        r3 = ex.context_read(
            task_a,
            src_a["path"],
            src_a["sha256"],
            plan_a["brief_sha256"],
            window_options=dict(cursor=200, size=600),
            reader="agent:demo",
            held_excerpt_sha256=held,
        )
        assert r3["full_excerpt_delivered"] and r3["start"] == 200
        steps.append(_measure_step("3_different_range_same_file", r3))

        # 4. Client with no retained text omits held_excerpt_sha256: full excerpt delivered.
        r4 = ex.context_read(
            task_a,
            src_a["path"],
            src_a["sha256"],
            plan_a["brief_sha256"],
            window_options=dict(cursor=0, size=900),
            reader="agent:demo",
        )
        assert r4["full_excerpt_delivered"] and r4["text"] == r1["text"]
        steps.append(_measure_step("4_client_without_retained_text", r4))

        # 5. Second task with task A's digest: cannot reuse across tasks, delivers full excerpt.
        plan_b = ex.context_plan(task_b)
        src_b = plan_b["sources"][0]
        r5 = ex.context_read(
            task_b,
            src_b["path"],
            src_b["sha256"],
            plan_b["brief_sha256"],
            window_options=dict(cursor=0, size=900),
            reader="agent:demo",
            held_excerpt_sha256=held,
        )
        assert r5["full_excerpt_delivered"] and r5["text"] == r1["text"]
        steps.append(_measure_step("5_second_task_isolated", r5))

        # 6. Same-length 1-line edit: stale source hash fails closed; fresh plan + old held digest delivers new body.
        source.write_text(
            f"def compute_total(subtotal: float) -> float:\n    {edited_line}\n{padding}\n",
            encoding="utf-8",
        )
        stale_rejected = False
        try:
            ex.context_read(
                task_a,
                src_a["path"],
                src_a["sha256"],
                plan_a["brief_sha256"],
                window_options=dict(cursor=0, size=900),
                reader="agent:demo",
                held_excerpt_sha256=held,
            )
        except ContextRouteError:
            stale_rejected = True
            steps.append(_rejected_step("6_stale_source_reference_rejected"))
        else:
            raise AssertionError("stale source reference was accepted")

        plan_a2 = ex.context_plan(task_a)
        src_a2 = plan_a2["sources"][0]
        r6 = ex.context_read(
            task_a,
            src_a2["path"],
            src_a2["sha256"],
            plan_a2["brief_sha256"],
            window_options=dict(cursor=0, size=900),
            reader="agent:demo",
            held_excerpt_sha256=held,
        )
        assert r6["full_excerpt_delivered"] and "TAX_RATE = 0.09" in r6["text"]
        steps.append(_measure_step("6_after_same_length_edit_refreshed_plan", r6))

        # 7. Revoked route: removing source from brief rejects even with valid held digest.
        brief.write_text("# Pricing Service\n\n### match: unrelated\n- README.md\n", encoding="utf-8")
        revoked_rejected = False
        try:
            ex.context_read(
                task_a,
                src_a2["path"],
                src_a2["sha256"],
                plan_a2["brief_sha256"],
                window_options=dict(cursor=0, size=900),
                reader="agent:demo",
                held_excerpt_sha256=r6["excerpt_sha256"],
            )
        except ContextRouteError:
            revoked_rejected = True
            steps.append(_rejected_step("7_revoked_route_rejected"))
        else:
            raise AssertionError("revoked route was accepted")

        return {
            "measurement": (
                "Compact UTF-8 JSON ledger return values only; rejected Python calls return "
                "0 payload bytes. Excludes exception text, MCP framing and client-side file reads."
            ),
            "steps": steps,
            "stale_hash_rejected": stale_rejected,
            "revoked_route_rejected": revoked_rejected,
            "total_returned_bytes": sum(s["returned_bytes"] for s in steps),
            "total_full_excerpts_delivered": sum(int(s["full_excerpt_delivered"]) for s in steps),
        }


if __name__ == "__main__":
    print(json.dumps(run_demo(), indent=2, ensure_ascii=False))
