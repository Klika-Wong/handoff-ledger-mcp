"""Worker startup must never change GC policy in the calling process."""
import subprocess
import sys
import unittest


class WakeBootstrap(unittest.TestCase):
    def check_child(self, code):
        subprocess.run([sys.executable, "-c", code], timeout=45, check=True)

    def test_concurrent_cold_load_does_not_share_state_or_eagerly_load_history(self):
        self.check_child("""
import gc, sys
from concurrent.futures import ThreadPoolExecutor
from handoff_ledger_mcp.runtime import _load_worker
with ThreadPoolExecutor(max_workers=4) as pool:
    apis = list(pool.map(lambda _: _load_worker(), range(8)))
assert all(api is apis[0] for api in apis)
assert gc.isenabled()
assert "handoff_ledger_mcp.catchup" not in sys.modules
assert "handoff_ledger_mcp.resume" not in sys.modules
""")

    def test_import_error_restores_gc_and_does_not_cache_a_partial_worker(self):
        self.check_child("""
import gc, sys
from handoff_ledger_mcp import runtime
for enabled in (False, True):
    (gc.enable if enabled else gc.disable)()
    sys.modules["handoff_ledger_mcp.server"] = None
    try:
        runtime._load_worker()
    except ModuleNotFoundError:
        pass
    else:
        raise AssertionError("expected import failure")
    assert gc.isenabled() == enabled
    assert runtime._worker_api is None
del sys.modules["handoff_ledger_mcp.server"]
gc.disable()
runtime._load_worker()
assert not gc.isenabled()
""")

    def test_windows_preload_does_not_replace_sdk_errors_or_outlive_bootstrap(self):
        self.check_child("""
import gc, sys, threading
from unittest.mock import patch
from handoff_ledger_mcp import runtime
seen = []
def warm():
    seen.append(threading.current_thread())
from types import SimpleNamespace
with patch.object(runtime, "os", SimpleNamespace(name="nt")), patch.object(runtime, "_warm_transport", warm), \
        patch.dict(sys.modules, {"handoff_ledger_mcp.server": None}):
    sys.modules.pop("sse_starlette", None)
    try:
        runtime._load_worker()
    except ModuleNotFoundError:
        pass
    else:
        raise AssertionError("expected SDK bootstrap failure")
assert len(seen) == 1 and not seen[0].is_alive()
assert runtime._worker_api is None and gc.isenabled()
""")

    def test_transport_import_is_optional_and_falls_back_if_thread_unavailable(self):
        from unittest.mock import patch
        from handoff_ledger_mcp import runtime
        with patch.dict(sys.modules, {"sse_starlette": None}):
            runtime._warm_transport()
            self.assertIsNone(runtime._start_transport_import())
        with patch.object(runtime.os, "name", "nt"), patch.dict(sys.modules), \
                patch.object(runtime.Thread, "start", side_effect=RuntimeError("unavailable")) as start:
            sys.modules.pop("sse_starlette", None)
            self.assertIsNone(runtime._start_transport_import())
            start.assert_called_once()

    def test_idle_window_is_opt_in_and_bounded(self):
        import io
        import json
        from contextlib import redirect_stdout, redirect_stderr
        from unittest.mock import patch
        from handoff_ledger_mcp import launcher
        with redirect_stdout(io.StringIO()) as out:
            launcher.main(["setup", "cursor", "--idle-seconds", "180"])
        args = json.loads(out.getvalue())["mcpServers"]["handoff-ledger"]["args"]
        self.assertEqual(args[-2:], ["--idle-seconds", "180"])
        parser, sub = launcher.base_parser()
        launcher.add_serve(sub)
        with patch("handoff_ledger_mcp.idle.serve") as start:
            launcher.run_server(parser.parse_args(args[2:]), object(), start)
            self.assertEqual(start.call_args.kwargs["idle_seconds"], 180)
        for invalid in ("0", "-1", "14", "901", "nan", "1e9"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(["serve", "--idle-seconds", invalid])

    def test_controller_releases_at_requested_deadline(self):
        from unittest.mock import patch
        from handoff_ledger_mcp.idle import Link
        for seconds in (15, 60, 180, 900):
            link = Link(None, {}, None)
            link.process = object()
            link.handshake_ok = True
            link.initialized = True
            link.last = 0
            link.snapshot = {}
            with patch.object(link, "close") as stop:
                with patch("handoff_ledger_mcp.idle.monotonic", return_value=seconds-.1):
                    self.assertFalse(link.idle(seconds))
                with patch("handoff_ledger_mcp.idle.monotonic", return_value=seconds):
                    link.inflight.add(21)
                    self.assertFalse(link.idle(seconds))
                    link.inflight.clear()
                    self.assertTrue(link.idle(seconds))
                stop.assert_called_once()
