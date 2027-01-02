"""U-RUN-contexts: a session that is or was the main orchestrator keeps a mark for good (05-runner.md section 17.6): an
export that began before the pairing stores nothing and answers nothing, nothing that arrives after the orchestrator's
row went makes a checkpoint due, and its rest is reported without waiting for one (ADR-4681 section 8)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.contexts import rest, store
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.terminal import requests as terminal

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import session_id
from .test_checkpoint import AT, due_rows, exports, objects, observe, prepared, turn_start
from .test_orchestrator_session import make_orchestrator
from .test_rest import api, attaches, reports, stored


@pytest.mark.parametrize("case", ["registered", "identical", "moved"])
def test_a_session_that_becomes_the_orchestrator_during_its_export_gets_no_checkpoint(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Red before: the export was allowed when it began, and its archive was stored after the pairing. Neither a new
    object nor its chunks stay, and an archive equal to the one before answers nothing for the workspace."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        other = await ck.pk.add_session(2, task=uuid7())
        if case == "moved":
            await make_orchestrator(env, other, ck.contexts.now())
        if case == "identical":
            await observe(ck, sid, state="idle", at=AT)
            assert await worker.round() == 1
        await observe(ck, sid, state="idle", at=AT)
        before = [obj.object_id for obj in await objects(ck)]
        [due] = await due_rows(ck)
        export = ck.guest.export_context

        async def paired_meanwhile(sid_: str, write: Any, **limits: Any) -> None:
            await export(sid_, write, **limits)
            if case != "moved":
                await make_orchestrator(env, sid_, ck.contexts.now())
                return
            async with env.pool.connection() as conn:
                parked = await orchestrator_store.get(conn, other)
                assert parked is not None
                await orchestrator_store.move(conn, parked, sid_, ck.contexts.now())

        monkeypatch.setattr(ck.guest, "export_context", paired_meanwhile)
        assert await worker.take(due) == "dropped"
        assert [obj.object_id for obj in await objects(ck)] == before
        cached = {path.name for path in ck.contexts.cache.root.iterdir()} - {"blobs"}
        assert cached == set(before)
        assert await stored(ck, sid) == ("dropped", None)
        assert any("orchestrator_session outcome=dropped" in line for line in ck.lines)

    run(rig, body)


def test_a_checkpoint_waits_for_a_pairing_under_way_before_it_is_stored(rig: Rig) -> None:
    """The pairing and the checkpoint write the same row first, so one of them comes after the other."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        await observe(ck, sid, state="idle", at=AT)

        async def storable() -> bool:
            async with env.pool.connection() as conn, conn.transaction():
                return await store.storable(conn, sid)

        assert await storable()
        async with env.pool.connection() as conn, conn.transaction():
            await orchestrator_store.register(conn, sid, session_id(9), ck.contexts.now())
            asked = asyncio.create_task(storable())
            await asyncio.sleep(0.2)
            assert not asked.done()
        assert not await asked

    run(rig, body)


@pytest.mark.parametrize("late", ["stopped", "terminal", "expired"])
def test_a_session_that_was_the_orchestrator_is_never_due_again(rig: Rig, late: str) -> None:
    """Red before: once the orchestrator's row was deleted nothing marked its session, so a late `stopped` of the
    guest, a terminal counted as the session stops or an upload the hub expired made its checkpoint due."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 1  # from before the pairing
        [old] = await objects(ck)
        await make_orchestrator(env, sid, ck.contexts.now())
        async with env.pool.connection() as conn:
            await orchestrator_store.forget(conn, sid)
        if late == "stopped":
            await observe(ck, sid, state="stopped", at=AT)
        elif late == "terminal":
            assert await terminal.hold(env.context, sid) == 1
        else:
            assert await worker._expired(old, "not_found") == "expired"
        for _ in range(2):  # the first round may see that the terminal is gone
            await rest.round(ck.contexts)
        assert await env.rows("SELECT due_at FROM runner.context_session") == [(None,)]
        assert await worker.round() == 0
        assert exports(ck) == 1

    run(rig, body)


def test_an_answer_from_before_a_turn_of_the_orchestrator_does_not_count(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the end of an orchestrator's turn makes no request, so the answer of an export that began before the
    pairing counted for the files that turn changed, and the hub could close the task. No terminal takes part."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        [due] = await due_rows(ck)

        async def works_meanwhile(sid_: str, _write: Any, **_limits: Any) -> None:
            await make_orchestrator(env, sid_, ck.contexts.now())
            await turn_start(ck, sid_)
            await observe(ck, sid_, state="idle", at=AT)
            raise GuestRefused("context_export", 409, "state_conflict", cause="workspace_clean")

        monkeypatch.setattr(ck.guest, "export_context", works_meanwhile)
        assert await Checkpointer(ck.contexts).take(due) == "dropped"
        assert (await stored(ck, sid))[1] is None
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False)]

    run(rig, body)


@pytest.mark.parametrize("opened", [False, True])
def test_the_rest_of_an_orchestrator_waits_for_no_checkpoint(rig: Rig, *, opened: bool) -> None:
    """Red before: a request still due from before the pairing is never taken, and the report waited for it until the
    orchestrator's row went - also after a terminal the runner saw end (`opened`)."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        if opened:
            assert await terminal.hold(env.context, sid) == 1
        await make_orchestrator(env, sid, ck.contexts.now())
        if opened:
            assert await rest.round(ck.contexts) == 0  # it sees that the terminal is gone
        assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0
        assert await reports(ck) == [("unknown", False)]
        assert await attaches(ck) == [int(opened)]
        assert await due_rows(ck) == []

    run(rig, body)
