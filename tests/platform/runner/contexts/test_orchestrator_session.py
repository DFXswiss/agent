"""U-RUN-contexts: a session of the main orchestrator never becomes due for a context checkpoint (05-runner.md section
17.6, ADR-082 section 6.6): neither from its states, nor periodically, nor when its VM goes away, and a checkpoint that
was due before it became the orchestrator is not taken."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.contexts import rest, store, vm_retire
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.store.migrate import MIGRATIONS_DIR

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import TASK, WG, session_id
from .test_checkpoint import AT, due_rows, objects, objects_due, observe, prepared, turn_start
from .test_rest import api


async def make_orchestrator(env: Any, sid: str, at: Any) -> None:
    async with env.pool.connection() as conn:
        await orchestrator_store.register(conn, sid, session_id(9), at)


async def updated(conn: Any) -> None:
    """The store of the runner before meets the migrations of this update."""
    await conn.execute("ALTER TABLE runner.session DROP COLUMN was_orchestrator")
    for name in ("20270101234653_rest_modes_proof", "20270102052000_session_was_orchestrator"):
        await conn.execute((MIGRATIONS_DIR / f"{name}.sql").read_bytes())


@pytest.mark.parametrize(("way", "asked"), [("never", 1), ("forget", 0), ("move", 0)])
def test_a_request_dropped_before_the_pairing_is_not_made_again(rig: Rig, way: str, asked: int) -> None:
    """The row of an orchestrator ends with its session (`forget`) or goes over to the next one (`move`). Red before for
    `move`: the old `dropped` stayed, and an ended session with it is asked again while its VM runs."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        await observe(ck, sid, state="idle", at=AT)
        vm = await ck.pk.vm()
        now = ck.contexts.now()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (vm.id,))
            await conn.execute(
                "UPDATE runner.context_session SET due_at = NULL, workspace_state = NULL, checkpoint_state = 'dropped',"
                " last_at = %s WHERE session_id = %s",
                (now - rest.AGAIN, sid),
            )
        if way != "never":
            await make_orchestrator(env, sid, now)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))
            if way == "forget":
                await orchestrator_store.forget(conn, sid)
            elif way == "move":
                parked = orchestrator_store.Pairing(sid, session_id(9), "handed_over")
                await orchestrator_store.move(conn, parked, session_id(8), now)
            assert await store.mark_unanswered(conn, at=now, after=rest.AGAIN) == asked
        assert [row.session_id for row in await objects_due(ck, vm.id)] == [sid] * asked

    run(rig, body)


@pytest.mark.parametrize(("way", "asked"), [("never", 1), ("forget", 0), ("move", 0), ("restored", 0)])
def test_a_request_dropped_after_the_pairing_ended_is_not_made_again(rig: Rig, way: str, asked: int) -> None:
    """A request listed before the pairing is still being carried out while the pairing ends, and is dropped only then.
    Red before for `forget` and `move`: nothing said any more that the session was the orchestrator, and the hourly
    round asked for its conversation. `restored`: an update failed, the runner before went on with the restored store
    and ended the pairing without a mark; the next update runs the migrations on that store."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        await observe(ck, sid, state="idle", at=AT)
        vm = await ck.pk.vm()
        [due] = await due_rows(ck)
        now = ck.contexts.now()
        if way != "never":
            await make_orchestrator(env, sid, now)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (vm.id,))
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))
            if way == "forget":
                await orchestrator_store.forget(conn, sid)
            elif way == "move":
                parked = orchestrator_store.Pairing(sid, session_id(9), "handed_over")
                await orchestrator_store.move(conn, parked, session_id(8), now)
            elif way == "restored":  # what the runner before did
                await conn.execute("UPDATE runner.context_session SET due_at = NULL WHERE session_id = %s", (sid,))
                await conn.execute("DELETE FROM runner.orchestrator WHERE session_id = %s", (sid,))
            await store.drop_due(conn, sid, due_seq=due.due_seq, at=now - rest.AGAIN)
            if way == "restored":
                await updated(conn)
        async with env.pool.connection() as conn:
            assert await store.mark_unanswered(conn, at=now, after=rest.AGAIN) == asked
        assert [row.session_id for row in await objects_due(ck, vm.id)] == [sid] * asked

    run(rig, body)


LEFT = {
    "git": "due_at = NULL",
    "dropped": "due_at = NULL, workspace_state = NULL, checkpoint_state = 'dropped'",
    "due": "due_at = last_at, workspace_state = NULL",  # the runner before kept it when the pairing moved on
    "terminal": "due_at = NULL, terminal_open = true",
}
"""What the runner before may have left of a former orchestrator's requests."""


