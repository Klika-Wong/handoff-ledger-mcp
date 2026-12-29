"""Project aggregates only. No prompts, response bodies or reader identifiers persist."""
import json


def count_read(db, tool, baseline, response):
    def size(payload):
        return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    before = size(baseline)
    after = before if response is baseline else size(response)
    db.execute("""CREATE TABLE IF NOT EXISTS context_cost(
        tool TEXT, mode TEXT, calls INTEGER, before_chars INTEGER, after_chars INTEGER,
        PRIMARY KEY(tool,mode))""")
    db.execute("""INSERT INTO context_cost VALUES (?,?,1,?,?)
        ON CONFLICT(tool,mode) DO UPDATE SET calls=calls+1,
        before_chars=before_chars+excluded.before_chars,
        after_chars=after_chars+excluded.after_chars""",
        (tool, response.get("sync","plain"), before, after))


def snapshot(db):
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    stats = dict(resumes=0, resume_chars=0, reads=0, repeated=0, delta=0, baseline=0, sent=0, hits=0,
                 searches=0, measured=None, estimated=None, reported_calls=0, settled=0)
    if "context_cost" in tables:
        for tool, mode, calls, before, after in db.execute(
                "SELECT tool,mode,calls,before_chars,after_chars FROM context_cost"):
            if tool == "task_resume":
                stats["resumes"] += calls
                stats["resume_chars"] += after
            stats["reads"] += calls
            stats["baseline"] += before
            stats["sent"] += after
            if mode == "unchanged":
                stats["repeated"] += calls
            if mode == "delta":
                stats["delta"] += calls
    if "memory_usage" in tables:
        stats["searches"], stats["hits"] = db.execute(
            "SELECT calls,hits FROM memory_usage WHERE tool='memory_search'").fetchone() or (0,0)
    if "token_usage" in tables:
        # Reuse reconciled charges, including the existing cached-input accounting.
        for source, count, total in db.execute("""SELECT reconciliation_source,count(*),sum(charged_tokens)
                FROM token_usage WHERE status='reconciled' GROUP BY reconciliation_source"""):
            stats["settled"] += count
            field = "measured" if source == "provider" else "estimated"
            if field == "measured":
                stats["reported_calls"] += count
            stats[field] = (stats[field] or 0) + total
    return stats
