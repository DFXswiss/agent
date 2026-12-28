"""Drain of the operation pipeline around a planned restart of the daemon (runbooks/platform-release.md, ADR-618).

A restart ends most operations the daemon executes at that moment: the next daemon finds them `executing` and fails them
`timeout` (`pipeline.Pipeline.process`), because their executor is never run twice. The types of `RESUMABLE` are the
exception: the next daemon takes them up again (`pipeline.Pipeline._resume`), so a drain neither waits for them nor
counts them - a test run may take 88 minutes, more than any drain may hold a device (`MAX_DRAIN_S`), and a restart
without a drain (a changed decision, a crash) meets them as well. A release therefore drains first:
`agent-runner operations drain` sets the marker `DRAIN_KEY` in `runner.sync_state` (its value is the UTC time the drain
began) and waits until no other operation is `executing` any more. While the marker holds, the pipeline starts no
executor but that of a type of `UNHELD` (`Pipeline._execute`): every other accepted operation stays `accepted` - the hub
expires an accepted operation only after 30 minutes (`pipeline.ACCEPTED_EXPIRY_S`). Registration, duplicates and answers
go on as before.

A new test run is not held (`UNHELD`): the restart ends none, whether it began before the drain or during it, so holding
it gained nothing and cost it up to `MAX_DRAIN_S` before it even asked for its VM.

The marker outlives the restart on purpose: the new daemon starts no held operation until the release has seen it
healthy and ends the drain (`agent-runner operations resume`); should the release take its way back instead, the old
daemon gets the store with the operations still `accepted` and executes each of them once. A marker older than
`MAX_DRAIN_S` no longer holds anything, so a release that stopped halfway never blocks a device for long.

The check and the step to `executing` happen in one transaction under the shared advisory lock `LOCK_SHARED`; the drain
sets the marker under the exclusive `LOCK`. So a drain that counts no executing operation has seen every executor it
counts that started before it, and none of those starts after it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection, Connection

DRAIN_KEY = "operations_drain"
"""Key of the marker in `runner.sync_state`; its value is the UTC time the drain began (`TIME_FORMAT`)."""
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MAX_DRAIN_S = 1200
"""A marker holds operations for at most 20 minutes, within the hub's 30 minutes of an accepted operation."""
LOCK = "SELECT pg_advisory_xact_lock(hashtext('runner.operations.drain'))"
LOCK_SHARED = "SELECT pg_advisory_xact_lock_shared(hashtext('runner.operations.drain'))"
RESUMABLE = frozenset({"test.run", "subagent.request", "subagent.instruct"})
"""Operation types whose executor the next daemon calls again when it finds them `executing`: the VM and the job of a
test run outlive the daemon (`workvm.testrun`), and a subagent's start and instruction are the same step when repeated
(`subagents.controller`, `subagents.turns`)."""
UNHELD = frozenset({"test.run"})
"""Operation types a drain does not hold, each one of `RESUMABLE`: a session that orders a test run gets its test VM at
once, also while a release restarts the runner."""
EXECUTING = (
    "SELECT type, EXTRACT(EPOCH FROM (now() - updated_at))::bigint FROM runner.operation"
    " WHERE state = 'executing' AND type <> ALL(%s) ORDER BY updated_at, id"
)


def holding(value: str | None, now: datetime) -> bool:
    """Whether a marker with this value holds operations at `now`: it began less than `MAX_DRAIN_S` ago. A value that
    is no time holds nothing."""
    if value is None:
        return False
    try:
        began = datetime.strptime(value, TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return False
    return now - began < timedelta(seconds=MAX_DRAIN_S)


async def hold(conn: AsyncConnection[Any], op_type: str, now: datetime) -> bool:
    """In the transaction that would set an operation of `op_type` `executing`: whether a drain holds it (shared lock,
    then the marker). One of `UNHELD` never is, and it waits for no lock."""
    if op_type in UNHELD:
        return False
    await conn.execute(LOCK_SHARED)
    found = await conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (DRAIN_KEY,))
    row = await found.fetchone()
    return holding(None if row is None else str(row[0]), now)


def begin(conn: Connection[Any], now: datetime) -> None:
    """Set the marker to `now` (a drain that runs already starts its time again), under the exclusive lock."""
    with conn.transaction():
        conn.execute(LOCK)
        conn.execute(
            "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (DRAIN_KEY, now.strftime(TIME_FORMAT)),
        )


def end(conn: Connection[Any]) -> bool:
    """Remove the marker; whether there was one."""
    return conn.execute("DELETE FROM runner.sync_state WHERE key = %s", (DRAIN_KEY,)).rowcount > 0


def executing(conn: Connection[Any]) -> list[tuple[str, int]]:
    """`(type, seconds in that state)` of every operation the daemon executes now and a restart would end, oldest
    first; those of `RESUMABLE` go on after it."""
    return [(str(kind), int(seconds)) for kind, seconds in conn.execute(EXECUTING, (sorted(RESUMABLE),))]
