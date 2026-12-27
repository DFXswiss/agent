"""The reads of a `subagent.request` planned ahead on every connection the hub warms (V33 of the hub call inventory,
ADR-1191).

The registration of a `subagent.request` (`agent_hub.operations.register`) runs about a hundred statements: it places
the child and decides its model access. PostgreSQL planned each of them anew in every request, and planning took longer
than running them: about 14 ms of a request at a thousand candidates, the parsing not counted, where most of these reads
run in less than 0.1 ms. No single statement is slow; the sum brought the request over 100 ms.

`prepare` reads them once on a new connection before it is lent (`agent_hub.db.pool.configure_warm`), as
`agent_hub.device.rehearsal` does with the device state: with the hub's own functions, for IDs nobody has, so they find
no row and send the texts and parameter types the requests send. What stays are the connection's prepared statements
and their plans. The registration asks for these plans (`KEEP_PLANS`): one plan per statement for all values.

- It reads only: one read-only transaction with a bound on each statement and on the wait for a lock.
- It never keeps a connection from opening: after a failure the statements are planned in the requests, as before, and
  one line names the error by its class and SQLSTATE alone, because a message can hold a value.
- A transaction that rolls back undoes it for its connection (`psycopg` then drops every prepared statement); the
  requests plan for themselves there until psycopg prepares the statements again.
- Only the reads whose planning is a measurable part of the request are here. `test_registration_rehearsal.py` fails
  when a request sends one of these texts with other types, which would plan it anew, and when it no longer sends one
  of them - but for the reads of `access.rehearse`, which the test leaves out of this second check, because most of
  them decide among an organization's subscriptions and the test's organization has none: another text of theirs goes
  unnoticed there.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, LiteralString
from uuid import uuid4

import psycopg

from agent_hub.attention import store as attention
from agent_hub.capacity import marks
from agent_hub.db.kept import every_list
from agent_hub.db.pool import prepared_at_first_use
from agent_hub.models import access
from agent_hub.operations import placement
from agent_hub.profiles import store as profiles
from agent_hub.sessions import rows

LOG = logging.getLogger("agent_hub.db")
KEEP_PLANS: LiteralString = (
    "SELECT pg_catalog.set_config('plan_cache_mode', 'force_generic_plan', true),"
    " pg_catalog.set_config('jit', 'off', true)"
)
"""The settings of the registration's transaction, one statement that goes out in its pipeline; both end with the
transaction. As in `agent_hub.device.routes.STATE_SNAPSHOT`: by itself PostgreSQL plans the first five uses of a
prepared statement for their values, and a few that stay dearer in its estimate at every use; and compiling a plan takes
longer than these reads do."""
BEGIN: LiteralString = (
    "SET TRANSACTION READ ONLY; SET LOCAL jit = off; SET LOCAL plan_cache_mode = force_generic_plan;"
    " SET LOCAL lock_timeout = '10ms'; SET LOCAL statement_timeout = '90ms'"
)
"""The first command of the rehearsal's transaction: the settings of the requests, and the bounds of the warm-up
(`agent_hub.db.pool.WARM_LOCK_TIMEOUT`) and of every statement of the hub (ADR-1191)."""


def prepare(connection: psycopg.Connection[Any]) -> None:
    """Prepare the reads on an idle connection and leave it idle (module docstring). An error is only written,
    unless the connection broke: then it is raised, and the pool opens another one."""
    unknown, now = uuid4(), datetime.now(UTC)
    try:
        with prepared_at_first_use(connection), every_list(), connection.transaction():
            connection.execute(BEGIN, prepare=False)  # several commands, which nothing prepares
            marks.moving(connection, unknown)
            profiles.effective_many(connection, [unknown])
            placement.rehearse(connection, unknown, now)
            access.rehearse(connection, unknown, now)
            rows.session_frames(connection, [unknown])
            rows.tasks_json(connection, [unknown])
            attention.rehearse(connection, unknown, now)
    except Exception as error:
        if connection.closed:
            raise
        state = getattr(error, "sqlstate", None) or "-"
        LOG.warning("rehearsal of a registration's reads failed: %s:%s", type(error).__name__, state)
