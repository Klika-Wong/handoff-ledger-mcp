"""An ACP end_turn banner is only a hint, not permission to send code elsewhere."""
import io
import json
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from handoff_ledger_mcp import hosts, quota


BANNER = ("\n⚠ Third-party quota reached. Please switch to Gemini models or upgrade "
          "your subscription to increase your limits. Resets in 62h58m9s.\n")
MODEL = "claude-sonnet-5-5-low"


def status(remaining, disabled=False, name="Claude and GPT models"):
    group = dict(name=name, buckets=[dict(remaining_fraction=remaining, disabled=disabled)])
    return subprocess.CompletedProcess([], 0, json.dumps(dict(command=dict(data=dict(groups=[group])))))


class AntigravityLimit(unittest.TestCase):
    def test_acp_end_turn_confirmed_by_client(self):
        frames = [
            dict(id=1, result=dict(authMethods=[dict(id="oauth-personal")])),
            dict(id=2, result={}),
            dict(id=3, result=dict(sessionId="unit", models=dict(availableModels=[dict(modelId=MODEL)]))),
            dict(id=4, result={}),
            *[dict(method="session/update", params=dict(update=dict(
                sessionUpdate="agent_message_chunk", content=dict(type="text", text=text))))
              for text in (BANNER[:23], BANNER[23:])],
            dict(id=5, result=dict(stopReason="end_turn"))]
        proc = Mock(stdin=io.StringIO(), stdout=io.StringIO("".join(json.dumps(f) + "\n" for f in frames)))
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess, "Popen", return_value=proc), \
                patch.object(subprocess, "run", return_value=status(0)) as usage:
            with self.assertRaises(quota.Exhausted):
                hosts._antigravity_with_usage("agy", MODEL, tmp, "task")
            self.assertEqual(usage.call_args.args[0], ["agy", "usage", "--json"])
            self.assertEqual(usage.call_args.kwargs["cwd"], tmp)

    def test_no_lookup_on_ordinary_content(self):
        with patch.object(subprocess, "run") as usage:
            for reply in ("quota exhausted", BANNER + "more", "example: " + BANNER,
                          json.dumps(dict(summary=BANNER, edits=[])), "429 rate limit", "timeout"):
                hosts._check_antigravity_limit("agy", ".", MODEL, reply)
            hosts._check_antigravity_limit("agy", ".", "gemini-4-neon-low", BANNER)
            usage.assert_not_called()

    def test_not_confirmed(self):
        responses = [status(0.005), status(False), status("0"), status(None), status(0, True),
                     status(0, name="Gemini Models"), subprocess.CompletedProcess([], 0, "{"),
                     subprocess.CompletedProcess([], 0, '{"command":{"data":{"groups":null}}}')]
        with patch.object(subprocess, "run", side_effect=responses) as usage:
            for _ in responses:
                hosts._check_antigravity_limit("agy", ".", MODEL, BANNER)
            self.assertEqual(usage.call_count, len(responses))

    def test_failed_lookup_does_not_authorize_switch(self):
        for exc in (OSError(), subprocess.TimeoutExpired("agy", 20), subprocess.CalledProcessError(1, "agy")):
            with patch.object(subprocess, "run", side_effect=exc):
                hosts._check_antigravity_limit("agy", ".", MODEL, BANNER)

    def test_zero_float_and_short_duration(self):
        with patch.object(subprocess, "run", return_value=status(0.0)):
            with self.assertRaises(quota.Exhausted):
                hosts._check_antigravity_limit("agy", ".", "gpt-example", BANNER.replace("62h58m9s", "5s"))
