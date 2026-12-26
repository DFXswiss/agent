"""A connection for a test's own statements, outside the hub's pool (`seeding`).

The statement guard (`tests/platform/hub/statement_budget.py`) times every statement on a connection of the hub's pool
(`agent_hub.db.pool.open_pool`, `agent_hub.http.timing.TimedCursor`), whoever runs it: a test that seeds its scene or
prepares a step with its own SQL on such a connection makes that SQL a statement the guard counts, and a heavy seed
fails the test although no hub code ran it. A test's own statements therefore run here: on a connection of its own, with
the same role and database as the pool's (`kwargs` of the pool), never lent by the pool and never timed. Code of the
hub never runs here, so nothing the guard must see is hidden (the guard itself is unchanged)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg


@contextmanager
def seeding(pool: Any) -> Iterator[psycopg.Connection[Any]]:
    """A connection with the role and database of the hub's `pool`, outside it: one transaction, committed when the
    block ends without an error, rolled back otherwise, then closed. The served hub's pool names its `lane` beside the
    parameters of the connection (`agent_hub.db.opener.ServedConnection`), which PostgreSQL does not know."""
    with psycopg.connect(**{name: value for name, value in pool.kwargs.items() if name != "lane"}) as connection:
        yield connection
