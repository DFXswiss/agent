"""The bytes of the stored GitHub deliveries per event (ADR-2032 package S0, W4 of ADR-1937 section 4.8).

The hub deletes no delivery (E-66, ADR-1937 section 4.4), so `hub.github_delivery_raw` only grows, and how fast is not
known before it is measured. The webhook route adds the size of every body it stored (`store.store_raw`, after the
commit) to the counter of its event in memory - no statement, nothing that can hold the route (plan section 9: the
route keeps its 10 statements). The job `storage.textfile` writes it every minute as
`agent_hub_github_delivery_bytes_total{event}` (`lines`), cumulative since the start of the hub process;
`increase(...[1d])` is the bytes per day of figure F7 of the plan, and a restart is a counter reset Prometheus handles.
The number of stored deliveries per event is the existing `agent_hub_github_deliveries_total{event}`
(`hub.github_delivery_count`, `storage.textfile`), so the bytes per delivery are
`agent_hub_github_delivery_bytes_total / agent_hub_github_deliveries_total`; no second count of them is kept here. The
alert rule `agent-hub-github-deliveries-fill-disk` fires while the free bytes of the data volume would last fewer than
`FILL_DAYS` days at the bytes per day of the last six hours. The bytes are those of the bodies as GitHub sent them;
PostgreSQL compresses them on disk, so the measure is an upper bound of the table's growth
(`agent_hub_table_bytes{table="github_delivery_raw"}` shows the table itself).

At most `MAX_EVENTS` events are kept; a delivery of another event beyond counts under `OTHER`.
"""

from __future__ import annotations

import threading

BYTES_NAME = "agent_hub_github_delivery_bytes_total"
MAX_EVENTS = 200
"""Events kept at most (GitHub names fewer than a hundred)."""
OTHER = "(other)"
FILL_DAYS = 30
"""The days of free disk at the measured bytes per day below which `agent-hub-github-deliveries-fill-disk` fires."""


class Sizes:
    """The counter of the hub process (module docstring); safe for the hub's threads."""

    def __init__(self, max_events: int = MAX_EVENTS) -> None:
        self._lock = threading.Lock()
        self._bytes: dict[str, int] = {}
        self._max = max_events

    def stored(self, event: str, size: int) -> None:
        """One delivery of `event` with a body of `size` bytes was stored."""
        with self._lock:
            key = event if event in self._bytes or len(self._bytes) < self._max else OTHER
            self._bytes[key] = self._bytes.get(key, 0) + max(size, 0)

    def of(self, event: str) -> int:
        """The bytes of the deliveries of `event` stored so far."""
        with self._lock:
            return self._bytes.get(event, 0)

    def lines(self) -> list[str]:
        """The counter in the Prometheus text format, by event."""
        with self._lock:
            sizes = sorted(self._bytes.items())
        return [
            f"# HELP {BYTES_NAME} Bytes of the GitHub deliveries the hub stored, by event (ADR-2032 S0, ADR-1937 W4).",
            f"# TYPE {BYTES_NAME} counter",
            *(f'{BYTES_NAME}{{event="{event}"}} {size}' for event, size in sizes),
        ]


SIZES = Sizes()
"""The counter of the hub process (`Sizes`)."""
