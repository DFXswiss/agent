"""How long the hub holds the global audit lock in a trial, from the hub's own measurement of its statements.

`AuditLock.done` stands before `agent_hub.http.timing.statement_done`, which sees every statement and every command of
the hub's connections on the thread that sends it: the hold begins when a statement that takes the lock is answered and
ends with the `COMMIT` or `ROLLBACK` of the same thread. A transaction that takes another lock by the same text of a
statement (the checkpoint, the verification) counts as well, so a figure is never too small.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from threading import local as thread_state
from typing import Any

from agent_hub.audit import chain
from agent_hub.http import timing

TAKING = frozenset({chain.WAIT_AUDIT_LOCK, chain.TRY_AUDIT_LOCK, chain._LOCK_WAITING, chain._LOCK_TRYING})
ENDING = frozenset({"COMMIT", "ROLLBACK"})


class AuditLock:
    """The holds of the lock by the work that held it (module docstring)."""

    def __init__(self, inner: Callable[..., None]) -> None:
        self._inner = inner
        self._held = thread_state()
        self._lock = threading.Lock()
        self.seconds: dict[str, list[float]] = {}

    def done(self, query: Any, seconds: float, *, command: bool = False, fixed: Any = None) -> None:
        self._inner(query, seconds, command=command, fixed=fixed)
        since = getattr(self._held, "since", None)
        if not command:
            if since is None and isinstance(query, str) and query in TAKING:
                self._held.since = time.perf_counter()
        elif since is not None and timing.command_shape(query).text in ENDING:
            self._held.since = None
            owner = timing.CURRENT.get()
            name = timing.UNATTRIBUTED if owner is None else owner.name
            with self._lock:
                self.seconds.setdefault(name, []).append(time.perf_counter() - since)
