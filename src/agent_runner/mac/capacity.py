"""The dedicated Macs in the device's capacity (ADR-325 section 9; `<area>/capacity.py`).

A box holds none of the controller's RAM or VM slots (`USAGE` is empty, `RECLAIM` gives nothing back); it is a
resource of its own: `REPORT` adds the counters `macs_total` (the stock without retired boxes), `macs_free`,
`macs_assigned` and `macs_erasing` (erasing or waiting for the operator's set-up) to the heartbeat's `capacity`, which
the hub keeps for the device overview. A device without a stock reports nothing (older hubs and devices stay
unchanged).
"""

from __future__ import annotations

from typing import Any

from agent_runner.mac import records
from agent_runner.vm.capacity import NO_USAGE, Usage


async def usage(_context: Any) -> Usage:
    return NO_USAGE


async def reclaim(_context: Any, _need_mib: int, _need_cpus: int = 0) -> int:
    """A box holds no RAM and no core of the controller: nothing to give back to a workgroup VM."""
    return 0


async def report(db: Any) -> dict[str, int]:
    """The Mac counters of the capacity report (none without a stock)."""
    counts = await records.stock(db)
    total = sum(counts.values()) - counts["retired"]
    if total == 0:
        return {}
    return {
        "macs_total": total,
        "macs_free": counts["free"],
        "macs_assigned": counts["assigned"],
        "macs_erasing": counts["erasing"] + counts["setup"],
    }


USAGE = usage
RECLAIM = reclaim
REPORT = report