@pytest.mark.parametrize("left", LEFT)
def test_the_update_asks_for_nothing_of_a_former_orchestrator(rig: Rig, left: str) -> None:
    """An export listed before the pairing ends after a turn of the orchestrator, and nothing numbered a new request
    meanwhile, so its `git` counts for the rest of that turn. The session ends, and the runner before deletes the row.
    Red before for `git`: the update made a dropped request of that answer, and the next round asked for the
    orchestrator's conversation. The same for everything else such a runner may have left."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        vm = await ck.pk.vm()
        [due] = await due_rows(ck)  # its export begins
        now = ck.contexts.now()
        await make_orchestrator(env, sid, now)
        await turn_start(ck, sid)
        await observe(ck, sid, state="idle", at=AT)
        async with env.pool.connection() as conn:
            await store.taken(conn, sid, due_seq=due.due_seq, sha256="0" * 64, workspace="git", at=now)
        found = await env.rows("SELECT workspace_state, due_at FROM runner.context_session WHERE session_id = %s", sid)
        assert found == [("git", None)]
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (vm.id,))
            await conn.execute("UPDATE runner.session SET state = 'stopped', ended_at = %s WHERE id = %s", (now, sid))
            await conn.execute("DELETE FROM runner.orchestrator WHERE session_id = %s", (sid,))
            await conn.execute(f"UPDATE runner.context_session SET {LEFT[left]} WHERE session_id = %s", (sid,))
            await updated(conn)
            await conn.execute("UPDATE runner.context_session SET last_at = %s", (now - rest.AGAIN,))
        for _ in range(2):
            await rest.round(ck.contexts)
        assert await Checkpointer(ck.contexts).round() == 0
        assert await objects_due(ck, vm.id) == []
        assert all(name != "export_context" for name, _value in ck.guest.calls)

    run(rig, body)


def test_a_pairing_whose_end_is_rolled_back_stays(rig: Rig) -> None:
    """The mark and the deleted row are one transaction: without the one there is not the other."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        await observe(ck, sid, state="idle", at=AT)
        now = ck.contexts.now()
        await make_orchestrator(env, sid, now)
        for kept in (False, True):
            async with env.pool.connection() as conn:
                await orchestrator_store.forget(conn, sid)
                if not kept:
                    await conn.rollback()
            marked = await env.rows("SELECT was_orchestrator FROM runner.session WHERE id = %s", sid)
            rows = await env.rows("SELECT 1 FROM runner.orchestrator WHERE session_id = %s", sid)
            assert ([row[0] for row in marked], len(rows)) == ([kept], 0 if kept else 1)

    run(rig, body)


def test_an_orchestrator_session_is_never_checkpointed(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="working", interval_s=600.0)
        # due before it became the orchestrator: the due mark stays, but it is never taken
        await observe(ck, sid, state="idle", at=AT)
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        await make_orchestrator(env, sid, ck.contexts.now())
        assert await due_rows(ck) == []
        row = await ck.pk.vm()
        assert await objects_due(ck, row.id) == []
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.context_session")
            await store.mark_due(
                conn, session_id=sid, task_id=TASK, org_id=str(ck.pk.kit.guest.org_id), wg_id=WG, at=ck.contexts.now()
            )
            assert await store.mark_vm_due(conn, row.id, ck.contexts.now()) == 0
        # its states, the periodic round and the VM's end make nothing due
        await observe(ck, sid, state="working", at=AT)
        async with env.pool.connection() as conn:
            assert await store.mark_periodic(conn, interval_s=0.0, at=ck.contexts.now()) == 0
        assert await Checkpointer(ck.contexts).round() == 0
        await observe(ck, sid, state="suspended", at=AT)
        await vm_retire.flush(env.context, row)
        assert await objects(ck) == []
        assert await env.rows("SELECT 1 FROM runner.context_session") == []
        assert all(name != "export_context" for name, _value in ck.guest.calls)

    run(rig, body)
