"""U-RUN-contexts: a session that had ended when an update noted an open terminal on it is reported as unknown and never
asked for a checkpoint because of that terminal (runner migration `20270102042221_ended_session_terminal`, ADR-4681
section 8)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_runner.contexts import rest
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.store.migrate import MIGRATIONS_DIR

from ..prompts.kit import run
from ..reconcile.rig import Rig
from .test_checkpoint import AT, due_rows, exports, observe, prepared
from .test_rest import api, reports, says

STEP = MIGRATIONS_DIR / "20270102042221_ended_session_terminal.sql"


@pytest.mark.parametrize("asked", [False, True])
def test_an_ended_session_is_reported_as_unknown_and_not_asked(rig: Rig, *, asked: bool) -> None:
    """Red before: the round took the noted terminal for gone and the session got a checkpoint. `asked`: a round of an
    earlier update made that request already."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state="idle", at=AT)
        await observe(ck, sid, state="stopped", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("git", False)]
        now = ck.contexts.now()
        async with env.pool.connection() as conn:  # as `20270101120500_terminal_attaches` left an ended session
            await conn.execute(
                "UPDATE runner.schema_version SET applied_at = %s WHERE version = 20270101120500", (now,)
            )
            await conn.execute("UPDATE runner.session SET ended_at = %s WHERE id = %s", (now - timedelta(hours=1), sid))
            await conn.execute("UPDATE runner.context_session SET terminal_open = true, rest_reported = NULL")
        if asked:
            assert await rest.round(ck.contexts) == 0
            assert len(await due_rows(ck)) == 1
        async with env.pool.connection() as conn:
            await conn.execute(STEP.read_bytes())
        assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0
        assert await reports(ck) == [("git", False), ("unknown", False)]
        assert await due_rows(ck) == []
        assert await worker.round() == 0
        assert exports(ck) == 0

    run(rig, body)
