"""U-RUN-contexts: a session of the main orchestrator never becomes due for a context checkpoint (05-runner.md section
17.6, ADR-082 section 6.6): neither from its states, nor periodically, nor when its VM goes away, and a checkpoint that
was due before it became the orchestrator is not taken. A terminal on it holds its task like one on every main session
(ADR-4681 section 8), and nothing of it leads to a checkpoint."""

from __future__ import annotations

import random
from typing import Any

import pytest

from agent_runner.contexts import rest, store, vm_retire
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.crypto import context as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.ids import uuid7
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.store.migrate import MIGRATIONS_DIR
from agent_runner.terminal import requests as terminal

from ..prompts.kit import run
from ..reconcile.rig import Rig, scope_key
from ..sessions.kit import TASK, WG, session_id
from ..terminal.test_requests import BODY, Flow, Wire, joined, options
from .kit import CKit, bulky
from .test_checkpoint import (
    AT,
    due_now,
    due_rows,
    expire_after_first_chunk,
    objects,
    objects_due,
    observe,
    prepared,
    turn_start,
)
from .test_rest import api, attaches, ended, reports, says, stored, updated


async def make_orchestrator(env: Any, sid: str, at: Any) -> None:
    async with env.pool.connection() as conn:
        await orchestrator_store.register(conn, sid, session_id(9), at)


@pytest.mark.parametrize(("way", "asked"), [("never", 1), ("forget", 0), ("move", 0)])
def test_a_request_dropped_before_the_pairing_is_not_made_again(rig: Rig, way: str, asked: int) -> None:
    """The row of an orchestrator is deleted (`forget`) or goes over to the next one (`move`). The session stays idle
    here, since an ended one is never asked again anyway: the lasting mark alone must keep it from being asked."""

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
    The session stays idle, so for `forget` and `move` the lasting mark alone keeps the hourly round from asking for its
    conversation. `restored`: an update failed, the runner before went on with the restored store and ended the pairing
    of the stopped session without a mark; the next update runs the migrations on that store, which mark it."""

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
            if way == "forget":
                await orchestrator_store.forget(conn, sid)
            elif way == "move":
                parked = orchestrator_store.Pairing(sid, session_id(9), "handed_over")
                await orchestrator_store.move(conn, parked, session_id(8), now)
            elif way == "restored":  # what the runner before did
                await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))
                await conn.execute("UPDATE runner.context_session SET due_at = NULL WHERE session_id = %s", (sid,))
                await conn.execute("DELETE FROM runner.orchestrator WHERE session_id = %s", (sid,))
            await store.drop_due(conn, sid, due_seq=due.due_seq, at=now - rest.AGAIN)
            if way == "restored":
                await updated(conn)
        async with env.pool.connection() as conn:
            assert await store.mark_unanswered(conn, at=now, after=rest.AGAIN) == asked
        assert [row.session_id for row in await objects_due(ck, vm.id)] == [sid] * asked
        marked = await env.rows("SELECT session_id::text FROM runner.orchestrator_session WHERE session_id = %s", sid)
        assert marked == ([] if way == "never" else [(sid,)])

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
        async with env.pool.connection() as conn:  # the runner before wrote the row alone
            await conn.execute(
                "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at)"
                " VALUES (%s, %s, 'registered', %s)",
                (sid, session_id(9), now),
            )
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
        open_still = await env.rows("SELECT due_at, next_at, terminal_open FROM runner.context_session")
        assert open_still == [(None, None, False)]  # one left behind would hold the report and the wipe of the task
        for _ in range(2):
            await rest.round(ck.contexts)
        assert await reports(ck) == [("unknown", False)]
        assert await Checkpointer(ck.contexts).round() == 0
        assert await objects_due(ck, vm.id) == []
        assert all(name != "export_context" for name, _value in ck.guest.calls)

    run(rig, body)


@pytest.mark.parametrize(
    ("private", "own", "marks", "ends"),
    [
        (False, False, False, False),
        (True, False, False, True),
        (True, True, False, False),
        (False, True, False, False),
        (True, False, True, False),
    ],
)
def test_the_first_checkpoint_of_a_stopped_session_outlasts_the_update(
    rig: Rig, *, private: bool, own: bool, marks: bool, ends: bool
) -> None:
    """The session stopped right before the update, and its first checkpoint is still due. In an organization that is
    not private, and on a device of the organization itself (`own`), no session was ever the orchestrator, so the
    checkpoint is taken and the next session has the conversation. The same holds for a session without a mark that
    ended while the runner before kept the lasting mark (`marks`). Red before: the update ended each due request of an
    ended session, then still those of a private organization on its own device and under the lasting mark. It ends
    only on a platform device and where the session ended before any mark was kept."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="stopped", at=AT)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))
            await updated(conn, private=private, own=own, marks=marks)
        assert [row.session_id for row in await due_rows(ck)] == ([] if ends else [sid])
        assert await Checkpointer(ck.contexts).round() == (0 if ends else 1)
        assert [obj.session_id for obj in await objects(ck)] == ([] if ends else [sid])
        marked = await env.rows("SELECT session_id::text FROM runner.orchestrator_session")
        assert marked == ([(sid,)] if ends else [])

    run(rig, body)


