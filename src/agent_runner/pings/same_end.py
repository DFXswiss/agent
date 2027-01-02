"""One end of a subagent's turn, one ping (ADR-4685).

This device gives the ping of such an end the ID of the instruction the turn answered (`subagents.turns.ping_id`). The
hub cannot know that instruction (its parameters are sealed), so the ping its safety net writes for an end nobody told
(`agent_hub.notifications.steps`) has an ID of the hub's own. Kept as two pings, the same end would wake the session
twice. Whichever of the two comes first is the ping of the end:

- `adopt(...)`: the hub lists the end. When this device knows the instruction of the subagent's newest turn and that
  turn is over, the end gets the ping of this device, stored now when it was lost, and `runner.ping.hub_id` keeps the
  hub's ID: the delivery acknowledges both (`journal.ping_delivered`), at once when the session saw the ping before.
  The ping may wake the session again for its whole window, since the hub asks because it was not told. A ping takes one
  ID of the hub: a second one listed for the same subagent (an earlier end) is a ping of its own. An ID of the hub stays
  with the ping that took it: listed again after the subagent got another instruction, it makes no second ping and is
  no end of the newer turn (`_TAKEN`).
- `told(...)`: this device handles the end only after the hub listed it. The listed ping, stored with the hub's ID as
  its own (`hub_id` = `id`), tells that end when it was stored after it, and no second one is made. One stored before
  it tells an earlier end, listed late while the subagent worked again.

A subagent whose parent was an earlier session, and one this device knows no instruction of, keep the hub's ID.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.pings.journal import acknowledge
from agent_runner.pings.send import Pinger, check, pinger_for
from agent_runner.sessions import records
from agent_runner.subagents import instructions, turns
from agent_runner.subagents.extensions import FinishedPing

KIND = turns.KIND
_OVER = (
    "SELECT EXISTS (SELECT 1 FROM runner.session s WHERE s.id = %(child)s AND s.state = ANY(%(final)s))"
    " OR EXISTS (SELECT 1 FROM runner.remote_child r WHERE r.session_id = %(child)s AND r.ended_at IS NOT NULL)"
)
"""Whether the subagent itself ended, here or on another device."""
_TAKEN = (
    "SELECT id <> %(hub)s::uuid FROM runner.ping WHERE id = %(hub)s::uuid"
    " OR (session_id = %(session)s::uuid AND hub_id = %(hub)s::uuid) ORDER BY id = %(hub)s::uuid DESC LIMIT 1"
)
"""The ping that has this ID of the hub: true for one of this device that took it, false for one stored under it."""
_ADOPT = (
    "INSERT INTO runner.ping (id, session_id, kind, ref, hub_id) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE"
    " SET hub_id = EXCLUDED.hub_id, wake = true, created_at = now() WHERE runner.ping.session_id = EXCLUDED.session_id"
    " AND runner.ping.hub_id IS NULL RETURNING delivered_at IS NOT NULL, via"
)
"""The ping of this device takes the hub's ID, once: a ping listed again changes nothing, so its window ends."""
_ENDS = (
    "SELECT i.operation_id::text, COALESCE(i.ended_at, s.ended_at, r.ended_at) FROM runner.subagent_instruction i"
    " LEFT JOIN runner.session s ON s.id = i.child_session_id"
    " LEFT JOIN runner.remote_child r ON r.session_id = i.child_session_id WHERE i.child_session_id = %s"
)
"""The instructions of a subagent, each with the end of its turn, or of the subagent when that cut the turn."""


async def own_id(conn: AsyncConnection[Any], session_id: str, child: str) -> str | None:
    """The ID this device gives the ping of the end of the subagent's newest turn; None when it knows no instruction of
    `session_id` for it, or that turn still runs here."""
    newest = (await instructions.newest(conn, [child])).get(child)
    if newest is None or newest.parent_session_id != session_id:
        return None
    if newest.ended_at is None:
        cursor = await conn.execute(_OVER, {"child": child, "final": sorted(records.FINAL)})
        row = await cursor.fetchone()
        if row is None or not row[0]:
            return None
    return turns.ping_id(child, newest.operation_id)


async def adopt(pinger: Pinger, session: records.LocalSession, child: str, hub_id: str) -> bool:
    """Take the ping `hub_id` the hub lists for the end of the subagent's turn as the one of this device (module
    docstring); False when it is a ping of its own."""
    check(session.id, KIND, None, child, hub_id)
    async with pinger.env.transaction() as conn:
        cursor = await conn.execute(_TAKEN, {"hub": hub_id, "session": session.id})
        taken = await cursor.fetchone()
        if taken is not None:  # false: this device's own ID, or listed before it knew the end (`told`)
            return bool(taken[0])
        own = await own_id(conn, session.id, child)
        if own is None or own == hub_id:
            return False
        cursor = await conn.execute(_ADOPT, (own, session.id, KIND, child, hub_id))
        adopted = await cursor.fetchone()
        if adopted is None:  # it took the ID of another end
            return False
        if adopted[0]:
            await acknowledge(pinger.env, conn, session, hub_id, kind=KIND, via=adopted[1] or "hook")
    pinger.line(f"same_end ping_id={own} hub_id={hub_id} session_id={session.id}")
    return True


async def told(context: Any, ping: FinishedPing) -> bool:
    """Whether the hub listed the end of this turn before this device handled it (module docstring)."""
    pinger = pinger_for(context)
    if pinger is None:
        return False
    child = ping.child_session_id
    async with pinger.env.transaction() as conn:
        cursor = await conn.execute(_ENDS, (child,))
        ends = {turns.ping_id(child, instruction): ended for instruction, ended in await cursor.fetchall()}
        ended = ends.get(ping.ping_id)
        if ended is None:
            return False
        cursor = await conn.execute(
            "SELECT id::text FROM runner.ping WHERE session_id = %s AND kind = %s AND ref = %s AND hub_id = id"
            " AND created_at >= %s LIMIT 1",
            (ping.parent_session_id, KIND, child, ended),
        )
        found = await cursor.fetchone()
    if found is None:
        return False
    pinger.line(f"same_end ping_id={found[0]} session_id={ping.parent_session_id} child={child}")
    return True
