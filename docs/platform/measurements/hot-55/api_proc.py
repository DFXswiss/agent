"""HOT-55 reproduction: the real API process (agent_guest.server.main); REPRO_TRACE=1 adds tracemalloc (SIGUSR1 dumps).

Usage: python3 api_proc.py <src dir> <work dir>   (configuration through AGENT_GUEST_* like production)
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

SRC, WORK = sys.argv[1], Path(sys.argv[2])
sys.path.insert(0, SRC)

if os.environ.get("REPRO_TRACE") == "1":
    import tracemalloc

    tracemalloc.start(8)

from agent_guest import server  # noqa: E402


def dump_trace(signum: int, frame: object) -> None:
    import tracemalloc

    if not tracemalloc.is_tracing():
        return
    snapshot = tracemalloc.take_snapshot()
    current, peak = tracemalloc.get_traced_memory()
    lines = [f"traced current={current} peak={peak}"]
    for stat in snapshot.statistics("traceback")[:25]:
        lines.append(f"{stat.size} B in {stat.count} blocks")
        lines.extend("    " + line for line in stat.traceback.format()[-6:])
    (WORK / f"trace-api-{int(time.time())}.txt").write_text("\n".join(lines), encoding="utf-8")


signal.signal(signal.SIGUSR1, dump_trace)
(WORK / "api.pid").write_text(str(os.getpid()))
sys.exit(server.main([]))
