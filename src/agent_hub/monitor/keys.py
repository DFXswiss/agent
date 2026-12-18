"""The workgroup key epochs a device needs to run a monitor (ADR-940 section 2; 04-crypto.md section 4.11d).

A device opens a monitor's check version and the state of its newest successful run with the workgroup key of the
epoch each sealed part names (`agent_runner.monitor.seal.opening_key`); a device without that epoch ends every run
with `key_missing` before the check starts. A device assigned to a workgroup later holds only the epochs from its
assignment on (05-runner.md, "Pull"), while a check stays sealed under the epoch it was published with - so the
scheduler's rule "holds the newest epoch" (`agent_hub.scheduler.load`) is not enough for a monitor's session: monitor
#1635 ran on such a device for hours on 2026-12-18 and every run failed.

The hub never opens a sealed part, but its head is plain: `MAGIC ("mon1") || epoch (4 bytes, big endian)`. `needed`
reads the epochs of the current check version and of the newest successful run's state from it; `lacking` names the
devices without a wrap of one of them. Only while the monitor may run (its mode on, its task open), and only while an
online candidate holds every epoch: the scheduler then counts a device without them as one without the keys for the
monitor's task (`agent_hub.scheduler.load.with_monitor_keys`), and the failover pass moves a resting monitor session
off it (`agent_hub.failover.keyless`). Without such a device nothing changes: the session is placed as before, its
runs name `key_missing`, and it can publish its check again under an epoch its device holds - a monitor never waits
for a device that may never come.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
MAGIC = b"mon1"
"""The head of a sealed monitor part (`agent_runner.monitor.seal.MAGIC`)."""
_HEAD = len(MAGIC) + 4

ACTIVE = (
    "t.state <> 'closed' AND EXISTS (SELECT 1 FROM hub.task_mode tm WHERE tm.task_id = t.id AND tm.mode = 'monitor'"
    " AND tm.state = 'on')"
)
"""SQL over a task `t`: its monitor may run - the same text as `agent_hub.monitor.store.ACTIVE`, which imports the
scheduler's modules and so cannot be imported here (a test holds the two equal)."""

SEALED_SQL = (
    "SELECT c.sealed FROM hub.task t JOIN hub.monitor m ON m.task_id = t.id JOIN hub.monitor_check c"
    f" ON c.task_id = m.task_id AND c.version = m.check_version WHERE t.id = %s AND {ACTIVE}"
    " UNION ALL (SELECT r.state_sealed FROM hub.monitor_run r WHERE r.task_id = %s AND r.state = 'ok'"
    " AND r.state_sealed IS NOT NULL AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = r.task_id"
    f" AND {ACTIVE}) ORDER BY r.ended_at DESC, r.id DESC LIMIT 1)"
)
"""The sealed check of the monitor's current version and the sealed state of its newest successful run (the index
`monitor_run_ok`), the two parts a run opens before its check starts (`agent_runner.monitor.runs`); none while the
monitor may not run (the mode off, the task closed): then no run is ordered and nothing needs the epochs."""


def epoch_of(sealed: bytes | memoryview | None) -> int | None:
    """The epoch a sealed monitor part names, None for bytes that are no such part."""
    if sealed is None:
        return None
    head = bytes(sealed[:_HEAD])
    if len(head) < _HEAD or head[: len(MAGIC)] != MAGIC:
        return None
    return int(struct.unpack(">I", head[len(MAGIC) :])[0])


def needed(connection: Connection, task_id: UUID | str) -> frozenset[int]:
    """The workgroup key epochs a device must hold to run the task's monitor (module docstring); empty for a task
    without a monitor or without a check."""
    rows = connection.execute(SEALED_SQL, (task_id, task_id)).fetchall()
    return frozenset(epoch for epoch in (epoch_of(row[0]) for row in rows) if epoch is not None)


def lacking(connection: Connection, wg_id: UUID | str, devices: Iterable[str], epochs: AbstractSet[int]) -> set[str]:
    """Those of `devices` that hold no wrap of the workgroup's key for one of `epochs` (none when `epochs` is empty)."""
    wanted = sorted({str(device) for device in devices})
    if not epochs or not wanted:
        return set()
    held = {
        str(row[0])
        for row in connection.execute(
            "SELECT k.recipient_id FROM hub.key_wrap k WHERE k.scope = 'wg' AND k.scope_id = %s"
            " AND k.recipient_id = ANY(%s::uuid[]) AND k.epoch = ANY(%s::bigint[])"
            " GROUP BY k.recipient_id HAVING count(DISTINCT k.epoch) = %s",
            (wg_id, wanted, sorted(epochs), len(epochs)),
        ).fetchall()
    }
    return {device for device in wanted if device not in held}