def content(ck: CKit, obj: store.StoredObject) -> bytes:
    """The compressed archive of a cached object, opened with the workgroup key of its manifest's epoch."""
    epoch = int(obj.manifest["epoch"])
    key = crypto.context_key(scope_key("wg", WG, epoch), b64u_decode(obj.manifest["salt"]), obj.object_id)
    found = []
    for index in range(int(obj.manifest["chunks"])):
        sealed = ck.contexts.cache.read_chunk(obj.task_id, obj.object_id, index)
        assert sealed is not None
        found.append(crypto.open_chunk(key, obj.object_id, index, sealed))
    return b"".join(found)


@pytest.mark.parametrize("whole", [True, False])
def test_an_upload_that_expires_across_the_update_goes_up_again_from_the_cache(rig: Rig, *, whole: bool) -> None:
    """The last checkpoint of a session waits for its upload while the runner is updated, and the hub drops what it has
    of it. The session counts as a former orchestrator and is exported no more. Red before: the object ended `refused`
    and the hub never got another one. Now its cached archive goes up as a new object of the same time, with a second
    expiry too. Without the cached chunks (`whole` false) nothing can be sent, and nothing is exported either."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, data=bulky(random.Random(7).randbytes(3 * crypto.CHUNK_BYTES)))
        await observe(ck, sid, state="stopped", at=AT)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        [old] = await objects(ck)
        archive = content(ck, old)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))
            await updated(conn)
        expire_after_first_chunk(ck)
        if not whole:
            ck.contexts.cache.remove(old.object_id)
            assert await worker._expired(old, "not_found") == "expired"
            assert [(obj.object_id, obj.state) for obj in await objects(ck)] == [(old.object_id, "refused")]
            return
        ck.contexts.upload_wake.clear()
        before = old
        for _ in range(2):
            assert await worker.upload_round() == 1
            [new] = await objects(ck)  # the refused one left the cache with the newer one
            assert (new.state, new.object_id != before.object_id) == ("sealed", True)
            assert (new.created_at, new.manifest["ts"]) == (old.created_at, old.manifest["ts"])
            assert content(ck, new) == archive
            assert ck.contexts.upload_wake.is_set()
            before = new
        vars(ck.store).pop("route", None)
        assert await worker.upload_round() == 1
        assert [(obj.object_id, obj.state) for obj in await objects(ck)] == [(before.object_id, "committed")]
        assert ck.store.committed[before.object_id]["sig"] == before.sig
        assert await due_rows(ck) == []
        assert [name for name, _value in ck.guest.calls].count("export_context") == 1

    run(rig, body)


def test_an_orchestrator_session_is_never_checkpointed(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="working", interval_s=600.0)
        # due before it became the orchestrator: the request is never taken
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


def test_a_terminal_on_an_orchestrator_ends_the_clean_answer_of_before(rig: Rig) -> None:
    """Red before: the terminal was not counted, so the clean report of the time before the session became the
    orchestrator let the hub close the task while the person typed. Nothing can check the files the person leaves."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git")
        assert await rest.round(ck.contexts) == 1
        await make_orchestrator(env, sid, ck.contexts.now())
        assert await terminal.hold(env.context, sid) == 1
        assert await rest.round(ck.contexts) == 1
        assert await rest.round(ck.contexts) == 0
        assert await reports(ck) == [("git", False), ("unknown", False)]
        assert await attaches(ck) == [0, 1]
        async with env.pool.connection() as conn:
            await orchestrator_store.forget(conn, sid)
        assert await rest.round(ck.contexts) == 0
        assert await due_rows(ck) == []
        assert all(name != "export_context" for name, _value in ck.guest.calls)

    run(rig, body)


