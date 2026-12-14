"""Observer of the guest's `session.state` records for a monitor's turn reports (`sessions.extensions` `OBSERVERS`,
ADR-032; ADR-940 section 7, `agent_runner.monitor.turns`): `idle` of a main session marks every prompt of the session
that the guest accepted and whose turn has no end yet ended (`ended_at`, runner migration
`20261212065927_monitor_turn_end`) - a prompt of a person or an agent (`runner.prompt_delivery`, `accepted`) and a
prompt the runner wrote (`runner.platform_prompt`, a monitor's wake among them). It runs in the journal page's
transaction in the guest's order of the records, so a prompt - accepted by the record that started its turn - is
marked at the end of that turn, never at the end of a turn it waited behind.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.sessions.extensions import StateObserver
from agent_runner.sessions.records import LocalSession


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    if body.get("state") != "idle" or session.depth != 0:
        return
    await conn.execute(
        "UPDATE runner.prompt_delivery SET ended_at = now() WHERE session_id = %s AND state = 'accepted'"
        " AND ended_at IS NULL",
        (session.id,),
    )
    await conn.execute(
        "UPDATE runner.platform_prompt SET ended_at = now() WHERE session_id = %s AND accepted_at IS NOT NULL"
        " AND ended_at IS NULL",
        (session.id,),
    )


OBSERVERS = [StateObserver("monitor.turns", observe)]
