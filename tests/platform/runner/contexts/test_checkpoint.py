"""U-RUN-contexts: checkpoints of main sessions - due marks, export, sealing, upload with its failures, the cache
(ADR-072 sections 2-4 and 6; review KOR-33 nos. 2, 6, 7, 8, 11, 12)."""

from __future__ import annotations

import random
import uuid
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import contract_version
from agent_hub.contexts.device_state import EXCLUDE
from agent_runner.contexts import archive as archive_module
from agent_runner.contexts import store, vm_retire
from agent_runner.contexts.archive import LARGE_PIECE_BYTES, PIECE_BYTES
from agent_runner.contexts.checkpoint import (
    MAX_ATTEMPTS,
    Checkpointer,
    current_key,
    declares_size,
    exclude_rule,
    retry_delay,
)
from agent_runner.contexts.pace import Pace
from agent_runner.contexts.session_state import CHECKPOINT_STATES, OBSERVERS
from agent_runner.crypto import context as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.guestlink.client import JournalRecord
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.prompts import session_state as prompt_state
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.journal import HANDLERS
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal

from ..prompts.kit import run
from ..reconcile.rig import Rig, scope_key
from ..sessions.kit import EXCLUDING, TASK, WG, session_id
from .kit import TURN, CKit, accept, archive, bulky, ckit, transport_error

AT = "2026-11-21T12:00:02.000Z"


async def observe(ck: CKit, sid: str, **body: Any) -> None:
    """One guest `session.state` record through the real handlers with the prompt and context observers."""
    ck.pk.seq += 1
    record = JournalRecord(seq=ck.pk.seq, ts=AT, session_id=sid, kind="session.state", body=dict(body))
    observers = [*prompt_state.OBSERVERS, *OBSERVERS]
    await VmJournal(ck.pk.kit.session_env, await ck.pk.vm(), handlers=HANDLERS, observers=observers).handle([record])


async def due_rows(ck: CKit) -> list[store.DueSession]:
    async with ck.pk.env.pool.connection() as conn:
        return await store.due(conn, ck.contexts.now())


async def objects_due(ck: CKit, vm_id: str) -> list[store.DueSession]:
    """Every due checkpoint of the VM, also those waiting for it."""
    async with ck.pk.env.pool.connection() as conn:
        return await store.due_on_vm(conn, vm_id)


async def objects(ck: CKit) -> list[store.StoredObject]:
    async with ck.pk.env.pool.connection() as conn:
        return await store.cache_rows(conn)


async def taken(ck: CKit, sid: str) -> str:
    """Take a due checkpoint of the session and run the upload loop once."""
    result = await Checkpointer(ck.contexts).take(await due_now(ck, sid))
    await Checkpointer(ck.contexts).upload_round()
    return result


async def prepared(env: Any, *, state: str = "working", data: bytes | None = None, **settings: Any) -> tuple[CKit, str]:
    ck = await ckit(env, **settings)
    sid = await ck.pk.add_session(state=state)
    ck.guest.archives[sid] = data if data is not None else archive()
    return ck, sid