def test_a_checkpoint_under_way_answers_for_no_terminal_on_an_orchestrator(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        await observe(ck, sid, state="idle", at=AT)
        [due] = await due_rows(ck)  # its export began before the session became the orchestrator
        await make_orchestrator(env, sid, ck.contexts.now())
        assert await terminal.hold(env.context, sid) == 1
        async with env.pool.connection() as conn:
            await store.taken(conn, sid, due_seq=due.due_seq, sha256="0" * 64, workspace="git", at=ck.contexts.now())
        assert await stored(ck, sid) == ("git", None)

    run(rig, body)


def test_a_terminal_on_an_orchestrator_that_was_never_due_is_reported(rig: Rig) -> None:
    """It has no row in the store before its first terminal, and no end of a turn was noted for it."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await make_orchestrator(env, sid, ck.contexts.now())
        await observe(ck, sid, state="idle", at=AT)
        assert await env.rows("SELECT 1 FROM runner.context_session") == []
        assert [await terminal.hold(env.context, sid) for _ in range(2)] == [1, 2]
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False)]
        assert await attaches(ck) == [2]
        assert await due_rows(ck) == []

    run(rig, body)


def test_a_terminal_on_an_orchestrator_needs_the_hold_of_the_hub(rig: Rig) -> None:
    """Red before: without a number the device asked no hub for the hold, also one of an older release."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        await make_orchestrator(env, sid, ck.contexts.now())
        flow = Flow({**BODY, "session": sid})

        async def locate(_context: Any, _session: str) -> tuple[str, str | None] | None:
            return "idle", "agent-vm-1"

        async def hold(_context: Any, session: str) -> int | None:
            return await terminal.hold(env.context, session)

        flow.context.terminal_options = options(Wire(), locate=locate, hold=hold, connect=joined(None))
        await terminal.terminal_attach(flow)  # type: ignore[arg-type]
        assert flow.responses == [({"step": "failed", "code": "flow_unavailable"}, True)]

    run(rig, body)


def test_a_dropped_request_of_a_former_orchestrator_is_not_made_again(rig: Rig) -> None:
    """Red before: a resting session whose request was dropped before the pairing was asked again as soon as the
    orchestrator's row was deleted."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        await observe(ck, sid, state="idle", at=AT)
        [due] = await due_rows(ck)
        async with env.pool.connection() as conn:
            await store.drop_due(conn, sid, due_seq=due.due_seq, at=ck.contexts.now())
        assert await stored(ck, sid) == ("dropped", None)
        await make_orchestrator(env, sid, ck.contexts.now())
        later = ck.contexts.now() + rest.AGAIN
        async with env.pool.connection() as conn:
            assert await store.mark_unanswered(conn, at=later, after=rest.AGAIN) == 0
            await orchestrator_store.forget(conn, sid)
            assert await store.mark_unanswered(conn, at=later, after=rest.AGAIN) == 0
        assert await due_rows(ck) == []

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
        if way == "restored":  # the migration asks a session that did not end
            await ended(env, sid)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (vm.id,))
            if way == "forget":
                await orchestrator_store.forget(conn, sid)
            elif way == "move":
                parked = orchestrator_store.Pairing(sid, session_id(9), "handed_over")
                await orchestrator_store.move(conn, parked, session_id(8), now)
            elif way == "restored":  # what the runner before did, whose store has no lasting mark
                await conn.execute("DELETE FROM runner.orchestrator_session")
                await conn.execute("UPDATE runner.context_session SET due_at = NULL WHERE session_id = %s", (sid,))
                await conn.execute("DELETE FROM runner.orchestrator WHERE session_id = %s", (sid,))
            await store.drop_due(conn, sid, due_seq=due.due_seq, at=now - rest.AGAIN)
            if way == "restored":
                await conn.execute((MIGRATIONS_DIR / "20270102005317_rest_commits.sql").read_bytes())
        async with env.pool.connection() as conn:
            assert await store.mark_unanswered(conn, at=now, after=rest.AGAIN) == asked
        assert [row.session_id for row in await objects_due(ck, vm.id)] == [sid] * asked

    run(rig, body)


@pytest.mark.parametrize("former", [False, True])
def test_a_push_asks_for_no_checkpoint_of_a_former_orchestrator(rig: Rig, *, former: bool) -> None:
    """Red before: a push of the task asked an ended session with unsaved work again, also a former orchestrator."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="idle")
        await observe(ck, sid, state="idle", at=AT)
        await says(ck, sid, "git_unsaved")
        vm = await ck.pk.vm()
        now = ck.contexts.now()
        if former:
            await make_orchestrator(env, sid, now)
        await ended(env, sid)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (vm.id,))
            if former:
                await orchestrator_store.forget(conn, sid)
            assert await store.ask_again(conn, [sid], at=now) == (0 if former else 1)
        assert [row.session_id for row in await objects_due(ck, vm.id)] == ([] if former else [sid])

    run(rig, body)


