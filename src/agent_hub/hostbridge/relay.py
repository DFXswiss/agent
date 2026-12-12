"""What the laptop bridge's requests carry through the hub without being stored (owner decision of 2026-12-12, ADR-904
addendum 2026-12-12; 03-api.md section 6.1).

The owner's decision, verbatim: "agent hub soll keine code kopieren speichern, das macht git". The parameters of a
`host.exec` or `host.file` (a command, its standard input, the content to write) and the bridge's answer (the output,
the content read) are content: the hub stores none of them, also not sealed. It only hands them on:

- the session's device sends the whole parameters, sealed under the workgroup key and signed by the device (kind
  `host.params`), with the first ask of an attempt (`POST /v1/device/host/request`); the hub keeps them here until the
  bridge's poll took the request and its transaction committed (`peek_params`, then `take_params`);
- the bridge sends its sealed answer (`POST /v1/me/host/answer`); the hub keeps it here until the device's next ask
  takes it (`take_answer`).

Each value lives only in the memory of the hub's one process (`agent-hub serve`, a single uvicorn worker), keyed
by operation and attempt, and leaves it when it is taken, when its request ends otherwise (`drop`) or at the latest
`KEEP` after it came (a request lives at most `service.ANSWER` after it was taken, a device that gave up never asks
again). A restart of the hub loses what it held: the request then ends `params_lost` (nothing ran) or `answer_lost`
(it ran; `service.REASONS`). The hub never opens a value: it checks the envelope's form and header only
(`service._envelope_fits`).
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

KEEP = timedelta(minutes=20)
"""The longest a value stays: above the hub's `service.TAKE` plus `service.MAX_WAIT_SECONDS` before the bridge takes a
request and above `service.ANSWER` after it."""
Key = tuple[UUID, int]


class Relay:
    """Values in flight, by (operation, attempt) (module docstring). Thread-safe: the routes run the service in worker
    threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._params: dict[Key, tuple[datetime, dict[str, Any]]] = {}
        self._answers: dict[Key, tuple[datetime, dict[str, Any]]] = {}

    def _prune(self, now: datetime) -> None:
        for held in (self._params, self._answers):
            for key in [key for key, (came, _value) in held.items() if now - came > KEEP]:
                del held[key]

    def put_params(self, key: Key, sealed: Mapping[str, Any], now: datetime) -> None:
        with self._lock:
            self._prune(now)
            self._params[key] = (now, dict(sealed))

    def put_answer(self, key: Key, sealed: Mapping[str, Any], now: datetime) -> None:
        with self._lock:
            self._prune(now)
            self._answers[key] = (now, dict(sealed))

    def take_params(self, key: Key) -> dict[str, Any] | None:
        with self._lock:
            found = self._params.pop(key, None)
        return None if found is None else found[1]

    def peek_params(self, key: Key) -> dict[str, Any] | None:
        """The parameters without taking them: the poll hands them over and takes them only once its transaction
        committed (`service.handed`), so a poll that fails before leaves them for the next one."""
        with self._lock:
            found = self._params.get(key)
        return None if found is None else dict(found[1])

    def take_answer(self, key: Key) -> dict[str, Any] | None:
        with self._lock:
            found = self._answers.pop(key, None)
        return None if found is None else found[1]

    def drop(self, key: Key) -> None:
        """Forget both values of a request that ended without passing them on."""
        with self._lock:
            self._params.pop(key, None)
            self._answers.pop(key, None)

    def held(self) -> int:
        """How many values are in flight (for tests and the operator's look)."""
        with self._lock:
            return len(self._params) + len(self._answers)


RELAY = Relay()
"""The hub process's relay."""
