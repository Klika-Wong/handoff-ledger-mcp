"""Only terminal provider errors can request a change of client."""
import json
import re


class Unavailable(ValueError):
    """A preflight check failed before project content could be sent."""


class Exhausted(ValueError):
    """The client explicitly reported exhausted usage or credits."""

    def __init__(self, message="provider quota exhausted", *, partial=False, pool=None):
        super().__init__(message)
        self.partial = partial
        self.pool = pool


_CODES = {
    "insufficient_quota", "quota_exceeded", "quota_exhausted", "usage_limit_reached",
    "usage_limit_exceeded", "credits_exhausted", "credit_balance_exhausted",
    "insufficient_credits", "out_of_credits", "billing_hard_limit_reached",
}
_MESSAGE = re.compile(
    r"\b(?:you(?:'ve| have)? (?:hit|reached|exceeded) (?:your |the )?(?:usage limit|current quota)"
    r"|(?:your )?(?:daily |monthly |weekly |model )?(?:usage limit|quota|credit balance) "
    r"(?:has been |is )?(?:exhausted|exceeded|reached|depleted)"
    r"|you(?:'ve| have)? hit your (?:session |weekly )?limit"
    r"|insufficient credits|out of credits|credit balance is too low)\b", re.I,
)


def check(error):
    """Inspect error metadata, never normal assistant content or tool text."""
    if isinstance(error, str):
        if _MESSAGE.search(error[:2048]):
            raise Exhausted("provider quota exhausted")
        return
    if not isinstance(error, dict):
        return
    for key in ("code", "type", "reason", "status", "name"):
        value = error.get(key)
        if isinstance(value, str) and value.lower() in _CODES:
            raise Exhausted("provider quota exhausted")
    for key in ("message", "data", "error"):
        check(error.get(key))


def inspect_failure(raw):
    partial = False
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        item = event.get("item")
        if (event.get("type") in ("text", "item.delta", "message.delta", "response.output_text.delta")
                or isinstance(item, dict) and item.get("type") == "agent_message"):
            partial = True
        try:
            _inspect_event(event)
        except Exhausted as exc:
            exc.partial = partial
            raise


def _inspect_event(event):
    if event.get("type") in ("error", "turn.failed"):
        check(event)
    elif event.get("is_error") is True:
        check(event.get("result"))
        check(event.get("error"))
    elif "type" not in event and "error" in event and not any(
            k in event for k in ("response", "result", "item")):
        check(event["error"])
