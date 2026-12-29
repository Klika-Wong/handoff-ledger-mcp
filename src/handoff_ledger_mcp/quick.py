"""One goal in, or a verified next step out. No host launches."""
from __future__ import annotations

import json
import locale
import sys

from . import team
from .resume import resume


def chinese():
    if sys.platform == "win32":
        # Python's C locale can disagree with the Windows display language.
        import ctypes
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        if lang_id:
            return lang_id & 0x3ff == 0x04
    lang = (locale.getlocale()[0] or "").lower()
    return lang.startswith(("zh", "chinese"))


def short(value, size=150):
    text = " ".join(str(value or "").split())
    return text[:size - 1] + "…" if len(text) > size else text


def read_prompt(kind, key):
    """Only a read request. Never put a worker's proposed command in the clipboard."""
    name, arg = ("team_read", "run_id") if kind == "team" else ("task_resume", "task_id")
    return name + "(" + arg + "=" + json.dumps(key, ensure_ascii=True) + ")"


def team_card(ex, ident):
    run = team.read(ex, ident)
    group, budget = run["board"], run["budget"]
    phase = group["phase"]
    waiting = run["pending"] if budget["state"] == "active" else []
    return dict(kind="team", id=ident, title=short(group["goal"]), state=phase,
                revision=group["revision"], pending=waiting, manual=run["manual"],
                budget={k: budget.get(k) for k in (
                    "state", "used", "calls", "token_limit", "token_spent", "token_reserved")},
                turns=[{k: item[k] for k in ("actor", "phase", "status")}
                       for item in run["turns"][-6:]],
                prompt=read_prompt("team", ident))


def guide(ex, goal, topic, models):
    zh = chinese()

    def tr(en, cn):
        return cn if zh else en

    if goal is not None and topic is not None:
        raise ValueError("choose a new goal or --topic, not both")
    lines = []
    if goal is not None:
        if not goal.strip():
            raise ValueError("enter a non-empty goal")
        ident = team.create(ex, goal.strip(), 12, 300000, models, manual=True)
        lines.append(tr("Manual team created. No model started.", "已创建手动协作，未启动模型。"))
    elif topic is None:
        groups = team.recent(ex)
        ident = groups[0]["id"] if groups else None
        handoffs = ex.list_handoffs(limit=1)
        if handoffs:
            topic = handoffs[0]["task_id"]
        else:
            tasks = ex.list_tasks(limit=1)
            topic = tasks[0]["id"] if tasks else None
    else:
        ident = None

    if topic is not None:
        item = resume(ex, topic)
        title = item.get("title") or item["progress"].get("goal") or item.get("summary") or topic
        lines.append(f'{short(title)}  ·  {item["state"]}  ·  r{item["revision"]}')
        if item["warnings"]:
            lines.append(tr("Check first", "先核对") + "  " + ", ".join(item["warnings"]))
        if item.get("question"):
            lines.append(tr("Question", "待确认") + "  " + short(item["question"]))
        if (item.get("next") and not item["warnings"] and not item.get("question")
                and item["state"] == "handoff" and item["recommended_action"] == "continue"):
            lines.append(tr("Suggested next step", "交接建议") + "  " + short(item["next"]))
        else:
            lines.append(short(item["next_action"], 320))
        lines.append(read_prompt("task", topic))

    if ident:
        card = team_card(ex, ident)
        lines.append(f'{card["title"]}  ·  {card["state"]}  ·  r{card["revision"]}')
        if card["state"] == "peer_reviewed":
            lines.append(tr("Peer review only. Operator review is separate.", "同伴已复核，仍需操作者验收。"))
        elif card["state"] == "needs_operator":
            lines.append(tr("Waiting for the operator.", "等待操作者处理。"))
        elif card["budget"]["state"] != "active":
            lines.append(tr("Run status", "运行状态") + "  " + card["budget"]["state"])
        elif card["pending"] and card["manual"]:
            lines.append(tr("Open the bound MCP client", "在已接入的客户端中读取") +
                         "  " + ", ".join(card["pending"]))
        lines.append(card["prompt"])
    if not lines:
        lines.append(tr('Get a text answer using signed-in clients (uses quota)',
                        '用已登录客户端直接作答（消耗模型额度）'))
        lines.append(tr('hl run "Draft a weekend camping checklist"', 'hl run "列一份周末露营清单"'))
        lines.append(tr('Start a manual team with one goal', '输入一句目标，开始手动协作'))
        lines.append(tr('hl go "Review the changes and plan tests"', 'hl go "检查本次改动，给出测试计划"'))
        lines.append(tr("Try the sample first", "先看示例") + "  hl board --demo")
    else:
        lines.append(tr("Live board", "查看进度") + "  hl board")
    return "\n".join(lines)
