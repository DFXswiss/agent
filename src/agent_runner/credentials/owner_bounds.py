"""How often and how many queries one task owner's credential runs (ADR-110 section 6, ADR-440 section 5; the
runner's pre-check of `dfx.debug` and `loki.query`).

Each query with a task owner's own credential reaches a production service on that person's account, so the runner
bounds the queries of one operation type per owner, over every session of the owner on this device (`Bound`):

- **at once**: at most `max_running` admitted queries are open (`received`, `accepted`, `executing`);
- **per minute**: at most `max_per_minute` queries were admitted in the last `WINDOW_SECONDS`; an admitted query the
  hub refused later (`rejected`, `denied`) or that expired before it ran does not count.

Admission is decided one query at a time per owner and type: `admit` takes a transaction lock on both
(`pg_advisory_xact_lock`, `lock(type)`), counts the owner's admitted queries of the type - in whatever order they were
created or committed - and marks the query admitted (`runner.operation.dfx_admitted_at`, migration 0046: the column
of the first type, shared by every type, counted per type) in the same transaction, so a query checked later always
sees every query admitted before it. Only a query that passed the access check and this check is admitted: a query
the guest refused (`local_error`), the access check refused (`rights_denied`, ...) or this check refused never counts,
also while it waits for the hub's decision; neither does an admitted query refused afterwards (`checked.error`, e.g.
`size_exceeded`). A query checked again (after a restart) that is admitted already passes without counting itself.

A query over a bound is refused with `limit_exceeded` and the type's sentence that says what to do (E-05); nothing
reaches the service.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.db import session as store_session

WINDOW_SECONDS = 60
OPEN = ("received", "accepted", "executing")
NOT_COUNTED = ("rejected", "denied", "expired")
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


@dataclass(frozen=True)
class Bound:
    """The bounds of one operation type and the sentences of its refusals."""

    op_type: str
    max_running: int
    max_per_minute: int
    running: str
    too_many: str


def lock(op_type: str) -> str:
    """The statement that locks the admission of `op_type` (a constant of the code, `[a-z_.]` only) for one owner
    (the owner is its parameter)."""
    return f"SELECT pg_advisory_xact_lock(hashtext('runner.{op_type}'), hashtext(%s))"


async def admit(context: Any, operation: Any, session: Any, bound: Bound) -> None:
    """Admit the operation, or refuse it when the owner's admitted queries of its type already reach a bound (module
    docstring)."""
    owner = str(session.owner_id)
    async with store_session(context.pool) as conn, conn.transaction():
        await conn.execute(lock(bound.op_type), (owner,))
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
                "type": bound.op_type,
                "owner": owner,
                "id": operation.id,
            },
        )
        row = await cursor.fetchone()
        running, recent = (int(row[0]), int(row[1])) if row is not None else (0, 0)
        if running >= bound.max_running:
            raise CheckFailed("limit_exceeded", message=bound.running)
        if recent >= bound.max_per_minute:
            raise CheckFailed("limit_exceeded", message=bound.too_many)
        await conn.execute(ADMIT, (operation.id,))