def test_an_idle_main_session_is_checkpointed_uploaded_and_committed(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        await observe(ck, sid, state="idle", at=AT)
        assert ck.contexts.wake.is_set()
        [due] = await due_rows(ck)
        assert await Checkpointer(ck.contexts).take(due) == "taken"
        assert ck.contexts.upload_wake.is_set()
        [obj] = await objects(ck)
        assert obj.state == "sealed"  # the export does not wait for the upload
        assert await Checkpointer(ck.contexts).upload_round() == 1
        [obj] = await objects(ck)
        assert (obj.state, obj.source, obj.session_id, obj.task_id) == ("committed", "local", sid, TASK)
        assert ck.store.committed[obj.object_id]["sig"] == obj.sig
        manifest = ck.store.committed[obj.object_id]["manifest"]
        assert manifest["author"] == ck.contexts.device_id
        assert manifest["epoch"] == 1
        # the chunks the hub holds open with the workgroup key of the manifest's epoch, only on this device
        key = crypto.context_key(scope_key("wg", WG, 1), b64u_decode(manifest["salt"]), obj.object_id)
        sealed = b64u_decode(ck.store.chunks[(obj.object_id, 0)])
        assert crypto.open_chunk(key, obj.object_id, 0, sealed)[:2] == b"\x1f\x8b"  # gzip
        assert ck.contexts.cache.read_chunk(obj.task_id, obj.object_id, 0) == sealed
        export = next(value for name, value in ck.guest.calls if name == "export_context")
        assert export == (sid, ck.contexts.workspace_bytes, ck.contexts.transcript_bytes)
        assert await due_rows(ck) == []
        assert not list(ck.contexts.scratch.iterdir())  # the plaintext is gone
        # the same archive again: not uploaded a second time
        await observe(ck, sid, state="working", at=AT)
        await observe(ck, sid, state="idle", at=AT)
        [again] = await due_rows(ck)
        assert await Checkpointer(ck.contexts).take(again) == "identical"
        assert len(await objects(ck)) == 1
        assert any("checkpoint_identical" in line for line in ck.lines)

    run(rig, body)


def test_the_export_names_the_session_folder_s_key_to_a_guest_that_encrypts_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-776 section 4: an ended session's folder is locked after a restart of its VM; the export brings the key."""

    async def fscrypt_guest(_db: Any, _vm_id: Any, feature: Any) -> bool:
        return bool(feature == guest_features.FSCRYPT)

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "taken"
        assert ck.guest.export_keys[sid] is None  # a guest of an older golden: no key
        monkeypatch.setattr(guest_features, "current_guest", fscrypt_guest)
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "identical"
        key = ck.guest.export_keys[sid]
        assert key is not None
        assert len(key) == 86

    run(rig, body)


def test_only_main_sessions_in_ending_states_become_due(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        child = await ck.pk.add_session(2, state="working", depth=1)
        main = await ck.pk.add_session(3, state="idle")
        await observe(ck, child, state="idle", at=AT)
        await observe(ck, main, state="working", at=AT)
        assert await due_rows(ck) == []
        for state in ("suspended",):
            await observe(ck, main, state=state, at=AT)
        assert [row.session_id for row in await due_rows(ck)] == [main]

    run(rig, body)


def test_a_large_archive_is_split_into_many_chunks(rig: Rig) -> None:
    async def body(env: Any) -> None:
        noise = random.Random(5).randbytes(5 * PIECE_BYTES)
        ck, sid = await prepared(env, data=bulky(noise))
        assert await taken(ck, sid) == "taken"
        [obj] = await objects(ck)
        assert obj.manifest["chunks"] == 6
        assert sorted(index for oid, index in ck.store.chunks if oid == obj.object_id) == list(range(6))
        assert obj.bytes == obj.manifest["size"] > 5 * PIECE_BYTES

    run(rig, body)


def test_a_fast_link_gets_large_pieces(rig: Rig) -> None:
    """The answers to the small pieces of the first checkpoint are fast, so the next one is cut into large ones."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, data=bulky(random.Random(5).randbytes(5 * PIECE_BYTES)))
        ck.contexts.pace = Pace(clock=lambda: 0.0)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        assert await worker.upload_round() == 1
        assert [obj.manifest["chunks"] for obj in await objects(ck)] == [6]
        assert ck.contexts.pace.piece_bytes() == LARGE_PIECE_BYTES

    run(rig, body)


async def due_now(ck: CKit, sid: str) -> store.DueSession:
    async with ck.pk.env.pool.connection() as conn:
        await store.mark_due(
            conn, session_id=sid, task_id=TASK, org_id=str(ck.pk.kit.guest.org_id), wg_id=WG, at=ck.contexts.now()
        )
    [due] = [row for row in await due_rows(ck) if row.session_id == sid]
    return due


def test_export_failures_drop_or_postpone_the_request(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        # HOT-24: what the end of a request means is stored with it
        outcomes = {
            "not_found": ("impossible", "export_refused:not_found"),
            "size_exceeded": ("impossible", "export_refused:size_exceeded"),
            "state_conflict": ("nothing", None),  # no checkpoint of the session yet: nothing to save
            "forbidden": ("dropped", None),
        }
        for error, outcome in outcomes.items():
            ck.guest.fail["export_context"] = GuestRefused("context_export", 409, error)
            assert await worker.take(await due_now(ck, sid)) == "dropped"
            assert any(f"export_refused error={error} cause=unknown outcome={outcome[0]}" in line for line in ck.lines)
            async with env.pool.connection() as conn:
                cur = await conn.execute(
                    "SELECT checkpoint_state, impossible_reason FROM runner.context_session WHERE session_id = %s",
                    (sid,),
                )
                assert await cur.fetchone() == outcome
                await conn.execute("UPDATE runner.context_session SET checkpoint_state = NULL")  # due again below
        # a passing fault of the guest is postponed like an unreachable guest
        ck.guest.fail["export_context"] = GuestRefused("context_export", 503, "unavailable")
        assert await worker.take(await due_now(ck, sid)) == "postponed"
        ck.guest.fail["export_context"] = GuestUnreachable("context_export")
        assert await worker.take(await due_now(ck, sid)) == "postponed"
        assert await due_rows(ck) == []  # waits for its backoff
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_session SET next_at = NULL, attempts = %s", (MAX_ATTEMPTS - 1,))
        [due] = await due_rows(ck)
        assert await worker.take(due) == "dropped"
        async with env.pool.connection() as conn:  # attempts that ran out: a passing cause, not "never savable"
            cur = await conn.execute(
                "SELECT checkpoint_state FROM runner.context_session WHERE session_id = %s", (sid,)
            )
            assert await cur.fetchone() == ("dropped",)
        assert retry_delay(0) == 5.0
        assert retry_delay(50) == 3600.0

    run(rig, body)


def test_a_refusal_names_its_cause(rig: Rig) -> None:
    """2026-12-03: eight exports answered `unavailable` and the request was dropped without a cause."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        ck.guest.fail["export_context"] = GuestRefused("context_export", 503, "unavailable", cause="enospc")
        assert await worker.take(await due_now(ck, sid)) == "postponed"
        why = f"checkpoint_postponed session_id={sid} export_refused error=unavailable cause=enospc"
        assert any(why in line for line in ck.lines)

    run(rig, body)


async def guest_changes(ck: CKit, *changes: str) -> None:
    """The golden of the VMs holds a guest with these changes (`guest_features.Change`)."""
    async with ck.pk.env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.golden SET guest_version = %s, guest_changes = %s",
            (contract_version.version(), list(changes)),
        )


def test_a_working_session_whose_turn_ended_unseen_is_ended_by_its_guest(rig: Rig) -> None:
    """2026-12-03: resumed sessions stood `working` for hours while their agents waited at the input and their
    instructions waited too. A working session whose conversation ends with a final answer and did not change since
    its export before: the guest is asked to end the turn (`end_turn`); it decides, and its `idle` comes through the
    journal - nothing changes here. A workspace that changes meanwhile hides nothing; an older guest is not asked."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        ck.guest.archives[sid] = archive(work={"build.log": b"more"})  # the workspace changes, the conversation not
        assert await worker.take(await due_now(ck, sid)) == "taken"
        assert not any(call[0] == "control" for call in ck.guest.calls)  # an older guest is not asked
        await guest_changes(ck, guest_features.END_TURN.name)
        outcomes = [
            (GuestUnreachable("control"), "turn_end_failed", "code=guest_unreachable"),
            (GuestRefused("control", 409, "state_conflict"), "turn_end_refused", "error=state_conflict"),
            (GuestRefused("control", 503, "unavailable"), "turn_end_failed", "error=unavailable"),
        ]
        for failure, fact, detail in outcomes:
            ck.guest.fail["control"] = failure
            assert await worker.take(await due_now(ck, sid)) == "identical"
            assert f"runner.contexts {fact} session_id={sid} {detail}" in ck.lines
        del ck.guest.fail["control"]
        assert await worker.take(await due_now(ck, sid)) == "identical"
        assert [call for call in ck.guest.calls if call[0] == "control"][-1] == ("control", (sid, "end_turn"))
        assert f"runner.contexts turn_end_missed session_id={sid}" in ck.lines
        async with env.pool.connection() as conn:
            cur = await conn.execute("SELECT state FROM runner.session WHERE id = %s", (sid,))
            assert await cur.fetchone() == ("working",)  # the guest's journal reports the end
        # a session that does not work is forgotten; working again, its first export only records the conversation
        await ck.pk.set_state(sid, "idle")
        assert await worker.take(await due_now(ck, sid)) == "identical"
        assert sid not in ck.contexts.conversations
        await ck.pk.set_state(sid, "working")
        asked = len([call for call in ck.guest.calls if call[0] == "control"])
        assert await worker.take(await due_now(ck, sid)) == "identical"
        assert len([call for call in ck.guest.calls if call[0] == "control"]) == asked

    run(rig, body)


def test_a_working_session_in_a_tool_call_is_left_alone(rig: Rig) -> None:
    async def body(env: Any) -> None:
        calling = (
            TURN + b'{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"t1",'
            b'"name":"Bash","input":{}}]}}\n'
        )
        ck, sid = await prepared(env, data=archive(transcript=calling))
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        assert await worker.take(await due_now(ck, sid)) == "identical"
        await ck.pk.set_state(sid, "idle")
        ck.guest.archives[sid] = archive()
        assert await worker.take(await due_now(ck, sid)) == "taken"
        assert await worker.take(await due_now(ck, sid)) == "identical"  # idle: its turn ended as it should
        assert not any(call[0] == "control" for call in ck.guest.calls)

    run(rig, body)


def test_unusable_sessions_and_archives_are_dropped(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        # an archive of another session, one that is not a context archive
        for data in (archive(session_id=session_id(9)), archive(task_id=session_id(8)), b"junk" * 300):
            ck.guest.archives[sid] = data
            assert await worker.take(await due_now(ck, sid)) == "dropped"
        assert any("archive_invalid code=archive_invalid" in line for line in ck.lines)
        # KOR-33 E2E: an archive whose conversation holds no complete turn is nothing to save (no object sealed)
        ck.guest.archives[sid] = archive(transcript=b'{"type":"user"}\n')
        assert await worker.take(await due_now(ck, sid)) == "dropped"
        assert any("archive_invalid code=context_incomplete" in line for line in ck.lines)
        assert await objects(ck) == []
        # the session is unknown or a subagent
        assert await worker.take(await due_now(ck, session_id(7))) == "dropped"
        child = await ck.pk.add_session(8, state="idle", depth=1)
        assert await worker.take(await due_now(ck, child)) == "dropped"
        assert all(name != "export_context" or value[0] == sid for name, value in ck.guest.calls)
        # a session without VM, or whose VM was deleted, ends the request
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (sid,))
        assert await worker.take(await due_now(ck, sid)) == "dropped"
        assert any("vm_gone" in line for line in ck.lines)

    run(rig, body)


def test_a_due_checkpoint_waits_while_its_vm_is_stopped_and_ends_when_it_is_deleted(rig: Rig) -> None:
    """Review no. 2: `vm_gone` no longer drops a due checkpoint of a VM that only stopped."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        row = await ck.pk.vm()
        await due_now(ck, sid)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (row.id,))
        assert await due_rows(ck) == []  # left out while the VM does not run
        assert await worker.round() == 0
        [waiting] = [item for item in await objects_due(ck, row.id) if item.session_id == sid]
        assert await worker.take(waiting) == "waiting"  # e.g. when the VM is flushed: stays due, no attempt
        assert [item.attempts for item in await objects_due(ck, row.id)] == [0]
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'running' WHERE id = %s", (row.id,))
        assert await worker.round() == 1
        assert len(await objects(ck)) == 1
        await due_now(ck, sid)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (row.id,))
        assert await worker.round() == 1
        assert await objects_due(ck, row.id) == []
        assert any("vm_gone" in line for line in ck.lines)

    run(rig, body)


