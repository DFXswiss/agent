"""Observer of the guest's `session.state` records for the wake of a ping (`sessions.extensions` `OBSERVERS`, ADR-032;
ADR-4685 section 4): `prompt_accepted` of the prompt that wakes the session for a ping (`wake.wake_id`) delivers that
ping, since the prompt itself names what ended.

The guest journals `ping.delivered` only for a ping it holds, and it need not hold this one: the ping was sent to the VM
the session had before, or the session was resumed for the wake before the ping was sent. Without this the hub would ask
again for an end the session works on, and then report it as undelivered.

It runs in the journal page's transaction. A ping the guest delivers as well, before or after, is acknowledged once.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.pings import wake
from agent_runner.pings.journal import deliver
from agent_runner.sessions.extensions import StateObserver
from agent_runner.sessions.records import LocalSession


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    prompt_id = body.get("prompt_id")
    if body.get("state") != "prompt_accepted" or not isinstance(prompt_id, str) or session.depth != 0:
        return
    cursor = await conn.execute(
        "SELECT id::text FROM runner.ping WHERE session_id = %s AND delivered_at IS NULL", (session.id,)
    )
    for (ping_id,) in await cursor.fetchall():
        if wake.wake_id(ping_id) == prompt_id:
            await deliver(journal.env, conn, session, ping_id, via="hook")


OBSERVERS = [StateObserver("pings.wake", observe)]
