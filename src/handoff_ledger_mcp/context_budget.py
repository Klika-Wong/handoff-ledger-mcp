"""Choose a bounded character budget for optional project memory."""


def memory_budget(body, question="", remaining_chars=None):
    if remaining_chars is not None and (type(remaining_chars) is not int or remaining_chars < 0):
        raise ValueError("remaining_chars must be a nonnegative integer")
    length = len(question) + len(body.get("goal") or "")
    count = len(body.get("files") or []) + len(body.get("acceptance") or [])
    if length > 4000:
        budget = 240
    elif count >= 6 or length >= 600:
        budget = 1200
    elif count >= 3 or length >= 100:
        budget = 600
    else:
        budget = 240
    return budget if remaining_chars is None else min(budget, remaining_chars // 4)