def test_a_missing_epoch_key_postpones_and_the_newest_epoch_is_used(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        async with env.pool.connection() as conn:
            found = await current_key(conn, ck.contexts.sessions.storage_key, WG)
            assert found is not None
            assert found[0] == 1
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'wg'")
            assert await current_key(conn, ck.contexts.sessions.storage_key, WG) is None
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "postponed"
        assert any("key_missing" in line for line in ck.lines)

    run(rig, body)


def test_upload_failures_are_retried_or_refused_and_a_missing_commit_is_resumed(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        # the commit does not arrive: the object stays sealed with every chunk confirmed
        ck.store.refuse["commit"] = (503, "unavailable")
        assert await taken(ck, sid) == "taken"
        [obj] = await objects(ck)
        assert (obj.state, obj.uploaded) == ("sealed", 1)
        assert obj.object_id not in ck.store.committed
        # later round: the commit goes through without sending the chunk again
        del ck.store.refuse["commit"]
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_object SET next_at = NULL")
        puts = len([t for m, t in ck.hub.targets if m == "PUT"])
        assert await worker.upload_round() == 1
        assert len([t for m, t in ck.hub.targets if m == "PUT"]) == puts
        assert (await objects(ck))[0].state == "committed"

    run(rig, body)


def test_an_upload_begun_with_the_large_pieces_of_an_older_runner_goes_on(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache keeps the pieces as they were sealed: an upload an older runner began with pieces of 2 MiB goes on
    after the update with the pieces that are missing, each at its old size, and the commit names them all."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, data=bulky(random.Random(11).randbytes(3 * crypto.CHUNK_BYTES)))
        with monkeypatch.context() as older:
            older.setattr(archive_module, "PIECE_BYTES", crypto.CHUNK_BYTES)
            assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "taken"
        [obj] = await objects(ck)
        assert obj.manifest["chunks"] == 4
        path = f"/v1/device/contexts/{obj.object_id}/chunks"
        ck.hub.target_errors[f"{path}/1"] = [transport_error()]
        worker = Checkpointer(ck.contexts)
        await worker.upload_round()
        [obj] = await objects(ck)
        assert (obj.state, obj.uploaded) == ("sealed", 1)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_object SET next_at = NULL")
        assert await worker.upload_round() == 1
        [obj] = await objects(ck)
        assert obj.state == "committed"
        sent = [target for method, target in ck.hub.targets if method == "PUT"]
        assert sent == [f"{path}/{index}" for index in (0, 1, 1, 2, 3)]  # the one that failed again, the first not
        sizes = [len(b64u_decode(ck.store.chunks[(obj.object_id, index)])) for index in range(4)]
        assert sizes[:3] == [crypto.CHUNK_CT_BYTES] * 3
        assert sum(sizes) == obj.manifest["size"]

    run(rig, body)


def test_the_object_size_goes_only_to_a_hub_that_takes_it(rig: Rig) -> None:
    """ADR-111 addendum "a refused checkpoint stores nothing": with the section `contexts` in the desired state every
    chunk names the object's sealed size, so the hub refuses an object above its limit before it stores a chunk; an
    older hub (no section) gets no `size`, which it would refuse."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        senv = ck.pk.kit.session_env
        senv.desired = {**(senv.desired or {}), "contexts": dict(EXCLUDING)}  # no `api`: an older section
        assert await taken(ck, sid) == "taken"
        assert ck.store.put_bodies
        assert all("size" not in item for item in ck.store.put_bodies)
        ck.store.put_bodies.clear()
        limits = {"api": 1, "max_object_bytes": 1, "log_max_object_bytes": 1}
        senv.desired = {**senv.desired, "contexts": {**limits, **EXCLUDING}}
        ck.guest.archives[sid] = archive(work={"notes.txt": b"another turn"})
        assert await taken(ck, sid) == "taken"
        newest = (await objects(ck))[0]
        assert ck.store.put_bodies
        assert {item["size"] for item in ck.store.put_bodies} == {int(newest.manifest["size"])}

    run(rig, body)


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        (None, False),
        ({}, False),
        ({"contexts": None}, False),
        ({"contexts": []}, False),
        ({"contexts": {}}, False),
        ({"contexts": {"api": 0}}, False),
        ({"contexts": {"api": True}}, False),
        ({"contexts": {"api": "1"}}, False),
        ({"contexts": {"api": 1}}, True),
        ({"contexts": {"api": 2, "max_object_bytes": 5}}, True),
    ],
)
def test_declares_size(desired: Any, expected: bool) -> None:
    assert declares_size(desired) is expected


def test_the_export_order_carries_the_hubs_rule_and_none_goes_without_it(rig: Rig) -> None:
    """ADR-072 addendum 2026-12-12, ADR-820: the runner passes the hub's `contexts.exclude` on with every export order
    and keeps no rule of its own: without it no export is ordered, the checkpoint is postponed (`decision_missing`). A
    guest of an older golden gets no rule (the runner applies it, `gitpart.strip`); a guest with `CHECKPOINT-EXCLUDE`
    gets it as a field of the request, and one that also has `CONTEXT-NO-WORKSPACE` inside the body with the trees."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, data=archive(work={"notes.txt": b"x", ".browser/screenshots/a.png": b"\x89PNG"}))
        senv = ck.pk.kit.session_env
        without = {**(senv.desired or {}), "contexts": {"api": 1, "max_object_bytes": 1, "log_max_object_bytes": 1}}
        kept, senv.desired = senv.desired, without
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "postponed"  # also an older guest
        assert ck.guest.export_rules == {}
        senv.desired = kept
        assert await taken(ck, sid) == "taken"
        assert ck.guest.export_rules[sid] is None  # a guest of an older golden knows no rule: the runner applies it
        await guest_changes(ck, guest_features.EXCLUDE.name)
        ck.guest.archives[sid] = archive(work={"notes.txt": b"a turn"})
        assert await taken(ck, sid) == "taken"
        assert ck.guest.export_rules[sid] == dict(EXCLUDE)
        assert ck.guest.bodies[sid] is None  # without `CONTEXT-NO-WORKSPACE`: the rule as a field of the request
        await guest_changes(ck, guest_features.EXCLUDE.name, guest_features.NO_WORKSPACE.name)
        ck.guest.archives[sid] = archive(work={"notes.txt": b"a third turn"})
        assert await taken(ck, sid) == "taken"
        assert ck.guest.bodies[sid] is not None
        assert ck.guest.export_rules[sid] == dict(EXCLUDE)  # inside the body built with the trees
        ck.guest.export_rules.clear()
        ck.guest.archives[sid] = archive(work={"notes.txt": b"another turn"})
        senv.desired = {
            **(senv.desired or {}),
            "contexts": {"api": 1, "max_object_bytes": 1, "log_max_object_bytes": 1},
        }
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "postponed"
        assert ck.guest.export_rules == {}  # no order went to the guest
        assert any("export_refused error=decision_missing cause=contexts.exclude" in line for line in ck.lines)

    run(rig, body)


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        (None, None),
        ({}, None),
        ({"contexts": []}, None),
        ({"contexts": {"api": 1}}, None),
        ({"contexts": {"exclude": "all"}}, None),
        ({"contexts": {"exclude": {"download_dir": "d"}}}, {"download_dir": "d"}),
    ],
)
def test_exclude_rule(desired: Any, expected: Any) -> None:
    assert exclude_rule(desired) == expected


def test_upload_refusals_and_transport_errors(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        ck.hub.errors = [transport_error()]
        assert await taken(ck, sid) == "taken"
        [obj] = await objects(ck)
        assert obj.state == "sealed"
        assert any("upload_retry" in line for line in ck.lines)
        ck.store.refuse["put"] = (413, "quota_exceeded")
        assert await worker.upload((await objects(ck))[0]) == "refused"
        assert (await objects(ck))[0].state == "refused"
        assert any("upload_refused code=quota_exceeded" in line for line in ck.lines)
        # the local copy stays; a chunk lost from the cache refuses the upload
        assert ck.contexts.cache.read_chunk(obj.task_id, obj.object_id, 0) is not None
        ck.contexts.cache.remove(obj.object_id)
        assert await worker.upload(obj) == "refused"
        assert any("code=chunk_missing" in line for line in ck.lines)

    run(rig, body)


def test_a_log_an_older_runner_sealed_is_never_sent(rig: Rig) -> None:
    """ADR-080, addendum of 2026-12-12: the hub stores no full log. A log an older runner sealed into the cache before
    the update ends `refused` without any request to the hub."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        assert await taken(ck, sid) == "taken"
        [obj] = await objects(ck)
        requests = list(ck.hub.targets)
        assert await worker.upload(replace(obj, kind="log")) == "refused"
        assert ck.hub.targets == requests
        assert (await objects(ck))[0].state == "refused"
        assert any("upload_skipped code=log_not_kept kind=log" in line for line in ck.lines)

    run(rig, body)


def test_a_checkpoint_over_the_refused_object_limit_is_not_sent_again(rig: Rig) -> None:
    """2026-12-09: every periodic checkpoint of a session over the hub's 32 MiB sent 30 MiB before its refusal. The
    limit a refusal of scope `object` names is kept for that session; its later checkpoint above it is not sent, one
    within it is, and another session's first checkpoint above it still reaches the hub (and its audit row)."""

    async def body(env: Any) -> None:
        noise = random.Random(7).randbytes(3 * crypto.CHUNK_BYTES)
        ck, sid = await prepared(env, data=bulky(noise))
        ck.store.refuse["put"] = (413, "quota_exceeded")
        ck.store.refuse_detail["put"] = {"quota": {"scope": "org", "limit": 1, "used": 0}}
        assert await taken(ck, sid) == "taken"
        [first] = await objects(ck)
        assert first.state == "refused"
        assert ck.contexts.object_limits == {}  # the organisation's quota says nothing about one checkpoint
        limit = first.bytes - 1
        ck.store.refuse_detail["put"] = {"quota": {"scope": "object", "limit": limit, "used": 0}}
        ck.guest.archives[sid] = bulky(noise + b"1")  # another content, a little larger
        assert await taken(ck, sid) == "taken"
        assert ck.contexts.object_limits == {sid: limit}
        # the next checkpoint over the limit: no chunk is sent, the local copy stays
        ck.guest.archives[sid] = bulky(noise + b"22")
        puts = len([t for m, t in ck.hub.targets if m == "PUT"])
        assert await taken(ck, sid) == "taken"
        newest = (await objects(ck))[0]
        assert newest.bytes > limit
        assert newest.state == "refused"
        assert len([t for m, t in ck.hub.targets if m == "PUT"]) == puts
        assert ck.contexts.cache.read_chunk(newest.task_id, newest.object_id, 0) is not None
        skipped = f"upload_skipped code=quota_exceeded bytes={newest.bytes} limit={limit} object_id={newest.object_id}"
        assert any(skipped in line for line in ck.lines)
        # another session's first checkpoint over the limit is still sent: the hub refuses and audits it
        other = await ck.pk.add_session(2, state="working")
        ck.guest.archives[other] = bulky(noise + b"333", session_id=session_id(2))
        assert await taken(ck, other) == "taken"
        assert len([t for m, t in ck.hub.targets if m == "PUT"]) == puts + 1
        assert ck.contexts.object_limits == {sid: limit, other: limit}
        # a checkpoint within the limit is uploaded as before
        del ck.store.refuse["put"]
        ck.guest.archives[sid] = archive(work={"notes.txt": b"small"})
        assert await taken(ck, sid) == "taken"
        assert (await objects(ck))[0].state == "committed"

    run(rig, body)


def test_a_hub_without_the_route_gets_no_uploads_and_the_newest_copy_stays_local(rig: Rig) -> None:
    """Review no. 12: `404` on the very first chunk is an older hub (or a session it does not know)."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        ck.store.refuse["put"] = (404, "not_found")
        assert await taken(ck, sid) == "taken"
        [obj] = await objects(ck)
        assert obj.state == "refused"
        assert any("upload_refused code=not_found" in line for line in ck.lines)
        assert await due_rows(ck) == []  # not taken again
        # a newer checkpoint of the task replaces it in the cache
        ck.guest.archives[sid] = archive(work={"notes.txt": b"newer"})
        assert await taken(ck, sid) == "taken"
        [newest] = await objects(ck)
        assert newest.object_id != obj.object_id
        assert ck.contexts.cache.read_chunk(obj.task_id, obj.object_id, 0) is None

    run(rig, body)


def _expire_after_first_chunk(ck: CKit) -> None:
    original = ck.store.route

    def route(method: str, path: str, body: Any) -> Any:
        if method == "PUT" and path.endswith("/chunks/1"):
            return 404, {"error": "not_found"}
        return original(method, path, body)

    ck.store.route = route  # type: ignore[method-assign]


@pytest.mark.parametrize("where", ["chunk", "commit", "commit_chunks"])
def test_an_upload_the_hub_expired_starts_again_with_a_new_object(rig: Rig, where: str) -> None:
    """Review no. 7: an interrupted upload the hub removed after 6 h is never finished; the session's checkpoint is
    due again and goes up as a new object, the old local copy stays until it is superseded."""

    async def body(env: Any) -> None:
        noise = random.Random(7).randbytes(3 * crypto.CHUNK_BYTES)
        ck, sid = await prepared(env, data=bulky(noise))
        if where == "chunk":
            _expire_after_first_chunk(ck)
        elif where == "commit":
            ck.store.refuse["commit"] = (404, "not_found")
        else:
            ck.hub.errors = []
            original = ck.store.route

            def route(method: str, path: str, body: Any) -> Any:
                if path.endswith("/commit"):
                    return 400, {"error": "request_invalid", "detail": {"pointers": ["/manifest/chunks"]}}
                return original(method, path, body)

            ck.store.route = route  # type: ignore[method-assign]
        assert await taken(ck, sid) == "taken"
        [old] = await objects(ck)
        assert old.state == "refused"
        assert any("upload_expired" in line for line in ck.lines)
        assert ck.contexts.wake.is_set()
        [again] = await due_rows(ck)
        vars(ck.store).pop("route", None)
        ck.store.refuse.clear()
        # the same conversation again: a new object nevertheless (the hub holds none of it)
        assert await Checkpointer(ck.contexts).take(again) == "taken"
        assert await Checkpointer(ck.contexts).upload_round() == 1
        [new] = await objects(ck)  # the refused older copy went with the committed newer one
        assert new.object_id != old.object_id
        assert new.state == "committed"

    run(rig, body)


def test_a_commit_refused_for_another_reason_is_refused(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        original = ck.store.route

        def route(method: str, path: str, body: Any) -> Any:
            if path.endswith("/commit"):
                return 400, {"error": "request_invalid", "detail": {"pointers": ["/manifest/epoch"]}}
            return original(method, path, body)

        ck.store.route = route  # type: ignore[method-assign]
        assert await taken(ck, sid) == "taken"
        assert (await objects(ck))[0].state == "refused"
        assert not any("upload_expired" in line for line in ck.lines)
        ck.store.route = original  # type: ignore[method-assign]
        ck.store.refuse["commit"] = (400, "request_invalid")  # without pointers
        ck.guest.archives[sid] = archive(work={"notes.txt": b"other"})
        assert await taken(ck, sid) == "taken"
        assert not any("upload_expired" in line for line in ck.lines)

    run(rig, body)


def test_working_sessions_are_checkpointed_periodically(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await worker.round()  # first sight: counted from now
        assert await objects(ck) == []
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_session SET last_at = last_at - interval '601 seconds'")
        assert await worker.round() == 1
        assert await worker.upload_round() == 1
        [obj] = await objects(ck)
        assert obj.state == "committed"
        # a request that arrived while a checkpoint ran stays due
        async with env.pool.connection() as conn:
            await store.mark_due(
                conn,
                session_id=sid,
                task_id=TASK,
                org_id=str(ck.pk.kit.guest.org_id),
                wg_id=WG,
                at=ck.contexts.now() + timedelta(seconds=1),
            )
            await store.taken(conn, sid, due_seq=0, sha256="0" * 64, workspace="full", at=ck.contexts.now())
            cur = await conn.execute(
                "SELECT due_at IS NOT NULL FROM runner.context_session WHERE session_id = %s", (sid,)
            )
            assert (await cur.fetchone()) == (True,)

    run(rig, body)


@pytest.mark.parametrize("ended", sorted(CHECKPOINT_STATES))
def test_a_turn_that_ends_during_a_periodic_export_gets_its_own_checkpoint(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    """Review 2 of #1144: the end of a turn marked while the periodic export of the same session runs kept the earlier
    due time (`mark_due`), so the take cleared it with its own request and the turn's end reached the hub only with the
    next checkpoint. Each mark is a request of its own (`due_seq`): the take leaves the later one due, and the next
    round takes the conversation as it is at the turn's end."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await worker.round()  # first sight: counted from now
        await idle_for(env, sid, 601)  # the periodic checkpoint is due
        export = ck.guest.export_context
        marked: list[str] = []

        async def turn_ends_meanwhile(sid_: str, write: Any, **limits: Any) -> None:
            await export(sid_, write, **limits)
            if not marked:  # the turn ends after the guest streamed the periodic archive, before its take
                marked.append(sid_)
                ck.guest.archives[sid_] = archive(transcript=SECOND_TURN)  # the turn's end: what the next export sees
                await observe(ck, sid_, state=ended, at=AT)

        monkeypatch.setattr(ck.guest, "export_context", turn_ends_meanwhile)
        assert await worker.round() == 1  # the periodic checkpoint
        assert marked == [sid]
        async with env.pool.connection() as conn:
            assert await store.pending(conn, sid)  # the turn's end is still due
        assert await worker.round() == 1  # and taken with its new content
        assert sum("checkpoint_taken" in line for line in ck.lines) == 2
        async with env.pool.connection() as conn:
            assert not await store.pending(conn, sid)

    run(rig, body)


def exports(ck: CKit) -> int:
    return sum(name == "export_context" for name, _ in ck.guest.calls)


def test_a_request_marked_while_the_take_waits_is_coalesced_into_it(rig: Rig) -> None:
    """Review 1 of #1172: `round` lists the requests before the session's lock and the export gate; a turn's end marked
    in between got a later number than the one listed, the export held it, and still it stayed due - a second export of
    the same state. The take reads the request again under the lock: it is coalesced, one export."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        listed = await due_now(ck, sid)
        await observe(ck, sid, state="idle", at=AT)  # the turn ends while the take waits for the lock
        assert await worker.take(listed) == "taken"
        async with env.pool.connection() as conn:
            assert not await store.pending(conn, sid)
        assert await worker.round() == 0
        assert exports(ck) == 1

    run(rig, body)


def test_a_request_taken_while_another_take_waited_is_not_exported_again(rig: Rig) -> None:
    """`round` and `flush_vm` may list the same session: the take that comes second finds nothing due and ends
    `settled` without an export."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        listed = await due_now(ck, sid)
        assert await worker.flush_vm((await ck.pk.vm()).id) == ["taken"]
        assert await worker.take(listed) == "settled"
        assert exports(ck) == 1

    run(rig, body)


def test_an_upload_expired_during_an_identical_export_is_taken_as_a_new_object(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1172: the hub expired an upload (`_expired`: `mark_due` with `forget`) while the next export of the
    same session ran and found its archive identical; that take wrote the old hash back, so every later export was
    identical too and no new object ever reached the hub. A forgotten hash stays forgotten for the later request."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        [expired] = await objects(ck)
        export = ck.guest.export_context

        async def expires_meanwhile(sid_: str, write: Any, **limits: Any) -> None:
            await export(sid_, write, **limits)
            if exports(ck) == 2:  # the identical export of the next request: the hub expires the upload meanwhile
                assert await worker._expired(expired, "not_found") == "expired"

        monkeypatch.setattr(ck.guest, "export_context", expires_meanwhile)
        assert await worker.take(await due_now(ck, sid)) == "identical"
        async with env.pool.connection() as conn:
            assert await store.pending(conn, sid)  # the expiry's request stays due ...
        assert await worker.round() == 1
        assert sum("checkpoint_taken" in line for line in ck.lines) == 2  # ... and is taken as a new object
        assert len([obj for obj in await objects(ck) if obj.object_id != expired.object_id]) == 1

    run(rig, body)


def test_a_request_marked_during_an_identical_export_keeps_the_hash(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #1172: only a request that forgot the hash keeps it forgotten. A turn's end marked during an
    identical export (no `forget`) stays due, and the take writes the hash, so the next round finds the unchanged
    archive identical and uploads no new object."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        before = len(await objects(ck))
        export = ck.guest.export_context

        async def turn_ends_meanwhile(sid_: str, write: Any, **limits: Any) -> None:
            await export(sid_, write, **limits)
            if exports(ck) == 2:  # the identical export of the next request: the turn ends, the archive unchanged
                await observe(ck, sid_, state="idle", at=AT)

        monkeypatch.setattr(ck.guest, "export_context", turn_ends_meanwhile)
        assert await worker.take(await due_now(ck, sid)) == "identical"
        async with env.pool.connection() as conn:
            assert await store.pending(conn, sid)  # the turn's end stays due ...
        assert await worker.round() == 1
        assert sum("checkpoint_identical" in line for line in ck.lines) == 2  # ... and its export is identical
        assert sum("checkpoint_taken" in line for line in ck.lines) == 1
        assert len(await objects(ck)) == before

    run(rig, body)


def test_a_drop_clears_only_the_request_it_read(rig: Rig) -> None:
    """`drop_due` like `taken`: a request marked after the dropped one was read stays due; every mark - `mark_due`,
    `mark_periodic`, `mark_vm_due` - is a new request."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        org = str(ck.pk.kit.guest.org_id)
        vm_id = (await ck.pk.vm()).id
        now = ck.contexts.now()
        async with env.pool.connection() as conn:
            assert await store.mark_periodic(conn, interval_s=600.0, at=now) == 0  # first sight
            await conn.execute("UPDATE runner.context_session SET last_at = last_at - interval '601 seconds'")
            assert await store.mark_periodic(conn, interval_s=600.0, at=now) == 1
            [periodic] = await store.due(conn, now)
            await store.mark_due(conn, session_id=sid, task_id=TASK, org_id=org, wg_id=WG, at=now)
            [ended] = await store.due(conn, now)
            assert (ended.due_at, ended.due_seq) == (periodic.due_at, periodic.due_seq + 1)  # the same time, later
            await store.drop_due(conn, sid, due_seq=periodic.due_seq, at=now)
            assert await store.pending(conn, sid)  # the later request stays
            assert await store.mark_vm_due(conn, vm_id, now) == 1
            [flushed] = await store.due_on_vm(conn, vm_id)
            assert flushed.due_seq == ended.due_seq + 1
            await store.drop_due(conn, sid, due_seq=ended.due_seq, at=now)
            assert await store.pending(conn, sid)
            await store.drop_due(conn, sid, due_seq=flushed.due_seq, at=now)
            assert not await store.pending(conn, sid)
            # a periodic request after that is a new one too: a take that read the one before (waiting for the
            # session's lock while another took it) leaves it due
            await conn.execute("UPDATE runner.context_session SET last_at = last_at - interval '601 seconds'")
            assert await store.mark_periodic(conn, interval_s=600.0, at=now) == 1
            [again] = await store.due(conn, now)
            assert again.due_seq == flushed.due_seq + 1
            await store.taken(conn, sid, due_seq=flushed.due_seq, sha256="0" * 64, workspace="git", at=now)
            assert await store.pending(conn, sid)
            await store.taken(conn, sid, due_seq=again.due_seq, sha256="0" * 64, workspace="git", at=now)
            assert not await store.pending(conn, sid)

    run(rig, body)


SECOND_TURN = TURN + (
    b'{"type":"user","message":{"role":"user","content":"again"}}\n'
    b'{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"done"}]}}\n'
)


async def idle_for(env: Any, sid: str, seconds: int) -> None:
    """The session's last checkpoint (or turn's start) lies `seconds` back: it sat idle that long."""
    async with env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.context_session SET last_at = last_at - %s * interval '1 second' WHERE session_id = %s",
            (seconds, sid),
        )


async def turn_start(ck: CKit, sid: str) -> None:
    """The guest's report of a turn's start: an accepted prompt (`agent_guest.prompts`), never a `working` record."""
    await observe(ck, sid, state="prompt_accepted", prompt_id=str(uuid.uuid4()), at=AT)


TURN_ENDS = ["idle", "suspended"]
"""States that end a turn and mark it ended (`contexts.session_state.CHECKPOINT_STATES`): an idle session and a
suspended one that a queued prompt resumes."""


@pytest.mark.parametrize("ended", TURN_ENDS)
def test_a_short_turn_after_a_long_idle_gets_one_checkpoint_at_its_end(rig: Rig, ended: str) -> None:
    """2026-12-13/14: a session idle for longer than the interval got a periodic checkpoint seconds after its next
    prompt (session 01a265b0: working 10:28:03, saved 10:28:14, idle 10:28:20, saved 10:28:42), so every short turn
    left two full copies. The interval counts working time: the turn's end alone takes its checkpoint - also after a
    turn that ended with the session suspended."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state=ended, at=AT)
        assert await worker.round() == 1
        assert len(await objects(ck)) == 1
        await idle_for(env, sid, 3600)
        ck.guest.archives[sid] = archive(transcript=SECOND_TURN)  # the next turn writes its prompt
        await turn_start(ck, sid)
        assert await worker.round() == 0  # no periodic checkpoint for the hour the session sat idle
        assert len(await objects(ck)) == 1
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 1  # the turn's end with its new content is taken
        assert len(await objects(ck)) == 2
        assert sum("checkpoint_taken" in line for line in ck.lines) == 2

    run(rig, body)


def test_a_long_turn_is_still_checkpointed_every_interval_of_work(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 1
        await idle_for(env, sid, 3600)
        ck.guest.archives[sid] = archive(transcript=SECOND_TURN)
        await turn_start(ck, sid)
        assert await worker.round() == 0
        await idle_for(env, sid, 601)  # the turn works longer than the interval
        assert await worker.round() == 1
        assert len(await objects(ck)) == 2

    run(rig, body)


def test_a_guest_working_in_the_middle_of_a_turn_does_not_move_the_clock(rig: Rig) -> None:
    """The guest repeats `working` when the Claude session ID changes in the middle of a turn (`agent_guest.transcript`,
    `tui_up`): no turn's start, so the periodic checkpoint of a long turn is not pushed back."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 1
        await idle_for(env, sid, 3600)
        ck.guest.archives[sid] = archive(transcript=SECOND_TURN)
        await turn_start(ck, sid)
        await idle_for(env, sid, 601)  # the turn works longer than the interval ...
        await observe(ck, sid, state="working", claude_session_id=str(uuid.uuid4()), at=AT)  # ... and its ID changes
        assert await worker.round() == 1  # its periodic checkpoint still comes
        assert len(await objects(ck)) == 2

    run(rig, body)


def test_a_prompt_accepted_inside_an_open_turn_does_not_move_the_clock(rig: Rig) -> None:
    """Review 2 of #1135: text typed into the pane while the session works is accepted as a prompt of the open turn
    (`agent_guest.prompts`), with no end of a turn before it. Only the prompt that opens a turn moves the clock, else
    each such prompt pushed the periodic checkpoint of a long turn back by up to the interval."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 1
        await idle_for(env, sid, 3600)
        ck.guest.archives[sid] = archive(transcript=SECOND_TURN)
        await turn_start(ck, sid)  # opens the turn: the clock starts here
        assert await worker.round() == 0
        await idle_for(env, sid, 590)  # 590 s of work ...
        await turn_start(ck, sid)  # ... a second prompt inside the same turn ...
        assert await worker.round() == 0
        await idle_for(env, sid, 20)  # ... and 20 s later the turn has worked 610 s
        assert await worker.round() == 1  # its periodic checkpoint comes
        assert len(await objects(ck)) == 2

    run(rig, body)


@pytest.mark.parametrize("ended", TURN_ENDS)
def test_a_turn_opened_while_its_end_checkpoint_is_due_ends_the_mark(rig: Rig, ended: str) -> None:
    """A queued prompt opens the next turn while the checkpoint of the turn before is still due: that prompt moves
    nothing (`due_at`), and it still ends the mark of the ended turn, so a prompt typed into the open turn later does
    not move the clock either."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state=ended, at=AT)
        assert await worker.round() == 1
        await idle_for(env, sid, 3600)
        await observe(ck, sid, state=ended, at=AT)  # the end of a turn: its checkpoint is due ...
        await turn_start(ck, sid)  # ... when the queued prompt opens the next turn
        assert await worker.round() == 1  # the due checkpoint
        await idle_for(env, sid, 590)
        await turn_start(ck, sid)  # a prompt typed into the open turn
        await idle_for(env, sid, 20)
        assert await worker.round() == 1  # 610 s of work: the periodic checkpoint comes

    run(rig, body)


def test_a_row_from_before_the_turn_mark_keeps_the_interval_of_the_release_before(rig: Rig) -> None:
    """A new formula, old data: the migration leaves `turn_ended` false on every existing row, so a session idle at the
    update gets its periodic checkpoint at its next turn as before - once, never later."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 1
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_session SET turn_ended = false WHERE session_id = %s", (sid,))
        await idle_for(env, sid, 3600)
        ck.guest.archives[sid] = archive(transcript=SECOND_TURN)
        await turn_start(ck, sid)
        assert await worker.round() == 1

    run(rig, body)


@pytest.mark.parametrize("dropped", [True, False])
def test_a_turn_after_an_unsaved_one_is_checkpointed_at_once(rig: Rig, dropped: bool) -> None:
    """The clock moves only after a taken request: a session whose last request was dropped, or one that is still due
    (postponed), keeps the time of its last checkpoint, so its next turn is saved in the first round as before."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, interval_s=600.0)
        worker = Checkpointer(ck.contexts)
        await observe(ck, sid, state="idle", at=AT)
        assert await worker.round() == 1
        ck.guest.archives[sid] = archive(transcript=SECOND_TURN)
        await turn_start(ck, sid)
        await observe(ck, sid, state="idle", at=AT)  # its end: a request the next round has not taken yet
        async with env.pool.connection() as conn:
            if dropped:
                [due] = await store.due(conn, ck.contexts.now())
                await store.drop_due(conn, sid, due_seq=due.due_seq, at=ck.contexts.now())
            else:
                await store.postpone(conn, sid, next_at=ck.contexts.now() + timedelta(hours=2))
        await idle_for(env, sid, 3600)
        await turn_start(ck, sid)
        async with env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT last_at <= %s FROM runner.context_session WHERE session_id = %s",
                (ck.contexts.now() - timedelta(seconds=3000), sid),
            )
            assert (await cur.fetchone()) == (True,)  # the clock did not move
            if dropped:
                assert await store.mark_periodic(conn, interval_s=600.0, at=ck.contexts.now()) == 1

    run(rig, body)


def test_an_unexpected_error_of_a_checkpoint_postpones_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        await due_now(ck, sid)
        ck.guest.fail["export_context"] = RuntimeError("boom")
        assert await Checkpointer(ck.contexts).round() == 1
        assert any("checkpoint_error" in line and "RuntimeError" in line for line in ck.lines)
        async with env.pool.connection() as conn:
            cur = await conn.execute("SELECT attempts FROM runner.context_session WHERE session_id = %s", (sid,))
            assert (await cur.fetchone()) == (1,)

    run(rig, body)


def test_the_cache_keeps_the_newest_object_per_task_and_its_size_limit_covers_every_object(rig: Rig) -> None:
    """Review no. 12: the limit holds for every object; only the newest of each task is always kept."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        worker = Checkpointer(ck.contexts)
        first = await taken(ck, sid)
        ck.guest.archives[sid] = archive(work={"notes.txt": b"changed"})
        later = ck.pk.kit.session_env.wall() + 10
        ck.pk.kit.session_env.wall = lambda: later
        second = await taken(ck, sid)
        assert (first, second) == ("taken", "taken")
        [kept] = await objects(ck)  # the older object of the task went with the newer one
        assert ck.contexts.cache.read_chunk(kept.task_id, kept.object_id, 0) is not None
        # an older object still being uploaded stays while the cache has room ...
        ck.store.refuse["put"] = (503, "unavailable")
        ck.guest.archives[sid] = archive(work={"notes.txt": b"third"})
        assert await taken(ck, sid) == "taken"
        ck.guest.archives[sid] = archive(work={"notes.txt": b"fourth"})
        ck.pk.kit.session_env.wall = lambda: later + 10
        assert await taken(ck, sid) == "taken"
        states = [row.state for row in await objects(ck)]
        assert states == ["sealed", "sealed"]
        # ... and goes when the cache is over its limit, whatever its state; the newest of the task stays
        ck.contexts.cache_bytes = 0
        newest, older = await objects(ck)
        assert await worker.evict() == [older.object_id]
        assert [row.object_id for row in await objects(ck)] == [newest.object_id]
        assert any("cache_full" in line for line in ck.lines)
        # an error while sealing removes the partial object
        ck.guest.archives[sid] = archive(work={"notes.txt": b"fifth"})
        cache = ck.contexts.cache

        def broken(task_id: str, object_id: str, index: int, data: bytes) -> None:
            raise OSError("disk full")

        cache.write_chunk = broken  # type: ignore[method-assign]
        await due_now(ck, sid)
        assert await worker.round() == 1
        assert len(await objects(ck)) == 1
        assert any("checkpoint_error" in line and "OSError" in line for line in ck.lines)

    run(rig, body)


def test_the_cache_keeps_the_newest_object_of_every_task(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        other = await ck.pk.add_session(2, state="idle", task=session_id(40))
        ck.guest.archives[other] = archive(session_id=other, task_id=session_id(40))
        assert await taken(ck, sid) == "taken"
        assert await taken(ck, other) == "taken"
        ck.contexts.cache_bytes = 0
        assert await Checkpointer(ck.contexts).evict() == []
        assert len(await objects(ck)) == 2

    run(rig, body)


def test_a_refused_hub_answer_with_a_retry_code_is_retried(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await prepared(env)
        ck.hub.errors = [HubRefusal(429, "rate_limited")]
        assert await taken(ck, sid) == "taken"
        assert (await objects(ck))[0].state == "sealed"

    run(rig, body)


def test_a_vm_that_goes_away_has_the_checkpoints_of_its_sessions_taken_first(rig: Rig) -> None:
    """Review no. 2 (the hook of `vm.extensions`): before a VM is stopped or deleted, and a stopped VM with due
    checkpoints is kept instead of replaced."""

    async def body(env: Any) -> None:
        ck, sid = await prepared(env, state="working")
        await accept(env, sid)  # it worked: a due checkpoint keeps its stopped VM (HOT-24)
        ended = await ck.pk.add_session(2, state="stopped")
        row = await ck.pk.vm()
        assert not await vm_retire.pending(env.context, row)
        await vm_retire.flush(env.context, row)
        [obj] = await objects(ck)
        assert (obj.session_id, obj.state) == (sid, "sealed")  # the upload follows in its own loop
        assert ck.contexts.upload_wake.is_set()
        assert await objects_due(ck, row.id) == []
        assert all(value[0] != ended for name, value in ck.guest.calls if name == "export_context")
        assert any(f"vm_flushed vm_id={row.id} checkpoints=1" in line for line in ck.lines)
        await due_now(ck, sid)
        assert await vm_retire.pending(env.context, row)
        # a device that is not enrolled has nothing to take
        bare = SimpleNamespace(identity=None)
        await vm_retire.flush(bare, row)
        assert not await vm_retire.pending(bare, row)

    run(rig, body)
