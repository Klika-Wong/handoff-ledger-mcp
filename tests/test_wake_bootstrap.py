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
