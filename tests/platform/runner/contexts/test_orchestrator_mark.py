"""U-RUN-contexts: a session that is or was the main orchestrator keeps a mark for good (05-runner.md section 17.6): an
export that began before the pairing stores nothing and answers nothing, nothing that arrives after the orchestrator's
row went makes a checkpoint due, and its rest is reported without waiting for one (ADR-4681 section 8)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.contexts import leaving, rest, store, vm_retire
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.taskwipe import wipe
from agent_runner.terminal import requests as terminal

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import TASK, WG, session_id
from .kit import accept
from .test_checkpoint import AT, due_rows, exports, objects, observe, prepared, turn_start
from .test_orchestrator_session import make_orchestrator
from .test_rest import api, attaches, reports, says, stored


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


@pytest.mark.parametrize("paired", [False, True])
def test_an_export_that_ends_after_the_wipe_of_its_task_stores_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, *, paired: bool
) -> None:
    """Red before: the wipe deletes the session's row and its mark of an orchestrator (`paired`), so nothing spoke
    against the checkpoint, and the conversation of a deleted task was stored again and waited for its upload."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        await observe(ck, sid, state="idle", at=AT)
        [due] = await due_rows(ck)
        export = ck.guest.export_context

        async def wiped_meanwhile(sid_: str, write: Any, **limits: Any) -> None:
            await export(sid_, write, **limits)
            if paired:
                await make_orchestrator(env, sid_, ck.contexts.now())
            async with env.pool.connection() as conn, conn.transaction():
                ids = await wipe.collect(conn, TASK)
                assert await wipe.delete_rows(conn, ids.all, TASK) > 0

        monkeypatch.setattr(ck.guest, "export_context", wiped_meanwhile)
        assert await Checkpointer(ck.contexts).take(due) == "dropped"
        assert await objects(ck) == []
        assert {path.name for path in ck.contexts.cache.root.iterdir()} <= {"blobs"}
        assert await env.rows("SELECT 1 FROM runner.context_session") == []
        assert any("session_gone outcome=dropped" in line for line in ck.lines)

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


def test_a_failed_takeover_leaves_no_request_and_holds_the_files_of_later_turns(rig: Rig) -> None:
    """Red before: the mark is written before the guest takes the state, and when that fails the session works on with
    no row of an orchestrator. Its request stayed due for good, and the `git` of its last checkpoint stayed the answer
    for turns that make no request, so a switch to a new golden deleted their files with the VM."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        fresh = await ck.pk.add_session(2, task=uuid7())
        worker = Checkpointer(ck.contexts)
        vm = await ck.pk.vm()

        async def holds() -> Any:
            return await vm_retire.checkpoints(env.context, vm, [sid, fresh])

        await accept(env, sid)
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 1
        assert await holds() == {sid: None, fresh: None}
        await observe(ck, sid, state="idle", at=AT)  # due again when the takeover begins
        async with env.pool.connection() as conn:
            assert await store.pending(conn, sid)
            await orchestrator_store.mark(conn, sid, ck.contexts.now())
            await orchestrator_store.mark(conn, fresh, ck.contexts.now())
        assert await env.rows("SELECT due_at FROM runner.context_session") == [(None,)] * 2
        await turn_start(ck, sid)
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 0
        # the one that never worked has nothing to lose
        assert await holds() == {sid: "workspace_incomplete", fresh: None}
        assert await leaving.kept(env.context, await ck.pk.session(sid)) == "workspace_incomplete"

    run(rig, body)


def test_a_request_marked_while_the_session_becomes_the_orchestrator_holds_nothing(rig: Rig) -> None:
    """A mark that waits for the session's row does not see the mark of the orchestrator written meanwhile, so its
    request stands afterwards: nobody waits for it."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)

        async def request() -> None:
            async with env.pool.connection() as conn, conn.transaction():
                await store.mark_due(
                    conn, session_id=sid, task_id=TASK, org_id=str(ck.pk.kit.guest.org_id), wg_id=WG,
                    at=ck.contexts.now(),
                )  # fmt: skip

        async with env.pool.connection() as conn, conn.transaction():
            await orchestrator_store.mark(conn, sid, ck.contexts.now())
            late = asyncio.create_task(request())
            await asyncio.sleep(0.2)
            assert not late.done()
        await late
        [(due_at,)] = await env.rows("SELECT due_at FROM runner.context_session")
        assert due_at is not None
        async with env.pool.connection() as conn:
            assert not await store.pending(conn, sid)
            cur = await conn.execute(dict(wipe.GATES)["checkpoint"], {"task": TASK})
            assert await cur.fetchone() is None
        assert await due_rows(ck) == []
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False)]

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


@pytest.mark.parametrize("rested", [False, True])
def test_a_session_paired_before_its_first_request_is_reported_at_its_first_rest(rig: Rig, *, rested: bool) -> None:
    """Red before: the pairing wrote no row for a session that was never due, and nothing makes one later. So the end of
    its turn was not noted, and its rest was never reported. No terminal takes part. `rested`: it was idle already when
    it was paired."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle" if rested else "working")
        api(ck, rest.BOUND_API)
        await make_orchestrator(env, sid, ck.contexts.now())
        if not rested:
            assert await rest.round(ck.contexts) == 0  # it works
            await observe(ck, sid, state="idle", at=AT)
        assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0
        assert await reports(ck) == [("unknown", False)]
        assert await attaches(ck) == [0]
        assert await due_rows(ck) == []

    run(rig, body)


@pytest.mark.parametrize("case", ["not reported", "reported", "ended", "before the update"])
def test_a_clean_answer_from_before_the_pairing_is_not_reported(rig: Rig, case: str) -> None:
    """Red before: the pairing left the answer of the session's last checkpoint in place, and the next round reported
    it, or let the `git` it had reported stand, although the session went on as the orchestrator. `ended`: the
    orchestrator's row is gone and only the lasting mark is left. `before the update`: an export of the runner before
    answered after the pairing, so the row of a marked session still holds its `git`."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        if case == "reported":
            assert await rest.round(ck.contexts) == 1
        await make_orchestrator(env, sid, ck.contexts.now())
        if case == "ended":
            async with env.pool.connection() as conn:
                await orchestrator_store.forget(conn, sid)
        if case == "before the update":
            await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0
        assert await reports(ck) == [*([("git", False)] if case == "reported" else []), ("unknown", False)]
        assert await due_rows(ck) == []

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
