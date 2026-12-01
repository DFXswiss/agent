"""U-RUN-orchestrator (the move to another VM, ADR-113 section 4; 05-runner.md section 17.7): the runner reads the
claimed orchestrator's state from the guest, seals it under the task owner's newest credential key and keeps it only
in its store; when the session runs on another VM, the new guest gets it back. A state copied to another session, a
missing credential key or a refusing guest never reaches a VM; the golden switch moves a paused orchestrator session
whose state is kept."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto.errors import CryptoError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.orchestrator import moves, store, vm_retire
from agent_runner.orchestrator.env import install
from agent_runner.orgs.keys import store_scope_key
from tests.platform.runner.orchestrator.kit import OTHER_VM, OWNER, VM, Kit, run

CK = bytes(range(32))
CK2 = bytes(range(1, 33))


async def _ck(k: Kit, epoch: int = 1, key: bytes = CK) -> None:
    async with k.env.sessions.transaction() as conn:
        await store_scope_key(conn, k.env.sessions.storage_key, ("cred", OWNER, epoch), key, source="wrap")


async def _claimed(k: Kit, n: int = 1, *, state: str = "idle", vm: str = VM) -> str:
    sid = await k.add_session(n, state=state, vm_id=vm)
    async with k.env.sessions.transaction() as conn:
        await store.register(conn, sid, k.guest.pairing_id, k.env.now())
        await store.handed_over(conn, sid, k.env.now())
    return sid


async def _session(k: Kit, sid: str) -> Any:
    from agent_runner.sessions import records  # noqa: PLC0415

    async with k.env.sessions.transaction() as conn:
        return await records.get(conn, sid)


def test_the_state_is_sealed_under_the_credential_key_and_bound_to_its_session() -> None:
    state = {"pairing_id": "p", "files": {"a": "b"}}
    blob = moves.seal_state(CK, state, session_id="s", owner_id="o", epoch=2)
    assert moves.open_state(CK, blob, session_id="s", pairing_id="p", owner_id="o", epoch=2) == state
    for changed in ({"session_id": "x"}, {"pairing_id": "x"}, {"owner_id": "x"}, {"epoch": 3}):
        args: dict[str, Any] = {"session_id": "s", "pairing_id": "p", "owner_id": "o", "epoch": 2, **changed}
        with pytest.raises(CryptoError):
            moves.open_state(CK, blob, **args)
    with pytest.raises(CryptoError):
        moves.open_state(CK2, blob, session_id="s", pairing_id="p", owner_id="o", epoch=2)


def test_save_then_restore_on_another_vm(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        sid = await _claimed(k)
        assert await moves.step(k.env) == ["cred_key_missing"]
        await _ck(k, 1)
        await _ck(k, 2, CK2)
        assert await moves.step(k.env) == ["saved"]
        saved = await moves.saved_state(k.env, sid)
        assert saved is not None
        assert (saved["pairing_id"], saved["owner_id"], saved["epoch"], saved["vm_id"]) == (
            k.guest.pairing_id,
            OWNER,
            2,
            VM,
        )
        exported = {"pairing_id": k.guest.pairing_id, "files": {"agent.key": "a2V5"}}
        opened = moves.open_state(
            CK2, saved["ct"], session_id=sid, pairing_id=k.guest.pairing_id, owner_id=OWNER, epoch=2
        )
        assert opened == exported
        # nothing to do while the session stays on its VM
        assert await moves.step(k.env) == []
        # the session runs on another VM: the new guest gets the state back
        async with k.env.sessions.transaction() as conn:
            from agent_runner.sessions import records  # noqa: PLC0415

            await records.update(conn, sid, vm_id=OTHER_VM)
        assert await moves.step(k.env) == ["restored"]
        assert k.guest.of("import") == [(sid, exported)]
        assert (await moves.saved_state(k.env, sid))["vm_id"] == OTHER_VM  # type: ignore[index]
        assert any("orchestrator_state restored" in line for line in k.lines)
        # the golden switch is told that the paused session's state is kept
        async with k.env.sessions.transaction() as conn:
            assert await moves.vouches(conn, [sid, "00000000-0000-7000-8000-000000000000"]) == {sid}
            assert await moves.vouches(conn, []) == set()
        # the row goes with the orchestrator row
        async with k.env.sessions.transaction() as conn:
            await store.forget(conn, sid)
        assert await moves.saved_state(k.env, sid) is None

    run(store_dsn, body)


def test_save_waits_for_the_claim_and_refuses_what_does_not_fit(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await _ck(k)
        sid = await _claimed(k)
        session = await _session(k, sid)
        row = store.Pairing(sid, k.guest.pairing_id, "handed_over")
        k.guest.fail["export"] = GuestRefused("orchestrator", 409, "state_conflict")
        assert await moves.save(k.env, session, row) == "not_claimed"
        k.guest.fail["export"] = GuestRefused("orchestrator", 503, "unavailable")
        assert await moves.save(k.env, session, row) == "save_failed error=unavailable"
        k.guest.fail["export"] = GuestUnreachable("orchestrator")
        assert await moves.save(k.env, session, row) == "save_failed error=GuestUnreachable"
        k.guest.exported = {"pairing_id": "another", "files": {}}
        assert await moves.save(k.env, session, row) == "save_invalid"
        k.guest.exported = {"pairing_id": k.guest.pairing_id, "files": []}
        assert await moves.save(k.env, session, row) == "save_invalid"
        assert await moves.saved_state(k.env, sid) is None
        # a session that does not run on a running VM is never asked
        for n, state, vm in ((2, "suspended", VM), (4, "idle", None)):
            other = await k.add_session(n, state=state, vm_id=vm)
            assert await moves.save(k.env, await _session(k, other), row) == "not_running"
        stopped = await k.add_session(3, state="idle", vm_id=OTHER_VM)
        assert await moves.save(k.env, await _session(k, stopped), row) == "not_running"
        assert k.guest.of("export") == [sid] * 5

    run(store_dsn, body)


def test_restore_refuses_a_state_that_does_not_open(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        sid = await _claimed(k)
        assert await moves.step(k.env) == ["saved"]
        saved = await moves.saved_state(k.env, sid)
        assert saved is not None
        session = await _session(k, sid)
        moved = dataclasses.replace(session, vm_id=OTHER_VM)
        assert await moves.restore(k.env, moved, {**saved, "pairing_id": "x"}) == "state_invalid"
        assert await moves.restore(k.env, moved, {**saved, "epoch": 7}) == "cred_key_missing"
        k.guest.fail["import"] = GuestUnreachable("orchestrator")
        assert await moves.restore(k.env, moved, saved) == "restore_failed error=GuestUnreachable"
        paused = dataclasses.replace(session, state="suspended")
        assert await moves.restore(k.env, paused, saved) == "not_running"
        assert k.guest.of("import") == [(sid, {"pairing_id": k.guest.pairing_id, "files": {"agent.key": "a2V5"}})]
        # a new pairing of the session is saved anew
        k.guest.pairing_id = "01a22cdd-9c7d-7aaa-b550-000000000001"
        async with k.env.sessions.transaction() as conn:
            await store.register(conn, sid, k.guest.pairing_id, k.env.now())
            await store.handed_over(conn, sid, k.env.now())
        assert await moves.step(k.env) == ["saved"]
        # a row of a session this device does not know is left alone
        unknown, pairing = "00000000-0000-7000-8000-00000000000a", "01a22cdd-9c7d-7aaa-b550-0000000000aa"
        async with k.env.sessions.transaction() as conn:
            await store.register(conn, unknown, pairing, k.env.now())
            await store.handed_over(conn, unknown, k.env.now())
        assert await moves.step(k.env) == []

    run(store_dsn, body)


def test_the_retire_hook_saves_before_the_vm_goes_and_vouches_for_kept_states(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await _ck(k)
        sid = await _claimed(k)
        row = await k.vm()
        context = SimpleNamespace()
        # without an enrolled device nothing happens
        assert await vm_retire.checkpoints(None, row, [sid]) == {}
        await vm_retire.flush(None, row)
        assert await vm_retire.pending(context, row) is False
        install(context, k.env)
        assert await vm_retire.checkpoints(context, row, [sid]) == {}
        await vm_retire.flush(context, row)
        assert await vm_retire.checkpoints(context, row, [sid]) == {sid: None}
        assert any("orchestrator_state saved" in line for line in k.lines)
        assert vm_retire.RETIRE_HOOKS[0].name == "orchestrator.state"

    run(store_dsn, body)
