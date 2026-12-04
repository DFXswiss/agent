"""Drain of the operation pipeline before a planned restart of the daemon (runbooks/platform-release.md).

A restart ends every operation the daemon executes at that moment: the next daemon finds it `executing` and fails it
`timeout` (`pipeline.Pipeline.process`), because an executor is never run twice. A release therefore drains first:
`agent-runner operations drain` sets the marker `DRAIN_KEY` in `runner.sync_state` and waits until no operation is
`executing` any more. While the marker is set the pipeline starts no executor (`Pipeline.process`): an accepted
operation stays `accepted` and the next daemon executes it - the hub expires an accepted operation only after 30
minutes (`pipeline.ACCEPTED_EXPIRY_S`). Registration, duplicates and answers go on as before. Every daemon start
removes the marker (`lifecycle._serve`), so a drain never outlives the restart it prepared; `agent-runner operations
resume` removes it when a release stops before the restart.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection, Connection

DRAIN_KEY = "operations_drain"
"""Key of the marker in `runner.sync_state`; its value is the UTC time the drain began."""
EXECUTING = (
    "SELECT type, EXTRACT(EPOCH FROM (now() - updated_at))::bigint FROM runner.operation"
    " WHERE state = 'executing' ORDER BY updated_at, id"
)


async def draining(conn: AsyncConnection[Any]) -> bool:
    """Whether the marker is set (the pipeline starts no executor)."""
    found = await conn.execute("SELECT 1 FROM runner.sync_state WHERE key = %s", (DRAIN_KEY,))
    return await found.fetchone() is not None


async def clear(conn: AsyncConnection[Any]) -> None:
    """Remove the marker (every daemon start)."""
    await conn.execute("DELETE FROM runner.sync_state WHERE key = %s", (DRAIN_KEY,))


def begin(conn: Connection[Any], at: str) -> None:
    """Set the marker; a drain that runs already keeps the time it began."""
    conn.execute(
        "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING", (DRAIN_KEY, at)
    )


def end(conn: Connection[Any]) -> bool:
    """Remove the marker; whether there was one."""
    return conn.execute("DELETE FROM runner.sync_state WHERE key = %s", (DRAIN_KEY,)).rowcount > 0


def executing(conn: Connection[Any]) -> list[tuple[str, int]]:
    """`(type, seconds in that state)` of every operation the daemon executes now, oldest first."""
    return [(str(kind), int(seconds)) for kind, seconds in conn.execute(EXECUTING)]
