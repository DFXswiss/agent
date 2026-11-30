"""How often and how many `dfx.debug` queries run (ADR-110 section 6; the runner's pre-check).

Every query signs in at the DFX API with the owner's Debug account and may return up to 10 000 production rows, so the
runner bounds the queries of one sign-in - the task owner's, over every session of the owner on this device, whether a
session asks through the tool `dfx_debug` or through `request_operation`:

- **at once**: at most `MAX_RUNNING` queries are open (`received`, `accepted`, `executing`); the queries that arrived
  first count, so of several that arrive together the first `MAX_RUNNING` pass and the others are refused - without a
  lock, the order of arrival (`created_at`, then the ID) decides;
- **per minute**: at most `MAX_PER_MINUTE` queries arrived in the last `WINDOW_SECONDS`; refused ones (`rejected`,
  `denied`) do not count, so a refused query never blocks the next one.

A query over a bound is refused with `limit_exceeded` and a sentence that says what to do (E-05); nothing reaches the
DFX API.
"""

from __future__ import annotations

from typing import Any

from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.db import session as store_session

TYPE = "dfx.debug"
MAX_RUNNING = 2
MAX_PER_MINUTE = 20
WINDOW_SECONDS = 60
OPEN = ("received", "accepted", "executing")
REFUSED = ("rejected", "denied")
RUNNING = (
    f"At most {MAX_RUNNING} DFX debug queries of the task owner run at once; wait for the open ones to finish, then"
    " ask again."
)
TOO_MANY = (
    f"At most {MAX_PER_MINUTE} DFX debug queries of the task owner per minute; wait a minute, then ask again, and"
    " prefer fewer queries with count aggregates or a larger limit."
)

EARLIER = (
    "SELECT count(*) FILTER (WHERE o.state = ANY(%(open)s)),"
    " count(*) FILTER (WHERE o.created_at > %(created)s - make_interval(secs => %(window)s)"
    " AND NOT o.state = ANY(%(refused)s))"
    " FROM runner.operation o JOIN runner.session s ON s.id = o.session_id"
    " WHERE o.type = %(type)s AND s.credential_owner = %(owner)s"
    " AND (o.created_at, o.id) < (%(created)s, %(id)s)"
)


async def check(context: Any, operation: Any, session: Any) -> None:
    """Refuse the operation when the owner's earlier queries already reach a bound (module docstring)."""
    async with store_session(context.pool) as conn:
        cursor = await conn.execute(
            EARLIER,
            {
                "open": list(OPEN),
                "refused": list(REFUSED),
                "window": WINDOW_SECONDS,
                "type": TYPE,
                "owner": session.owner_id,
                "id": operation.id,
                "created": operation.created_at,
            },
        )
        row = await cursor.fetchone()
    running, recent = (int(row[0]), int(row[1])) if row is not None else (0, 0)
    if running >= MAX_RUNNING:
        raise CheckFailed("limit_exceeded", message=RUNNING)
    if recent >= MAX_PER_MINUTE:
        raise CheckFailed("limit_exceeded", message=TOO_MANY)
