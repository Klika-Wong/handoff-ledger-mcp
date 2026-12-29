"""Reproducible archive stress test. Peak is Python allocation, not process RSS."""
import tempfile
import time
import tracemalloc
from pathlib import Path
from handoff_ledger_mcp.context_archive import ContextArchive


def run():
    with tempfile.TemporaryDirectory() as tmp:
        archive = ContextArchive(Path(tmp).resolve())
        with archive._connect() as db:
            db.executemany("INSERT INTO blocks VALUES (?,0,?,'[]',?,?,?,?)", (
                (f"{i:032x}", "Straße" + "x"*16378, f"{i:04d}", "task", str(i%32), 16384)
                for i in range(1024)))
        for query in ("absent", "STRASSE"):
            tracemalloc.start()
            start = time.perf_counter()
            rows = archive.search(query, limit=1)
            elapsed = time.perf_counter()-start
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            print(query, len(rows), "peak_bytes", peak, "seconds", round(elapsed, 4))
            assert peak < 2 * 1024 * 1024, peak
            assert len(rows) == int(query == "STRASSE")
            if rows:
                assert rows[0]["id"] == f"{1023:032x}"
        assert archive.search("STRASSE", 1, session_id="0")[0]["session_id"] == "0"


if __name__ == "__main__":
    run()
