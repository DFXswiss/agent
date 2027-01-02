"""Orders for the gate of a person's laptop, on their way from the person's hosted orchestrator (ADR-5576).

The gate of the laptop bridge lives on the laptop, and the hub decides nothing of it (ADR-904 section 4). An order the
person's hosted orchestrator signed with its own key passes here like the parameters of a request (`relay`): held only
in the memory of the hub's one process, by the person, until the laptop's next poll takes it or `KEEP` after it came.
The hub never opens the laptop with it: the laptop verifies the agent's signature and the person's certificate of the
agent itself and bounds what the order sets (`agent_platform.hostorder`). A restart of the hub loses what it held; the
agent sends its order again.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

KEEP = timedelta(minutes=15)
"""The longest an order waits: as long as the laptop applies it after it was signed."""
MAX_WAITING = 16
"""Orders of one person that wait at most; the oldest makes room."""


class Gates:
    """Orders in flight, by person (module docstring). Thread-safe: the routes run in worker threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._orders: dict[UUID, list[tuple[datetime, dict[str, Any]]]] = {}

    def _prune(self, now: datetime) -> None:
        for user in list(self._orders):
            kept = [(came, order) for came, order in self._orders[user] if now - came <= KEEP]
            if kept:
                self._orders[user] = kept
            else:
                del self._orders[user]

    def put(self, user: UUID, order: Mapping[str, Any], now: datetime) -> None:
        with self._lock:
            self._prune(now)
            waiting = [*self._orders.get(user, []), (now, dict(order))]
            self._orders[user] = waiting[-MAX_WAITING:]

    def waiting(self, user: UUID) -> bool:
        with self._lock:
            return user in self._orders

    def take(self, user: UUID, now: datetime) -> list[dict[str, Any]]:
        """The person's waiting orders, oldest first; they leave the hub."""
        with self._lock:
            self._prune(now)
            return [order for _came, order in self._orders.pop(user, [])]

    def held(self) -> int:
        """How many orders are in flight (for tests and the operator's look)."""
        with self._lock:
            return sum(len(orders) for orders in self._orders.values())


GATES = Gates()
"""The hub process's orders."""
