"""The pages of CI logs readers wait for, in the memory of the hub's one process (package docstring; the pattern of
`agent_hub.hostbridge.relay`).

A page is one (workgroup, job, offset). The first read of it opens a `Read` with the devices that are asked; every
further one, of any reader, finds the same `Read`, so a reader that polls asks no device again. It ends

- `ready`: a device sent the sealed page. It stays `KEEP` so every reader that polls takes it, and is gone after.
- `not_kept`: every device of the workgroup answered that it keeps no log of the job.
- `no_answer`: nobody sent the page and at least one device was not reached or did not answer within `TAKE`: the log
  may lie on a device that is offline.

An ended read without a page stays `AGAIN` and the next request after it asks anew. A restart of the hub loses the open
reads: the reader's next request opens a new one. At most `OPEN_WG` pages of a workgroup and `OPEN_ALL` in all are held,
so a reader cannot fill the hub's memory; one more is refused `rate_limited`. Nothing of a page is logged.
"""

from __future__ import annotations

import threading
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError

TAKE = timedelta(seconds=60)
"""How long the devices have to answer: a device reads its desired state at once on the hint, or on its next pass."""
KEEP = timedelta(seconds=60)
AGAIN = timedelta(seconds=10)
OPEN_WG = 20
OPEN_ALL = 200
"""At most 200 pages of about 55 KiB, sealed and as base64url: 11 MiB."""
Key = tuple[UUID, str, int]


@dataclass
class Read:
    id: UUID
    org_id: UUID
    key: Key
    asked: frozenset[UUID]
    """The devices of the workgroup that were online when the page was asked for."""
    absent: bool
    """Whether the workgroup has a device that was offline then."""
    since: datetime
    refused: set[UUID]
    sealed: dict[str, Any] | None = None
    ended: datetime | None = None

    def state(self, now: datetime) -> str:
        if self.sealed is not None:
            return "ready"
        if self.refused >= self.asked:
            return "no_answer" if self.absent or not self.asked else "not_kept"
        return "no_answer" if now - self.since > TAKE else "asked"

    def over(self, now: datetime) -> bool:
        state = self.state(now)
        if state == "asked":
            return False
        ended = self.ended or self.since + TAKE
        return now - ended > (KEEP if state == "ready" else AGAIN)


class Relay:
    """Thread-safe: the routes run in worker threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reads: dict[Key, Read] = {}

    def _prune(self, now: datetime) -> None:
        for key in [key for key, read in self._reads.items() if read.over(now)]:
            del self._reads[key]

    def find(self, key: Key, now: datetime) -> Read | None:
        with self._lock:
            self._prune(now)
            return self._reads.get(key)

    def open(
        self, org_id: UUID, key: Key, online: Collection[UUID], *, absent: bool, now: datetime
    ) -> tuple[Read, bool]:
        """The read of the page and whether this call opened it (its devices are then told)."""
        with self._lock:
            self._prune(now)
            found = self._reads.get(key)
            if found is not None:
                return found, False
            if len(self._reads) >= OPEN_ALL or sum(1 for wg, _job, _at in self._reads if wg == key[0]) >= OPEN_WG:
                raise HubError("rate_limited", headers={"Retry-After": str(int(AGAIN.total_seconds()))})
            read = Read(UUID(uuid7(int(now.timestamp() * 1000))), org_id, key, frozenset(online), absent, now, set())
            if not read.asked:
                read.ended = now
            self._reads[key] = read
            return read, True

    def asked_of(self, device: UUID, now: datetime) -> list[Read]:
        """The open reads the device has not answered yet, oldest first."""
        with self._lock:
            return [
                read
                for read in self._reads.values()
                if device in read.asked and device not in read.refused and read.state(now) == "asked"
            ]

    def by_id(self, read_id: UUID, device: UUID) -> Read | None:
        """The read when the device was asked for it."""
        with self._lock:
            return next((read for read in self._reads.values() if read.id == read_id and device in read.asked), None)

    def answer(self, read: Read, device: UUID, sealed: Mapping[str, Any] | None, now: datetime) -> None:
        """The device's answer; the first page wins and a later answer changes nothing."""
        with self._lock:
            if read.sealed is not None:
                return
            if sealed is None:
                read.refused.add(device)
                if read.refused >= read.asked:
                    read.ended = now
            else:
                read.sealed, read.ended = dict(sealed), now

    def clear(self) -> None:
        """Forget everything (tests)."""
        with self._lock:
            self._reads.clear()


RELAY = Relay()
"""The hub process's relay."""
