"""The transfer relay of the operation protocol (rule E-62, ADR-538 section 4b points 2 and 3; 03-api.md section
4.16a), modelled on the laptop bridge's (`agent_hub.hostbridge.relay`).

The content of a handed-over operation passes the hub only here: the items of a pre-check request for the central
executor (kind `params`), the executor's pre-check answer (`check`), its git metadata answer (`gitstate`) and its
result (`result`), each ciphertext the hub never opens and only checks for form and size
(`agent_hub.central.transfers`). A value lives only in the memory of the hub's one process (`agent-hub serve`, a
single uvicorn worker), keyed by operation and kind; it is never written to a table. It leaves the relay when its
receiver takes it (`take`, after `peek` read it without taking it, as the laptop bridge's poll takes its parameters
only after its transaction committed) or at the latest `KEEP` after it came. A value of the same operation and kind
that comes again (a re-delivered result) takes the place of the one held. A restart of the hub loses what it held:
the hub's record of what came (`hub.central_transfer`) then answers `lost` (`agent_hub.central.transfers.peek`).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

KEEP = timedelta(minutes=30)
"""The longest a value stays: 30 minutes after it came, above the 29 minutes after which an accepted operation is no
longer executed (ADR-798 section 5; 03-api.md section 4.16a)."""
Key = tuple[UUID, str]


class Relay:
    """Values in flight, by (operation, kind) (module docstring). Thread-safe: the routes run in worker threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: dict[Key, tuple[datetime, dict[str, Any]]] = {}

    def _prune(self, now: datetime) -> None:
        for key in [key for key, (came, _value) in self._held.items() if now - came > KEEP]:
            del self._held[key]

    def put(self, key: Key, value: Mapping[str, Any], now: datetime) -> None:
        with self._lock:
            self._prune(now)
            self._held[key] = (now, dict(value))

    def peek(self, key: Key, now: datetime) -> dict[str, Any] | None:
        """The value without taking it; None when the relay holds none (never came, taken, or older than `KEEP`)."""
        with self._lock:
            self._prune(now)
            found = self._held.get(key)
        return None if found is None else dict(found[1])

    def take(self, key: Key) -> bool:
        """Drop the value its receiver stored or handed on; True when one was held."""
        with self._lock:
            return self._held.pop(key, None) is not None

    def held(self) -> int:
        """How many values are in flight (for tests and the operator's look)."""
        with self._lock:
            return len(self._held)

    def clear(self) -> None:
        """Forget everything, as a restart of the hub does (tests)."""
        with self._lock:
            self._held.clear()


RELAY = Relay()
"""The hub process's transfer relay."""
