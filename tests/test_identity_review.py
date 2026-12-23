"""Independent regression checks using real SDK argument handling and spawned writers."""
import asyncio
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
from pathlib import Path
import tempfile
import unittest

from handoff_ledger_mcp.context_archive import ContextArchive
from handoff_ledger_mcp.exchange import Exchange
from handoff_ledger_mcp.memory_flow import MemoryFlow, MemoryFlowError
from handoff_ledger_mcp.server import build_server, _load_tool_error_class


def _race_ack(repo, position, barrier):
    store = MemoryFlow(repo)
    barrier.wait(timeout=30)
    try:
        return store.feed("host:writer/inbox", advance=False, ack_seq=position)["cursor"]
    except MemoryFlowError as exc:
        if "ack_seq" not in str(exc):
            raise
        return None  # The other process already acknowledged a later batch.


class IdentityReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.repo = self.home / "demo"
        self.repo.mkdir()
        self.exchange = Exchange(self.repo)
        self.memory = MemoryFlow(self.repo)

    def server(self, **options):
        return build_server(self.exchange, home=self.home, **options)

    def propose(self, body="sample"):
        self.memory.append_event("writer", "propose", "lesson", {"body": body})

    def test_sdk_does_not_coerce_acknowledgments(self):
        self.propose()
        server = self.server(client="host", instance="writer")
        for index, value in enumerate((True, 1.0, "1")):
            with self.subTest(value=repr(value)):
                reader = f"slot{index}"
                args = dict(reader_id=reader, advance=False, ack_seq=value)
                with self.assertRaises(_load_tool_error_class()):
                    asyncio.run(server.call_tool("memory_feed", args))
                self.assertEqual(self.memory.feed(f"host:writer/{reader}", advance=False)["cursor"], 0)

    def test_sdk_bound_attribution_and_anonymous_cursor_collision(self):
        writer = self.server(client="host", instance="writer")
        asyncio.run(writer.call_tool("memory_propose", dict(
            actor="host:review", kind="fact", title="example", body="sample")))
        with self.assertRaises(_load_tool_error_class()):
            asyncio.run(self.server().call_tool("memory_feed", dict(reader_id="host:writer/check")))
        events = self.memory.feed("host:writer/check", advance=False)["events"]
        self.assertEqual([e["actor"] for e in events], ["host:writer"])

    def test_bound_archive_session_filter_survives_recursive_expansion(self):
        server = self.server(client="host", instance="writer", archive_task="one")
        archive = ContextArchive(self.memory)
        asyncio.run(server.call_tool("context_capture", dict(content="sample", session_id="a")))
        original, = archive.search("sample", task_id="one", session_id="a")
        peer = archive.capture("peer", task_id="one", session_id="b")
        args = dict(source_ids=[original["id"], peer["id"]], summary="mixed", session_id="a")
        with self.assertRaises(_load_tool_error_class()):
            asyncio.run(server.call_tool("context_compress", args))
        self.assertEqual(archive.status()["total_blocks"], 2)
        summary = archive.compress([original["id"]], "selected", task_id="one", session_id="a")
        args = dict(block_id=summary["id"], recursive=True, session_id="b")
        with self.assertRaises(_load_tool_error_class()):
            asyncio.run(server.call_tool("context_expand", args))
        args["session_id"] = "a"
        self.assertIn("sample", str(asyncio.run(server.call_tool("context_expand", args))))

    def test_same_reader_racing_ack_is_monotone_and_retryable(self):
        for number in range(3):
            self.propose(str(number))
        ctx = multiprocessing.get_context("spawn")
        with ctx.Manager() as manager, ProcessPoolExecutor(max_workers=2, mp_context=ctx) as pool:
            barrier = manager.Barrier(2)
            low, high = [pool.submit(_race_ack, self.repo, n, barrier) for n in (1, 2)]
            self.assertIn(low.result(timeout=45), (1, None))
            self.assertEqual(high.result(timeout=45), 2)
        reopened = MemoryFlow(self.repo)
        preview = reopened.feed("host:writer/inbox", advance=False)
        self.assertEqual(preview["cursor"], 2)
        retry = reopened.feed("host:writer/inbox", advance=False, ack_seq=2)
        self.assertEqual([event["seq"] for event in retry["events"]], [3])

    def test_readers_is_a_valid_first_reader_name(self):
        self.propose()
        self.memory.feed("readers", advance=False, ack_seq=1)
        self.assertEqual(MemoryFlow(self.repo).feed("readers", advance=False)["count"], 0)

    def test_overlapping_settings_handles_merge_under_writer_lock(self):
        other = MemoryFlow(self.repo)
        first = self.memory.issue_grant("settings")
        second = other.issue_grant("settings")
        self.memory.update_settings({"retention_days": 15}, first["token"])
        other.update_settings({"version_control": "none"}, second["token"])
        current = MemoryFlow(self.repo).get_settings()
        self.assertEqual(current["retention_days"], 15)
        self.assertEqual(current["version_control"], "none")
