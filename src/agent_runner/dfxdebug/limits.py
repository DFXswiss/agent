"""How often and how many `dfx.debug` queries run (ADR-110 section 6; the runner's pre-check).

Every query signs in at the DFX API with the owner's Debug account and may return up to 10 000 production rows, so the
runner bounds the queries of one sign-in - the task owner's, over every session of the owner on this device, whether a
session asks through the tool `dfx_debug` or through `request_operation`:

- **at once**: at most `MAX_RUNNING` admitted queries are open (`received`, `accepted`, `executing`);
- **per minute**: at most `MAX_PER_MINUTE` queries were admitted in the last `WINDOW_SECONDS`; an admitted query the hub
  refused later (`rejected`, `denied`) or that expired before it ran does not count.

Admission is decided one query at a time per owner: the check takes a transaction lock on the owner
(`pg_advisory_xact_lock`), counts the owner's admitted queries - in whatever order they were created or committed - and
marks the query admitted (`runner.operation.dfx_admitted_at`, migration 0047) in the same transaction, so a query
checked later always sees every query admitted before it. Only a query that passed the access check and this check is
admitted: a query the guest refused (`local_error`), the access check refused (`rights_denied`, ...) or this check
refused never counts, also while it waits for the hub's decision; neither does an admitted query refused afterwards
(`checked.error`, e.g. `size_exceeded`). A query checked again (after a restart) that is admitted already passes
without counting itself.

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
NOT_COUNTED = ("rejected", "denied", "expired")
RUNNING = (
    f"At most {MAX_RUNNING} DFX debug queries of the task owner run at once; wait for the open ones to finish, then"
    " ask again."
)
TOO_MANY = (
    f"At most {MAX_PER_MINUTE} DFX debug queries of the task owner per minute; wait a minute, then ask again, and"
    " prefer fewer queries with count aggregates or a larger limit."
)

LOCK = "SELECT pg_advisory_xact_lock(hashtext('runner.dfx.debug'), hashtext(%s))"
ADMITTED = "SELECT dfx_admitted_at IS NOT NULL FROM runner.operation WHERE id = %s"
COUNTS = (
    "SELECT count(*) FILTER (WHERE o.state = ANY(%(open)s)),"
    " count(*) FILTER (WHERE o.dfx_admitted_at > now() - make_interval(secs => %(window)s)"
    " AND NOT o.state = ANY(%(not_counted)s))"
    " FROM runner.operation o JOIN runner.session s ON s.id = o.session_id"
    " WHERE o.type = %(type)s AND s.credential_owner = %(owner)s AND o.id <> %(id)s"
    " AND o.dfx_admitted_at IS NOT NULL AND o.local_error IS NULL AND NOT coalesce(o.checked ? 'error', false)"
)
ADMIT = "UPDATE runner.operation SET dfx_admitted_at = now() WHERE id = %s AND dfx_admitted_at IS NULL"


async def check(context: Any, operation: Any, session: Any) -> None:
    """Admit the operation, or refuse it when the owner's admitted queries already reach a bound (module
    docstring)."""
    owner = str(session.owner_id)
    async with store_session(context.pool) as conn, conn.transaction():
        await conn.execute(LOCK, (owner,))
        cursor = await conn.execute(ADMITTED, (operation.id,))
        found = await cursor.fetchone()
        if found is not None and found[0]:
            return
        cursor = await conn.execute(
            COUNTS,
            {
                "open": list(OPEN),
                "not_counted": list(NOT_COUNTED),
                "window": WINDOW_SECONDS,
                "type": TYPE,
                "owner": owner,
                "id": operation.id,
            },
        )
        row = await cursor.fetchone()
        running, recent = (int(row[0]), int(row[1])) if row is not None else (0, 0)
        if running >= MAX_RUNNING:
            raise CheckFailed("limit_exceeded", message=RUNNING)
        if recent >= MAX_PER_MINUTE:
            raise CheckFailed("limit_exceeded", message=TOO_MANY)
        await conn.execute(ADMIT, (operation.id,))
