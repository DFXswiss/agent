"""HOT-40: a session's read - the read and its audit - never waits for a connection of the writers.

The daemon's pool has a write part and a read lane (`store.pool.open_store`). Every connection of the write part is
taken here; a forwarded read through the real controller (`Subagents._query`, the guest's pending answer included)
must be answered and recorded while they stay taken. Before HOT-40 the read's audit took a writer connection and
waited for the pool's timeout (`PoolTimeout`, `query_unanswered`: the session got no answer). No duration is judged
(ADR-3753): a read or an audit that needs a writer connection gets `PoolTimeout` here, and the controller logs it.
"""

from __future__ import annotations

import asyncio
import io
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.store.pool import open_store, reader

from ..reconcile.rig import Rig
from .kit import run
from .test_completion import setup, working_child

POOL_TIMEOUT_S = 3.0


def test_a_read_and_its_audit_never_wait_for_a_writer_connection(rig: Rig) -> None:
    async def body(env: Any) -> None:
        await env.context.pool.close()
        pool = await open_store(rig.dsn, 8, log=io.StringIO())
        pool.timeout = POOL_TIMEOUT_S
        reader(pool).timeout = POOL_TIMEOUT_S
        env.context.pool = pool
        found = await setup(env)
        parent, child = await working_child(found)
        row = await found.ops.vm()
        session = await found.stored(parent)
        before = len(found.guest_answers())
        taken = [await pool.getconn() for _ in range(pool.max_size)]  # the writers hold every write connection
        try:
            task = found.controller.spawn_query(row, session, uuid7(), "get_subagent_result", {"session_id": child})
            assert task is not None
            await task
            # the answer may come before its audit is stored (`RECORD_WAIT_S`): the audit ends here as well
            await asyncio.gather(*found.controller.records, return_exceptions=True)
        finally:
            for conn in taken:
                await pool.putconn(conn)
        assert len(found.guest_answers()) == before + 1
        audits = [a for a in await env.audits() if a["action"] == "read.session.get_subagent_result"]
        assert audits
        waited = ("query_failed", "query_unanswered", "query_audit_failed")
        assert not [line for line in found.lines if any(name in line for name in waited)]

    run(rig, body)
