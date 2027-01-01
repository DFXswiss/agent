"""The claim of one open row of `hub.access_pending` by the drain that decides it (#4724).

Two drains may run at once: the notification worker's right after an answer and the job's
(`agent_hub.models.pending`), in one hub process or in two. Each works through a list it read before, and until a row is
reached another drain may have decided it, or a report may have opened it again with a new `pos`. So a drain claims each
row before it decides it, and `claimed` answers with the row as it is then:

- a row another drain holds is left to that one, so no row is decided by two at once;
- a row closed meanwhile, or whose next try is not due, is left out. Of a closed one the claim says so, and the drain
  drops what it kept of the row (`Claim.closed`);
- a row opened again since the list was read is decided at its newest version and closed as that one. By the version of
  the list nothing would be closed: with every report on an access opening the rows of all its sessions again, a drain
  slower than the reports would decide row after row and close none.

The claim is a session-level advisory lock on the drain's own connection, because a decision takes several short
transactions. It is only tried, never waited for, and no lock of a row is held with it: a device push writes the rows of
the queue while it holds the lock of the audit chain, so a row lock held until the decision has that lock would close a
circle. A drain that dies gives its claim back with its connection.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.db import advisory

Connection = psycopg.Connection[Any]

LOCK = 742180115
"""The first half of the key of a claim; the second is the hash of the row's primary key. Two rows of the same hash only
exclude each other for a moment: the one left out stays open for the next drain."""
_TRY = "SELECT pg_catalog.pg_try_advisory_lock(%s, pg_catalog.hashtext(%s))"
_FREE = "SELECT pg_catalog.pg_advisory_unlock(%s, pg_catalog.hashtext(%s))"
_CURRENT = (
    "SELECT retry_at IS NULL OR retry_at <= %s,"
    " occasion, subject, trigger, user_id, kind, record_id, removed, pos, requested_at, attempts"
    " FROM hub.access_pending WHERE occasion = %s AND subject = %s AND trigger = %s AND decided_at IS NULL"
)
"""Whether the next try of the open row is due, and the row as it is now, by its primary key; none once it is closed."""


@dataclass(frozen=True)
class Claim:
    """What `claimed` answers."""

    row: Sequence[Any] | None = None
    """The open row as it is now, None when it is not this drain's to decide (module docstring)."""
    closed: bool = False
    """This drain holds the claim and the row is closed, so nobody works on it: what the drains of this process keep of
    it can go. False while another drain holds the claim or the next try is not due."""


@contextmanager
def claimed(connection: Connection, key: tuple[str, str, str], now: datetime) -> Iterator[Claim]:
    """The claim of the row `key` (`occasion`, `subject`, `trigger`), held for this drain until the end of the block.
    Outside a transaction of the caller."""
    name = "/".join(key)
    with connection.transaction():
        held = connection.execute(_TRY, (LOCK, name)).fetchone()
    if held is None or held[0] is not True:
        yield Claim()
        return
    try:
        with connection.transaction():
            found = connection.execute(_CURRENT, (now, *key)).fetchone()
        if found is None:
            yield Claim(closed=True)
        else:
            yield Claim(found[1:] if found[0] else None)
    finally:
        advisory.unlock(connection, _FREE, (LOCK, name), key=f"{LOCK}/{name}", owner="models.access_pending")
