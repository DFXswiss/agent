"""The cyclic garbage collector paused while the hub builds many objects that form no cycle (`PAUSE`).

Each collection the allocations trigger walks objects of the process, a full one every object of the oldest generation
that `agent_hub.app.freeze_start_heap` did not freeze, and holds the interpreter lock while it walks: every request of
the process waits that long. Work that builds many short-lived objects without a cycle - rows, figures, the parts of an
answer - pauses the search for cycles until it ends: its objects are freed by their reference counts as before, never
promoted into an older generation while it runs, and so trigger no full collection. Used by
`agent_hub.subscriptions.summary.compute` and the build of the fleet's stored answer
(`agent_hub.platform.fleet_store.Builds`); one pause for the process, as the collector is one.
"""

from __future__ import annotations

import gc
import threading


class CollectorPause:
    """The cyclic garbage collector paused while at least one piece of work runs inside it, and on again after the last
    one only if it was on before the first (another pause of the process is kept). The work may run in threads of its
    own, so the count is kept under a lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.depth = 0
        self.restore = False

    def __enter__(self) -> None:
        with self.lock:
            if self.depth == 0:
                self.restore = gc.isenabled()
                gc.disable()
            self.depth += 1

    def __exit__(self, *_: object) -> None:
        with self.lock:
            self.depth -= 1
            if self.depth == 0 and self.restore:
                gc.enable()


PAUSE = CollectorPause()
"""The one pause of the process."""
