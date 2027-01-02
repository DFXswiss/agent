"""How many parts the pushes of the device outbox take, and how often one ends at the limit (ADR-1191).

A push runs in consecutive parts of one transaction each: at most `process.PARTS` that hold an event or took the audit
lock and, beside them, at most `process.QUIET_PARTS` quiet ones (`agent_hub.outbox.process`, rule 2), so at most `MOST`
in all; what is left the runner sends with its next push. These figures show whether that limit bounds the throughput:

- `agent_hub_outbox_push_parts`: a histogram of the parts each push stored, one bucket per possible number (1 to
  `MOST`).
- `agent_hub_outbox_pushes_limited_total`: the pushes that ended at the limit of parts with items left: the next part
  would have been one more than the push may run of its kind.

The route counts a push once, after the last commit of its parts and with no connection borrowed: one addition in
memory, no statement. A part counts when it stored an item (`Outcome.stores`), not when it only committed: the first new
item of a part may name a work VM another push holds, or its first event may ask for a reseal. A push that stored
nothing - also one whose first part failed or was refused - is not counted; one that a later part ended by its failure
counts with the parts before it and did not end at the limit. A push of nothing but resends is one part. The counts
stand in the memory of the hub process since its start; the job `storage.textfile` writes them every minute. They decide
nothing.
"""

from __future__ import annotations

import threading

from agent_hub.outbox.process import PARTS, QUIET_PARTS

PARTS_NAME = "agent_hub_outbox_push_parts"
LIMITED_NAME = "agent_hub_outbox_pushes_limited_total"
MOST = PARTS + QUIET_PARTS
"""The most parts one push stores: the largest bucket of the histogram."""


class Pushes:
    """The figures of the hub process (module docstring); safe for the threads that count and the one that writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = dict.fromkeys(range(1, MOST + 1), 0)
        self._limited = 0

    def ended(self, parts: int, *, limited: bool) -> None:
        """One push ended after it stored `parts` parts; `limited`: it ended at the limit of parts, and the items
        behind them wait for the runner's next push."""
        with self._lock:
            self._counts[parts] = self._counts.get(parts, 0) + 1
            self._limited += limited

    def snapshot(self) -> tuple[dict[int, int], int]:
        """The pushes by their number of parts, and those that ended at the limit with items left."""
        with self._lock:
            return dict(self._counts), self._limited

    def lines(self) -> list[str]:
        """The histogram and the counter in the Prometheus text format, from zero on."""
        counts, limited = self.snapshot()
        pushes = sum(counts.values())
        buckets = [(float(bound), sum(counts[parts] for parts in range(1, bound + 1))) for bound in range(1, MOST + 1)]
        return [
            f"# HELP {PARTS_NAME} Parts a push of the device outbox stored, one transaction each.",
            f"# TYPE {PARTS_NAME} histogram",
            *(f'{PARTS_NAME}_bucket{{le="{bound}"}} {count}' for bound, count in buckets),
            f'{PARTS_NAME}_bucket{{le="+Inf"}} {pushes}',
            f"{PARTS_NAME}_sum {sum(parts * count for parts, count in counts.items())}",
            f"{PARTS_NAME}_count {pushes}",
            f"# HELP {LIMITED_NAME} Pushes of the device outbox that ended at the limit of parts with items left.",
            f"# TYPE {LIMITED_NAME} counter",
            f"{LIMITED_NAME} {limited}",
        ]


PUSHES = Pushes()
"""The figures of the hub process (`Pushes`)."""
