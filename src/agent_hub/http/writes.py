"""The newest write of each principal in this hub process (ADR-1191 section 7): when the pipeline settled its newest
write request (`agent_hub.http.pipeline`, after the route's transaction committed and before the answer leaves), by the
process's monotonic clock. A read that may share an answer built outside the request (`agent_hub.platform.routes`
`fleet_for`) asks it, so the principal who changed something never gets an answer built before its own change.

In memory only, no statement: one entry per principal that wrote, the oldest dropped once there are more than
`WRITES_MAX` and they are older than `WRITES_KEPT_SECONDS`."""

from __future__ import annotations

import threading
import time

WRITES_MAX = 4096
"""The entries above which `note` drops the old ones."""
WRITES_KEPT_SECONDS = 60.0
"""How long an entry is kept at least: far longer than any shared answer serves."""

_LOCK = threading.Lock()
_WRITES: dict[str, float] = {}


def note(principal: str, at: float | None = None) -> None:
    """The principal's write request was settled now (`at`: a monotonic time, for tests)."""
    now = time.monotonic() if at is None else at
    with _LOCK:
        _WRITES[principal] = now
        if len(_WRITES) > WRITES_MAX:
            for name, noted in list(_WRITES.items()):
                if now - noted > WRITES_KEPT_SECONDS:
                    del _WRITES[name]


def last(principal: str) -> float | None:
    """The monotonic time the principal's newest write request was settled, or None."""
    return _WRITES.get(principal)


def clear() -> None:
    """Forget every write (tests)."""
    with _LOCK:
        _WRITES.clear()