@pytest.mark.parametrize("moved", [False, True])
def test_a_terminal_from_before_the_pairing_leads_to_no_checkpoint(rig: Rig, *, moved: bool) -> None:
    """Red before: once the orchestrator's row was deleted, the end of a terminal from before the pairing (or a request
    still due when the pairing moved on) asked for a checkpoint of the orchestrator's conversation."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        assert await terminal.hold(env.context, sid) == 1
        await make_orchestrator(env, sid, ck.contexts.now())
        other = await ck.pk.add_session(2, task=uuid7())
        async with env.pool.connection() as conn:
            if moved:
                parked = await orchestrator_store.get(conn, sid)
                assert parked is not None
                await orchestrator_store.move(conn, parked, other, ck.contexts.now())
            else:
                await orchestrator_store.forget(conn, sid)
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False)]
        assert await due_rows(ck) == []

    run(rig, body)


@pytest.mark.parametrize("seen_gone", [False, True])
def test_a_checkpoint_from_before_the_terminal_answers_nothing_after_the_pairing(rig: Rig, *, seen_gone: bool) -> None:
    """Red before: a checkpoint read the files, a person changed them in a terminal, and the session became the
    orchestrator. The checkpoint's late `git` counted, so the hub could close the task and lose those changes. It ends
    after the row was deleted, or (`seen_gone`) after the runner saw the terminal gone and before that."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        api(ck, rest.BOUND_API)
        await observe(ck, sid, state="idle", at=AT)
        [due] = await due_rows(ck)  # its export reads the files now
        assert await terminal.hold(env.context, sid) == 1
        await make_orchestrator(env, sid, ck.contexts.now())

        async def forget() -> None:
            async with env.pool.connection() as conn:
                await orchestrator_store.forget(conn, sid)

        if seen_gone:
            assert await rest.round(ck.contexts) == 0
        else:
            await forget()
        async with env.pool.connection() as conn:
            await store.taken(conn, sid, due_seq=due.due_seq, sha256="0" * 64, workspace="git", at=ck.contexts.now())
        assert await stored(ck, sid) == ("git", None)
        if seen_gone:
            await forget()
        assert await rest.round(ck.contexts) == 1
        assert await reports(ck) == [("unknown", False)]
        assert await due_rows(ck) == []

    run(rig, body)
