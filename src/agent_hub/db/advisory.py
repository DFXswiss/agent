"""The end of a session-level advisory lock on a pooled connection (to-do 01a2b465-9cb8 of task 01a2a672).

A session-level advisory lock (`pg_advisory_lock`, `pg_try_advisory_lock`) lives as long as the backend of its
connection, not as long as a transaction: the pool's `ROLLBACK` and `reset` of a returned connection
(`agent_hub.db.pool.reset`) leave it held. So when its `pg_advisory_unlock` fails - an error, or `false` because this
session does not hold the lock as it should - a connection given back to the pool as it is keeps the lock until that
connection dies, and every other process waits for it or skips its work meanwhile.

`unlock` is the one way the hub gives such a lock back: when the unlock does not answer `true`, the connection is closed
- the backend ends and the server frees every lock of the session - and the pool opens another one in its place, as
for every broken connection (`agent_hub.db.pool.HubPool.getconn`). The failure is logged at error level with the lock's
key, its owner and the backend; no retry and no fallback. Transaction-level locks (`pg_advisory_xact_lock`,
`pg_try_advisory_xact_lock`) end with their transaction and need none of this.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, LiteralString

from psycopg import pq

LOG = logging.getLogger("agent_hub.db")


def unlock(connection: Any, statement: LiteralString, params: Sequence[Any], *, key: object, owner: str) -> bool:
    """Give back the session-level advisory lock `key` of `owner` with `statement` (a `pg_advisory_unlock` of `params`)
    on `connection`; True when it was given back. Otherwise - the statement raised or did not answer `true` - the
    connection is closed, so the lock ends with its backend and the pool discards the connection, the failure is logged
    at error level, and False is returned; it never raises. A connection idle outside a transaction before the unlock
    is committed after it, so it goes back to the pool as idle as it was; one inside a transaction stays in it."""
    pid = _pid(connection)
    try:
        idle = not connection.autocommit and connection.info.transaction_status == pq.TransactionStatus.IDLE
        row = connection.execute(statement, params).fetchone()
        if idle:
            connection.commit()
    except Exception:
        LOG.error(
            "advisory unlock failed key=%s owner=%s backend=%s: the connection is closed, the lock ends with it",
            key,
            owner,
            pid,
            exc_info=True,
        )
        connection.close()
        return False
    if row is None or row[0] is not True:
        LOG.error(
            "advisory unlock answered %s key=%s owner=%s backend=%s: the connection is closed, the lock ends with it",
            None if row is None else row[0],
            key,
            owner,
            pid,
        )
        connection.close()
        return False
    return True


def _pid(connection: Any) -> int | None:
    """The backend's process ID, known to the client without a round trip; None when it cannot be read."""
    try:
        return int(connection.info.backend_pid)
    except Exception:
        return None
