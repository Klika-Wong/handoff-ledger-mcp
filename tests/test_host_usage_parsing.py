"""Offline fixtures and regression tests for host provider token usage parsing (#27)."""
from __future__ import annotations

from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from handoff_ledger_mcp import Exchange, hosts, schedules, token_budget
from handoff_ledger_mcp.memory_flow import MemoryFlow
from handoff_ledger_mcp.peers import Listener
from handoff_ledger_mcp.token_budget import ReplyWithUsage


class _FakeAcpProc:
    """In-memory ACP process simulator for offline Antigravity adapter tests."""

    def __init__(self, *, model: str, reply_text: str, prompt_usage=None, extra_updates=()):
        self._model = model
        self._reply_text = reply_text
        self._prompt_usage = prompt_usage
        self._extra_updates = list(extra_updates)
        self._responses: list[str] = []
        self._closed = False
        self.stdin = _FakeStdin(self._handle_line)
        self.stdout = self._iter_stdout()

    def _handle_line(self, line: str) -> None:
        msg = json.loads(line)
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "initialize":
            self._emit({"jsonrpc": "2.0", "id": req_id, "result": {
                "authMethods": [{"id": "oauth-personal"}],
            }})
        elif method == "authenticate":
            self._emit({"jsonrpc": "2.0", "id": req_id, "result": {"ok": True}})
        elif method == "session/new":
            self._emit({"jsonrpc": "2.0", "id": req_id, "result": {
                "sessionId": "sid-1",
                "models": {"availableModels": [{"modelId": self._model}]},
            }})
        elif method == "session/set_model":
            self._emit({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/prompt":
            self._emit({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": self._reply_text},
                }},
            })
            for upd in self._extra_updates:
                self._emit({
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {"update": upd},
                })
            result = {"stopReason": "end_turn"}
            if self._prompt_usage is not None:
                result["usage"] = self._prompt_usage
            self._emit({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _emit(self, frame: dict) -> None:
        self._responses.append(json.dumps(frame) + "\n")

    def _iter_stdout(self):
        return _FakeStdout(self._responses)

    def poll(self):
        return 0 if self._closed else None

    def terminate(self):
        self._closed = True

    def kill(self):
        self._closed = True

    def wait(self, timeout=None):
        self._closed = True
        return 0


class _FakeStdin:
    def __init__(self, on_line):
        self._on_line = on_line
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._on_line(line)
        return len(text)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


class _FakeStdout:
    def __init__(self, responses: list[str]):
        self._responses = responses
        self._closed = False

    def __iter__(self):
        return self

    def __next__(self):
        while not self._closed:
            if self._responses:
                return self._responses.pop(0)
            import time
            time.sleep(0.005)
        raise StopIteration

    def close(self) -> None:
        self._closed = True


class TestHostUsageParsing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ex = Exchange(self.root)

    def test_stage1_codex_pure_parser_fixtures(self):
        # Full Codex JSONL fixture with cached input and reasoning output counters.
        jsonl = "\n".join([
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps({
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"summary":"done"}'},
            }),
            json.dumps({
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 1200,
                    "cached_input_tokens": 800,
                    "output_tokens": 350,
                    "reasoning_tokens": 120,
                },
            }),
        ])
        parsed = hosts.parse_codex_usage(jsonl)
        self.assertEqual(parsed, {
            "input_tokens": 1200,
            "output_tokens": 350,
            "cache_read_tokens": 800,
            "cache_write_tokens": None,
            "reasoning_tokens": 120,
            "cached_included_in_input": True,
        })

        # Explicit zeros are preserved as 0 while absent fields stay None.
        zero_fixture = [{"type": "turn.completed", "usage": {"input_tokens": 0, "output_tokens": 0}}]
        self.assertEqual(hosts.parse_codex_usage(zero_fixture), {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": None,
            "cache_write_tokens": None,
            "reasoning_tokens": None,
            "cached_included_in_input": False,
        })

        # Partial counters keep missing fields as None (never converted to 0).
        partial = [{"type": "turn.completed", "usage": {
            "input_tokens": 500,
            "output_tokens_details": {"reasoning_tokens": 45},
        }}]
        self.assertEqual(hosts.parse_codex_usage(partial), {
            "input_tokens": 500,
            "output_tokens": None,
            "cache_read_tokens": None,
            "cache_write_tokens": None,
            "reasoning_tokens": 45,
            "cached_included_in_input": False,
        })

        # Booleans, negatives, strings, contradictory cache > input, and missing usage return None.
        for bad in (
            [{"type": "turn.completed"}],
            [{"type": "turn.completed", "usage": {}}],
            [{"type": "turn.completed", "usage": {"input_tokens": True, "output_tokens": -5}}],
            [{"type": "turn.completed", "usage": {"input_tokens": "100", "output_tokens": 1.5}}],
            [{"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 200}}],
        ):
            self.assertIsNone(hosts.parse_codex_usage(bad))

    def test_stage1_antigravity_acp_pure_parser_fixtures(self):
        # Standard ACP PromptResponse.usage with disjoint cache read/write + thought tokens.
        prompt_res = {
            "stopReason": "end_turn",
            "usage": {
                "inputTokens": 400,
                "outputTokens": 150,
                "cachedReadTokens": 600,
                "cachedWriteTokens": 50,
                "thoughtTokens": 40,
                "totalTokens": 1200,
            },
        }
        self.assertEqual(hosts.parse_antigravity_usage(prompt_res), {
            "input_tokens": 400,
            "output_tokens": 150,
            "cache_read_tokens": 600,
            "cache_write_tokens": 50,
            "reasoning_tokens": 40,
            "cached_included_in_input": False,
        })

        # ACP where inputTokens already includes cachedReadTokens (verified via totalTokens).
        included_res = {
            "stopReason": "end_turn",
            "usage": {
                "inputTokens": 1000,
                "outputTokens": 200,
                "cachedReadTokens": 600,
                "totalTokens": 1200,
            },
        }
        self.assertEqual(hosts.parse_antigravity_usage(included_res), {
            "input_tokens": 1000,
            "output_tokens": 200,
            "cache_read_tokens": 600,
            "cache_write_tokens": None,
            "reasoning_tokens": None,
            "cached_included_in_input": True,
        })

        # Fallback to session/update usageMetadata while ignoring context-window used/size.
        updates = [
            {"sessionUpdate": "usage_update", "used": 12000, "size": 200000},
            {"sessionUpdate": "usage_update", "usageMetadata": {
                "promptTokenCount": 900,
                "cachedContentTokenCount": 300,
                "candidatesTokenCount": 100,
                "thoughtsTokenCount": 25,
            }},
        ]
        self.assertEqual(hosts.parse_antigravity_usage({"stopReason": "end_turn"}, updates), {
            "input_tokens": 900,
            "output_tokens": 100,
            "cache_read_tokens": 300,
            "cache_write_tokens": None,
            "reasoning_tokens": 25,
            "cached_included_in_input": True,
        })

        # Context-window size/used alone is NOT per-turn billing usage -> None.
        self.assertIsNone(hosts.parse_antigravity_usage(
            {"stopReason": "end_turn"},
            [{"sessionUpdate": "usage_update", "used": 12000, "size": 200000}],
        ))

    def test_stage2_adapters_return_reply_with_usage_and_preserve_nulls(self):
        codex_stdout = "\n".join([
            json.dumps({
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"summary":"codex measured"}'},
            }),
            json.dumps({
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 800,
                    "cached_input_tokens": 500,
                    "output_tokens": 120,
                    "reasoning_tokens": 30,
                },
            }),
        ])
        with patch.object(hosts, "executable", return_value="fake-codex"), \
                patch.object(hosts, "catalog", return_value={"models": ["gpt-sim"]}), \
                patch.object(hosts.subprocess, "run", return_value=subprocess.CompletedProcess(
                    ["codex"], 0, stdout=codex_stdout, stderr="",
                )):
            reply = hosts.responder(self.root, "codex", "gpt-sim", "review")({"task_id": "t"})
        self.assertIsInstance(reply, ReplyWithUsage)
        self.assertEqual(reply.summary, "codex measured")
        self.assertEqual(reply.usage["input_tokens"], 800)
        self.assertEqual(reply.usage["cache_read_tokens"], 500)
        self.assertEqual(reply.usage["output_tokens"], 120)
        self.assertEqual(reply.usage["reasoning_tokens"], 30)
        self.assertIsNone(reply.usage["cache_write_tokens"])
        self.assertTrue(reply.usage["cached_included_in_input"])

        # Missing usage in Codex output falls back cleanly without fabricating 0s.
        codex_no_usage = "\n".join([
            json.dumps({
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"summary":"plain reply"}'},
            }),
            json.dumps({"type": "turn.completed"}),
        ])
        with patch.object(hosts, "executable", return_value="fake-codex"), \
                patch.object(hosts, "catalog", return_value={"models": ["gpt-sim"]}), \
                patch.object(hosts.subprocess, "run", return_value=subprocess.CompletedProcess(
                    ["codex"], 0, stdout=codex_no_usage, stderr="",
                )):
            plain = hosts.responder(self.root, "codex", "gpt-sim", "review")({"task_id": "t"})
        self.assertEqual(plain, "plain reply")

        # Antigravity ACP adapter returns ReplyWithUsage with parsed usage.
        fake_acp = _FakeAcpProc(
            model="gemini-sim",
            reply_text='{"summary":"agy measured"}',
            prompt_usage={"inputTokens": 300, "outputTokens": 90, "thoughtTokens": 20},
        )
        with patch.object(hosts, "executable", return_value="fake-agy"), \
                patch.object(hosts, "catalog", return_value={"models": ["gemini-sim"]}), \
                patch.object(hosts.subprocess, "Popen", return_value=fake_acp):
            agy_reply = hosts.responder(self.root, "antigravity", "gemini-sim", "review")({"task_id": "t"})
        self.assertIsInstance(agy_reply, ReplyWithUsage)
        self.assertEqual(agy_reply.summary, "agy measured")
        self.assertEqual(agy_reply.usage["input_tokens"], 300)
        self.assertEqual(agy_reply.usage["output_tokens"], 90)
        self.assertEqual(agy_reply.usage["reasoning_tokens"], 20)
        self.assertIsNone(agy_reply.usage["cache_read_tokens"])

    def test_stage2_read_omitted_continuations_accumulate_usage(self):
        store = MemoryFlow(self.root)
        large_body = "START " + ("x" * 85000) + " TARGET_MARKER"
        entry = store.append_event(
            "tester", "import", "fact",
            dict(scope="task:north", title="big", body=large_body),
        )
        spec = dict(
            calls=4, chars=200000, parallel=1, ttl=120, tokens=50000,
            routes=[dict(
                topic="north", host="codex", model="gpt-sim",
                brief="review", limit=4, follow_up=False, context="task",
            )],
        )
        approval = schedules.authorize(self.ex, spec)
        self.ex.task_handoff("north", "head", 0, "tester", [])

        responses = [
            subprocess.CompletedProcess(["codex"], 0, stdout="\n".join([
                json.dumps({
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": json.dumps({
                        "read_omitted": {"ref": f"memory:{entry['entry_id']}", "query": "TARGET_MARKER", "size": 100}
                    })},
                }),
                json.dumps({
                    "type": "turn.completed",
                    "usage": {"input_tokens": 200, "cached_input_tokens": 50, "output_tokens": 30},
                }),
            ]), stderr=""),
            subprocess.CompletedProcess(["codex"], 0, stdout="\n".join([
                json.dumps({
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": '{"summary":"found target"}'},
                }),
                json.dumps({
                    "type": "turn.completed",
                    "usage": {"input_tokens": 400, "cached_input_tokens": 150, "output_tokens": 70},
                }),
            ]), stderr=""),
        ]
        real_run = subprocess.run
        codex_calls = iter(responses)

        def fake_run(cmd, *args, **kwargs):
            if cmd and cmd[0] == "fake-codex":
                return next(codex_calls)
            return real_run(cmd, *args, **kwargs)

        with patch.object(hosts, "executable", return_value="fake-codex"), \
                patch.object(hosts, "catalog", return_value={"models": ["gpt-sim"]}), \
                patch.object(hosts.subprocess, "run", side_effect=fake_run):
            with Listener(self.ex, "north", "codex", "gpt-sim", plan=approval, context="task") as worker:
                worker.step(hosts.responder(self.root, "codex", "gpt-sim", "review"))

        rep = token_budget.report(self.ex, approval=approval)
        prov = rep["peers"]["codex"]["provider_reported"]
        self.assertEqual(prov["input_tokens"], 600)
        self.assertEqual(prov["cache_read_tokens"], 200)
        self.assertEqual(prov["non_cached_input_tokens"], 400)
        self.assertEqual(prov["output_tokens"], 100)
        self.assertEqual(prov["total_tokens"], 700)
        self.assertEqual(rep["budget"]["token_spent"], 700)

    def test_stage3_privacy_no_raw_logs_prompts_or_secrets_in_sqlite_and_migration(self):
        # Verify additive schema migration upgrades an existing 0.5.0 token_usage table.
        legacy_db_path = self.root / "legacy.sqlite3"
        with closing(sqlite3.connect(legacy_db_path)) as legacy_db:
            legacy_db.execute("CREATE TABLE schedules(id TEXT PRIMARY KEY)")
            legacy_db.execute("""CREATE TABLE token_usage(
                plan TEXT NOT NULL, topic TEXT NOT NULL, agent TEXT NOT NULL,
                revision INTEGER NOT NULL, model TEXT NOT NULL, status TEXT NOT NULL,
                reserved_tokens INTEGER NOT NULL, charged_tokens INTEGER NOT NULL,
                estimator TEXT NOT NULL, est_input_tokens INTEGER NOT NULL,
                est_output_tokens INTEGER, provider_input_tokens INTEGER,
                provider_output_tokens INTEGER, cache_read_tokens INTEGER,
                cache_write_tokens INTEGER, cached_included_in_input INTEGER NOT NULL DEFAULT 0,
                reconciliation_source TEXT NOT NULL, reconciled_at REAL, created_at REAL NOT NULL,
                PRIMARY KEY(plan, topic, agent, revision))""")
            token_budget.initialize(legacy_db)
            legacy_cols = {row[1] for row in legacy_db.execute("PRAGMA table_info(token_usage)")}
            self.assertIn("reasoning_tokens", legacy_cols)

        secret_marker = "SYNTHETIC_API_TRACE_SECRET_DO_NOT_PERSIST"
        raw_prompt_marker = "RAW_OPERATOR_PROMPT_MARKER_NEVER_STORE"
        codex_stdout = "\n".join([
            json.dumps({"type": "debug.trace", "raw_log": secret_marker}),
            json.dumps({
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"summary":"clean summary"}'},
            }),
            json.dumps({
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 600,
                    "cached_input_tokens": 200,
                    "output_tokens": 150,
                    "reasoning_tokens": 50,
                    "raw_trace": secret_marker,
                },
            }),
        ])
        spec = dict(
            calls=2, chars=200000, parallel=1, ttl=120, tokens=5000,
            routes=[dict(
                topic="privacy", host="codex", model="gpt-sim",
                brief=raw_prompt_marker, limit=2, follow_up=False, context="head",
            )],
        )
        approval = schedules.authorize(self.ex, spec)
        self.ex.task_handoff("privacy", "check privacy", 0, "tester", [])

        real_run = subprocess.run
        codex_result = subprocess.CompletedProcess(
            ["codex"], 0, stdout=codex_stdout, stderr=secret_marker,
        )

        def fake_run(cmd, *args, **kwargs):
            if cmd and cmd[0] == "fake-codex":
                return codex_result
            return real_run(cmd, *args, **kwargs)

        with patch.object(hosts, "executable", return_value="fake-codex"), \
                patch.object(hosts, "catalog", return_value={"models": ["gpt-sim"]}), \
                patch.object(hosts.subprocess, "run", side_effect=fake_run):
            state = schedules.supervise(self.ex, spec, approval, idle=1)

        self.assertEqual(state["jobs"], {"done": 1})
        self.assertEqual(state["token_spent"], 750)  # 600 + 150 (cached & reasoning not double-counted)

        rep = token_budget.report(self.ex, approval=approval)
        prov = rep["peers"]["codex"]["provider_reported"]
        self.assertEqual(prov["input_tokens"], 600)
        self.assertEqual(prov["non_cached_input_tokens"], 400)
        self.assertEqual(prov["output_tokens"], 150)
        self.assertEqual(prov["reasoning_tokens"], 50)
        self.assertEqual(prov["total_tokens"], 750)

        # Confirm zero raw CLI logs, prompts, or fake secrets exist in token_usage or DB rows.
        with closing(sqlite3.connect(self.ex.database)) as raw_db:
            rows = raw_db.execute("SELECT * FROM token_usage").fetchall()
            serialized = json.dumps(rows)
            self.assertNotIn(secret_marker, serialized)
            self.assertNotIn(raw_prompt_marker, serialized)
        raw_bytes = self.ex.database.read_bytes()
        self.assertNotIn(secret_marker.encode("utf-8"), raw_bytes)
        self.assertNotIn(raw_prompt_marker.encode("utf-8"), raw_bytes)


if __name__ == "__main__":
    unittest.main()
