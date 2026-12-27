"""What a main session would leave behind on this device if its task moved away now (ADR-631 section 3, ADR-072 addendum
2026-12-12).

A checkpoint holds no workspace: files git does not hold stay behind and are lost when the next session of the task is
restored on another device. `holds` therefore answers before a release or a cut (`agent_runner.prompts.release`) with
the hold reasons of the switch to a new golden (`store.checkpoint_holds`, ADR-093 section 1), so a session keeps its
files the same way whether its VM is replaced or its task moves. `kept` answers the same once the decision holds its
locks, as things stand then and without an export."""

from __future__ import annotations

from typing import Any

from agent_runner.contexts import store
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.contexts.env import contexts_for
from agent_runner.sessions.records import LocalSession


async def holds(context: Any, session: LocalSession, *, fresh: bool) -> str | None:
    """Why the session must stay on this device, None when its newest checkpoint is complete or it has nothing to save.
    A due checkpoint is taken first (the caller bounds the time); with `fresh` - a turn runs, so the newest checkpoint
    is older than its work - a new one is taken in any case. One that failed and waits for its next try
    (`Checkpointer`, backoff) is not tried earlier for a move: the hub asks again and again, and each try would count
    towards the last one (`checkpoint.MAX_ATTEMPTS`), after which the session's newest work is in no checkpoint; it
    answers `checkpoint_due`, also with `fresh`. Without an enrolled device nothing holds."""
    env = contexts_for(context)
    if env is None:
        return None
    async with env.sessions.transaction() as conn:
        waits = await store.postponed(conn, session.id, env.now())
        if fresh and not waits:  # a new request would end the backoff of the one that waits (`store.mark_due`)
            await store.mark_due(
                conn,
                session_id=session.id,
                task_id=session.task_id,
                org_id=session.org_id,
                wg_id=session.wg_id,
                at=env.now(),
            )
        due = None if waits else await store.current(conn, session.id)
    if due is not None:
        await Checkpointer(env).take(due)
    return await kept(context, session)


async def kept(context: Any, session: LocalSession) -> str | None:
    """`holds` as the session's checkpoint stands now, without taking one: a turn that ended since made the next one
    due (`checkpoint_due`)."""
    env = contexts_for(context)
    if env is None:
        return None
    async with env.sessions.transaction() as conn:
        return (await store.checkpoint_holds(conn, [session.id]))[session.id]
