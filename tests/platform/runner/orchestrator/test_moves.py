"""U-RUN-orchestrator (the move to another VM, ADR-320 section 4; 05-runner.md section 17.7): the runner reads the
claimed orchestrator's state from the guest, seals it under the task owner's newest credential key and keeps it only
in its store, again whenever it changed; it measures the claim in the session's VM and reports each change to the hub
(outbox item `orchestrator_claim`), and it restores the kept state only when the hub orders it. A state copied to
another session, a missing credential key or a refusing guest never reaches a VM; the golden switch moves a paused
orchestrator session only when its state is kept, and holds every other one whatever another hook says.

The scenarios at the end run the whole path of the runner with its real store and a guest double per VM: claimed on
one VM -> the golden switch's pause, its final read and the new VM (and the same for a VM made anew after a failed
restart and for a move for lack of room) -> the session runs on the new VM -> the runner reports the claim missing ->
the hub's order `restore` -> the new guest takes the state -> the runner reports it claimed."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.contexts.cache import Cache
from agent_runner.contexts.env import ContextEnv
from agent_runner.contexts.env import install as install_contexts
from agent_runner.crypto.errors import CryptoError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.orchestrator import moves, reconcile, store, vm_retire
from agent_runner.orchestrator.env import install
from agent_runner.orgs.keys import store_scope_key
from agent_runner.sessions import records
from agent_runner.sync.http import HubTransportError
from agent_runner.vm.extensions import MISSING, Retire, RetireHook
from tests.platform.runner.orchestrator.kit import OTHER, OTHER_VM, OWNER, VM, Kit, run

CK = bytes(range(32))
CK2 = bytes(range(1, 33))
EXPORTED = {"files": {"agent.key": "a2V5"}}
UNKNOWN = "00000000-0000-7000-8000-00000000000a"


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
    async with k.env.sessions.transaction() as conn:
        return await records.get(conn, sid)


async def _row(k: Kit, sid: str) -> store.Pairing:
    async with k.env.sessions.transaction() as conn:
        found = await store.get(conn, sid)
    assert found is not None
    return found


async def _serves(k: Kit, sid: str, vm: str) -> bool:
    """Whether the prompts of the session on `vm` pass because its orchestrator is confirmed there (`gate`)."""
    async with k.env.sessions.transaction() as conn:
        found = await store.serving(conn, sid)
    assert found is not None
    return found.serves(vm)


async def _exec(k: Kit, sql: str, *params: object) -> None:
    async with k.env.sessions.transaction() as conn:
        await conn.execute(sql, params or None)


async def _move(k: Kit, sid: str, vm: str, state: str = "idle") -> None:
    async with k.env.sessions.transaction() as conn:
        await records.update(conn, sid, vm_id=vm, state=state)


def _claims(k: Kit) -> list[tuple[str, bool, str | None]]:
    return [(item["claim"], item["kept"], item["outcome"]) for item in k.outbox.of(moves.ITEM)]


def _restore_order(sid: str, pairing: str) -> Any:
    return {"orchestrators": [{"session_id": sid, "step": "restore", "pairing_id": pairing}]}


async def _reconcile(k: Kit, desired: Any) -> None:
    context = SimpleNamespace()
    install(context, k.env)
    await reconcile.step(cast(Any, SimpleNamespace(desired=desired, context=context)))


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
    assert moves.state_sha256(state) == moves.state_sha256({"files": {"a": "b"}, "pairing_id": "p"})
    assert moves.state_sha256(state) != moves.state_sha256({**state, "files": {}})


def test_the_measure_keeps_a_changed_state_and_reports_each_change_of_the_claim(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        sid = await _claimed(k)
        # without a credential key nothing is kept, but the claim is reported
        assert await moves.step(k.env) == ["cred_key_missing"]
        assert _claims(k) == [("claimed", False, None)]
        assert await moves.saved_state(k.env, sid) is None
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
        exported = {"pairing_id": k.guest.pairing_id, **EXPORTED}
        assert saved["sha256"] == moves.state_sha256(exported)
        opened = moves.open_state(
            CK2, saved["ct"], session_id=sid, pairing_id=k.guest.pairing_id, owner_id=OWNER, epoch=2
        )
        assert opened == exported
        # the same state again: nothing is kept anew, and the unchanged claim is not reported again
        assert await moves.step(k.env) == ["unchanged"]
        assert _claims(k) == [("claimed", False, None)]
        # the guest's state changed after the claim (its tool wrote): the new state is kept, never the claim's
        k.guest.exported = {"pairing_id": k.guest.pairing_id, "files": {"agent.key": "a2V5", "state.json": "e30"}}
        assert await moves.step(k.env) == ["saved"]
        assert (await moves.saved_state(k.env, sid))["sha256"] == moves.state_sha256(k.guest.exported)  # type: ignore[index]
        # a row kept before the digest existed is kept again at the next read
        await _exec(k, "UPDATE runner.orchestrator_state SET state_sha256 = NULL")
        assert await moves.step(k.env) == ["saved"]
        assert any("orchestrator_state saved" in line for line in k.lines)
        # a read that fails is no measurement
        k.guest.fail["export"] = GuestUnreachable("orchestrator")
        assert await moves.step(k.env) == ["save_failed"]
        k.guest.exported = {"pairing_id": "another", "files": {}}
        assert await moves.step(k.env) == ["save_invalid"]
        assert _claims(k) == [("claimed", False, None)]

    run(store_dsn, body)


def test_a_claim_this_device_never_saw_is_not_reported_missing(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await _ck(k)
        sid = await _claimed(k)
        # the guest claims in the background after the handover: no claim yet, nothing seen, nothing reported
        k.guest.fail["export"] = GuestRefused("orchestrator", 409, "state_conflict")
        assert await moves.step(k.env) == ["not_claimed"]
        assert k.outbox.items == []
        # a session that does not run on a running VM is not read at all
        await _move(k, sid, VM, "suspended")
        assert await moves.step(k.env) == []
        assert k.guest.of("export") == [sid]

    run(store_dsn, body)


def test_a_kept_state_whose_claim_was_never_reported_is_reported_missing(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        # a device updated while the claim was already lost: the state of the pairing kept here proves the claim
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        k.guest.claimed_on = {VM}
        sid = await _claimed(k)
        assert await moves.step(k.env) == ["saved"]
        await _exec(k, "UPDATE runner.orchestrator SET claim = NULL, claim_outcome = NULL")
        await _move(k, sid, OTHER_VM)
        assert await moves.step(k.env) == ["not_claimed"]
        assert _claims(k)[-1] == ("missing", True, None)
        assert (await _row(k, sid)).claim == "missing"
        # still missing: not reported again
        assert await moves.step(k.env) == ["not_claimed"]
        assert len(_claims(k)) == 2

    run(store_dsn, body)


def test_save_waits_for_the_claim_and_refuses_what_does_not_fit(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        sid = await _claimed(k)
        session = await _session(k, sid)
        row = store.Pairing(sid, k.guest.pairing_id, "handed_over")
        assert await moves.save(k.env, session, row) == "cred_key_missing"
        await _ck(k)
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
        k.guest.exported = None
        assert await moves.save(k.env, session, row) == "saved"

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
        assert await moves.restore(k.env, moved, saved) == "restored"
        assert k.guest.of("import") == [(sid, {"pairing_id": k.guest.pairing_id, **EXPORTED})] * 2
        assert (await moves.saved_state(k.env, sid))["vm_id"] == OTHER_VM  # type: ignore[index]
        # a new pairing of the session is kept anew, and its claim starts unreported
        k.guest.pairing_id = "01a22cdd-9c7d-7aaa-b550-000000000001"
        async with k.env.sessions.transaction() as conn:
            await store.register(conn, sid, k.guest.pairing_id, k.env.now())
            assert (await store.get(conn, sid)).claim is None  # type: ignore[union-attr]
            await store.handed_over(conn, sid, k.env.now())
        assert await moves.step(k.env) == ["saved"]
        # a row of a session this device does not know is left alone
        pairing = "01a22cdd-9c7d-7aaa-b550-0000000000aa"
        async with k.env.sessions.transaction() as conn:
            await store.register(conn, UNKNOWN, pairing, k.env.now())
            await store.handed_over(conn, UNKNOWN, k.env.now())
        assert await moves.step(k.env) == ["unchanged"]
        # the golden switch is told whose state is kept, and the row goes with the orchestrator row
        async with k.env.sessions.transaction() as conn:
            assert await moves.vouches(conn, [sid, UNKNOWN]) == {sid}
            assert await moves.vouches(conn, []) == set()
            await store.forget(conn, sid)
        assert await moves.saved_state(k.env, sid) is None

    run(store_dsn, body)


def test_the_restore_is_carried_out_only_as_the_hub_orders_and_reported(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        k.guest.claimed_on = {VM}
        sid = await _claimed(k)
        pairing = k.guest.pairing_id
        # an order for a pairing this device does not hold, or a session without a row, changes nothing
        assert await moves.restore_ordered(k.env, sid, "01a22cdd-9c7d-7aaa-b550-0000000000bb") == "not_ours"
        assert await moves.restore_ordered(k.env, UNKNOWN, pairing) == "not_ours"
        # nothing kept for the pairing: the claim is reported missing with nothing kept
        assert await moves.restore_ordered(k.env, sid, pairing) == "state_missing"
        assert _claims(k) == [("missing", False, "state_missing")]
        assert await moves.step(k.env) == ["saved"]
        assert _claims(k)[-1] == ("claimed", True, "state_missing")
        await _move(k, sid, OTHER_VM)
        # the runner does not restore by itself: it measures and reports
        assert await moves.step(k.env) == ["not_claimed"]
        assert k.guest.of("import") == []
        assert _claims(k)[-1] == ("missing", True, None)
        # a restore that fails keeps the claim missing and the state kept, reported once per outcome
        k.guest.fail["import"] = GuestUnreachable("orchestrator")
        assert await moves.restore_ordered(k.env, sid, pairing) == "restore_failed"
        assert _claims(k)[-1] == ("missing", True, "restore_failed")
        count = len(_claims(k))
        k.guest.fail["import"] = GuestUnreachable("orchestrator")
        assert await moves.restore_ordered(k.env, sid, pairing) == "restore_failed"
        assert len(_claims(k)) == count
        # a session that does not run takes no restore and reports nothing
        await _move(k, sid, OTHER_VM, "suspended")
        assert await moves.restore_ordered(k.env, sid, pairing) == "not_running"
        assert len(_claims(k)) == count
        await _move(k, sid, OTHER_VM)
        assert await moves.restore_ordered(k.env, sid, pairing) == "restored"
        assert _claims(k)[-1] == ("claimed", True, "restored")
        assert k.guest.claimed_on == {VM, OTHER_VM}
        assert await moves.step(k.env) == ["unchanged"]
        assert any("orchestrator_restore restored" in line for line in k.lines)
        # a kept state that no longer opens is a claim nothing can restore: one sealed under a credential key epoch
        # this device does not hold is nothing kept either (the hub marks it lost instead of ordering it forever)
        await _exec(k, "UPDATE runner.orchestrator_state SET epoch = 9")
        assert await moves.restore_ordered(k.env, sid, pairing) == "cred_key_missing"
        assert _claims(k)[-1] == ("missing", False, "cred_key_missing")
        await _exec(k, "UPDATE runner.orchestrator_state SET epoch = 1, ct = %s", b"\x00" * 40)
        assert await moves.restore_ordered(k.env, sid, pairing) == "state_invalid"
        assert _claims(k)[-1] == ("missing", False, "state_invalid")
        # a session this device no longer knows
        await _exec(k, "DELETE FROM runner.session WHERE id = %s", sid)
        assert await moves.restore_ordered(k.env, sid, pairing) == "state_missing"
        assert _claims(k)[-1] == ("missing", False, "state_missing")

    run(store_dsn, body)


def test_the_retire_hook_keeps_the_state_before_the_pause_and_holds_what_is_not_kept(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        sid = await _claimed(k)
        row = await k.vm()
        context = SimpleNamespace()
        # without an enrolled device nothing happens
        assert await vm_retire.checkpoints(None, row, [sid]) == {}
        assert await vm_retire.pause(None, row, [sid]) == {}
        await vm_retire.flush(None, row)
        assert await vm_retire.pending(context, row) is False
        install(context, k.env)
        # no state kept: the session is held, and the hold binds
        assert await vm_retire.checkpoints(context, row, [sid, UNKNOWN]) == {sid: MISSING}
        await _ck(k)
        # the golden switch's pause: the state is kept while the session still runs; the hook pauses nobody
        assert await vm_retire.pause(context, row, [sid, UNKNOWN]) == {}
        assert await vm_retire.checkpoints(context, row, [sid]) == {sid: None}
        await _move(k, sid, VM, "suspended")
        # the final read before the stop finds a paused session: nothing new, the kept state stays
        await vm_retire.flush(context, row)
        assert any(f"orchestrator_state not_running session_id={sid}" in line for line in k.lines)
        assert await vm_retire.checkpoints(context, row, [sid]) == {sid: None}
        await _move(k, sid, VM)
        await vm_retire.flush(context, row)
        assert k.guest.of("export") == [sid, sid]
        hook = vm_retire.RETIRE_HOOKS[0]
        assert (hook.name, hook.binds, hook.pause) == ("orchestrator.state", True, vm_retire.pause)

    run(store_dsn, body)


# -- the takeover by the next main session of the task (ADR-940 section 7, 2026-12-22) ------------------------------


async def _ended(k: Kit, sid: str, state: str = "stopped", *, ago: float = 60.0) -> None:
    """The session ended `ago` seconds before the runner's now (its VM is gone)."""
    await _exec(
        k,
        "UPDATE runner.session SET state = %s, ended_at = %s - make_interval(secs => %s) WHERE id = %s",
        state,
        k.env.now(),
        ago,
        sid,
    )


async def _marked(k: Kit) -> set[str]:
    """The sessions that are or were the main orchestrator for good (`store.mark`)."""
    async with k.env.sessions.transaction() as conn:
        cur = await conn.execute("SELECT session_id::text FROM runner.orchestrator_session")
        return {row[0] for row in await cur.fetchall()}


async def _forgotten(k: Kit) -> list[str]:
    from agent_runner.orchestrator import work  # noqa: PLC0415

    await work.sweep(k.env)
    async with k.env.sessions.transaction() as conn:
        return sorted(await store.session_ids(conn))


def test_the_next_main_session_takes_over_the_parked_orchestrator_of_its_task(store_dsn: str) -> None:
    """Task #1635 on Telegram: the hosted orchestrator's main session ended by itself and the monitor sweep placed a new
    one. The ended session's row and its kept state stay for it (the sweep keeps a parked row); the hub's `restore`
    for the new session, which has no row here, takes the state over: it opens under the ended session's AAD only,
    the new guest takes it, and the row and a state sealed anew belong to the new session, reported claimed."""

    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        k.guest.claimed_on = {VM}
        old = await _claimed(k)
        pairing = k.guest.pairing_id
        assert await moves.step(k.env) == ["saved"]
        await _ended(k, old, ago=40 * 3600.0)  # the starts in between failed for 40 hours
        assert await _forgotten(k) == [old]  # parked: the sweep keeps the row and its state
        new = await k.add_session(2, state="working", vm_id=OTHER_VM)
        await _reconcile(k, _restore_order(new, pairing))
        assert k.guest.of("import") == [(new, {"pairing_id": pairing, **EXPORTED})]
        assert _claims(k)[-1] == ("claimed", True, "restored")
        assert k.outbox.of(moves.ITEM)[-1]["session_id"] == new
        assert await _forgotten(k) == [new]  # the ended session's row went over to the new one
        assert (await _row(k, new)).state == "handed_over"
        assert await _serves(k, new, OTHER_VM)
        assert not await _serves(k, new, VM)
        saved = await moves.saved_state(k.env, new)
        assert saved is not None
        assert saved["vm_id"] == OTHER_VM
        opened = moves.open_state(CK, saved["ct"], session_id=new, pairing_id=pairing, owner_id=OWNER, epoch=1)
        assert opened == {"pairing_id": pairing, **EXPORTED}  # sealed anew for the new session
        assert any(f"orchestrator_adopted session_id={new} from_session={old}" in line for line in k.lines)
        # the hub's order once more before it has the report: the guest takes the same state unchanged
        await _reconcile(k, _restore_order(new, pairing))
        assert _claims(k)[-1] == ("claimed", True, "restored")

    run(store_dsn, body)


def test_a_takeover_survives_a_new_session_that_does_not_run_yet_and_a_failing_guest(store_dsn: str) -> None:
    """Review 2 of #1993: a transient state never ends the pairing. A new session that does not run reports nothing
    and keeps the parked row (the hub orders again); a guest that fails the import reports the claim missing with the
    state kept (the hub's restore bound ends one that keeps failing); the next order takes it over."""

    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        old = await _claimed(k)
        pairing = k.guest.pairing_id
        assert await moves.step(k.env) == ["saved"]
        await _ended(k, old)
        new = await k.add_session(2, state="suspended", vm_id=OTHER_VM)
        before = len(k.outbox.of(moves.ITEM))
        assert await moves.restore_ordered(k.env, new, pairing) == "not_running"
        assert len(k.outbox.of(moves.ITEM)) == before  # nothing reported
        assert await moves.saved_state(k.env, old) is not None  # the parked row and its state stay
        assert await _marked(k) == {old}
        await _move(k, new, OTHER_VM, "working")
        k.guest.fail["import"] = GuestUnreachable("orchestrator")
        assert await moves.restore_ordered(k.env, new, pairing) == "restore_failed"
        assert await _marked(k) == {old, new}  # the guest may have taken the state: no checkpoint of it from here on
        assert _claims(k)[-1] == ("missing", True, "restore_failed")
        assert k.outbox.of(moves.ITEM)[-1]["session_id"] == new
        assert await moves.saved_state(k.env, old) is not None
        # the same failure again is reported once per outcome (no hint loop with the hub)
        count = len(_claims(k))
        k.guest.fail["import"] = GuestUnreachable("orchestrator")
        assert await moves.restore_ordered(k.env, new, pairing) == "restore_failed"
        assert len(_claims(k)) == count
        assert await moves.restore_ordered(k.env, new, pairing) == "restored"
        assert _claims(k)[-1] == ("claimed", True, "restored")
        assert (await _row(k, new)).state == "handed_over"

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["registered", "registration unknown", "taken over", "takeover failed"])
def test_a_session_that_becomes_the_orchestrator_is_reported_at_once(store_dsn: str, tmp_path: Path, case: str) -> None:
    """Red before: the pairing changed what the device proves of the session's files, but nothing started the round that
    reports it, so the hub kept the older answer until the next poll of the export loop."""

    from agent_runner.orchestrator import work  # noqa: PLC0415

    async def body(k: Kit) -> None:
        await k.add_vm()
        await _ck(k)
        contexts = ContextEnv(
            sessions=k.env.sessions,
            hub=cast(Any, k.hub),
            signing_key=k.env.signing_key,
            cache=Cache(tmp_path / "contexts"),
            scratch=tmp_path,
        )
        k.env.sessions.context = SimpleNamespace()
        install_contexts(k.env.sessions.context, contexts)
        if case in ("registered", "registration unknown"):
            sid = await k.add_session()
            if case == "registration unknown":
                k.hub.fail[work.REGISTER] = HubTransportError("hub_unreachable")
            outcome = await work.run_item(k.env, work.Item(sid, "keys", None))
            assert outcome.startswith("registered" if case == "registered" else "register_unknown")
        else:
            old = await _claimed(k)
            assert await moves.step(k.env) == ["saved"]
            await _ended(k, old)
            sid = await k.add_session(2)
            assert not contexts.wake.is_set()
            if case == "takeover failed":
                k.guest.fail["import"] = GuestUnreachable("orchestrator")
            expected = "restored" if case == "taken over" else "restore_failed"
            assert await moves.restore_ordered(k.env, sid, k.guest.pairing_id) == expected
        assert sid in await _marked(k)
        assert contexts.wake.is_set()

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("other_owner", "other_owner"),
        ("child", "other_task"),
        ("expired", "expired"),
        ("running", "not_parked"),
        ("other_pairing", "not_parked"),
    ],
)
def test_a_parked_orchestrator_goes_to_no_other_owner_task_or_late_session(
    store_dsn: str, case: str, reason: str
) -> None:
    """The hub is untrusted: the device takes a parked orchestrator over only for a main session of the same task and
    owner, while the ended session's row is parked (ended, within `TAKEOVER_SECONDS`) and holds the ordered pairing.
    Anything else reports `missing` with nothing kept, so the hub revokes the agent at once; nothing reaches a VM."""

    async def body(k: Kit) -> None:
        from agent_runner.orchestrator import work  # noqa: PLC0415

        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        old = await _claimed(k)
        pairing = k.guest.pairing_id
        assert await moves.step(k.env) == ["saved"]
        if case != "running":
            await _ended(k, old, ago=work.TAKEOVER_SECONDS + 60 if case == "expired" else 60)
        owner = OTHER if case == "other_owner" else OWNER
        new = await k.add_session(2, state="working", vm_id=OTHER_VM, owner=owner, depth=1 if case == "child" else 0)
        ordered = "01a22cdd-9c7d-7aaa-b550-0000000000cc" if case == "other_pairing" else pairing
        imports = len(k.guest.of("import"))
        assert await moves.restore_ordered(k.env, new, ordered) == "state_missing"
        assert len(k.guest.of("import")) == imports
        assert _claims(k)[-1] == ("missing", False, "state_missing")
        assert k.outbox.of(moves.ITEM)[-1]["session_id"] == new
        found = [line for line in k.lines if f"orchestrator_adopt state_missing session_id={new}" in line]
        # `work.fit` refuses a child, and a session of another owner in this private organization, before the rule
        expected = {"child": ("not_main",), "other_owner": ("other_owner", "owner_unknown")}
        assert found, k.lines
        assert found[-1].rsplit("reason=", 1)[1] in expected.get(case, (reason,)), found[-1]
        async with k.env.sessions.transaction() as conn:
            assert await store.get(conn, new) is None
        if case == "expired":
            assert old not in await _forgotten(k)  # past the bound the sweep forgets the parked row

    run(store_dsn, body)


@pytest.mark.parametrize("named", ["ended", "next"])
def test_a_withdrawn_parked_orchestrator_loses_its_kept_state_at_once(store_dsn: str, named: str) -> None:
    """Review 1 of #2583: the hub lists a parked pairing as revoked (its owner's revocation, a person's stop, a closed
    task, a new pairing). The device deletes the row and the sealed state at that reconcile, not 30 days after the end
    - also when the hub names the next session, whose restore never came. Another parked pairing stays."""

    async def body(k: Kit) -> None:
        await k.add_vm()
        await _ck(k)
        old = await _claimed(k)
        pairing = k.guest.pairing_id
        assert await moves.step(k.env) == ["saved"]
        await _ended(k, old)
        new = await k.add_session(2, state="working")
        other = {"session_id": old, "step": "revoked", "pairing_id": "01a22cdd-9c7d-7aaa-b550-0000000000cc"}
        await _reconcile(k, {"orchestrators": [other]})
        assert await moves.saved_state(k.env, old) is not None
        item = {"session_id": old if named == "ended" else new, "step": "revoked", "pairing_id": pairing}
        await _reconcile(k, {"orchestrators": [item]})
        assert await moves.saved_state(k.env, old) is None
        assert await _forgotten(k) == []
        assert k.guest.of("end") == [(old, pairing)]
        assert any(f"orchestrator_forgotten session_id={old}" in line for line in k.lines)
        await _reconcile(k, {"orchestrators": [item]})  # a repeat changes nothing
        assert k.guest.of("end") == [(old, pairing)]

    run(store_dsn, body)


def test_a_withdrawn_orchestrator_of_a_session_that_goes_on_loses_its_kept_state(store_dsn: str) -> None:
    """While the session goes on its row ends and stays (no checkpoint is taken), but the sealed state is deleted at
    that reconcile; the next steps keep nothing of it again. A revocation that reaches the device while the session is
    paused waits for the resume (review 1 of #2583): no guest can be told before, and a guest never told keeps its claim
    and refuses new keys, so the session could never be connected again."""

    from agent_runner.orchestrator import work  # noqa: PLC0415

    async def body(k: Kit) -> None:
        await k.add_vm()
        await _ck(k)
        sid = await _claimed(k)
        pairing = k.guest.pairing_id
        assert await moves.step(k.env) == ["saved"]
        before = await _row(k, sid)
        await _move(k, sid, VM, "suspended")
        revoked = {"orchestrators": [{"session_id": sid, "step": "revoked", "pairing_id": pairing}]}
        await _reconcile(k, revoked)
        assert k.guest.of("end") == []
        assert (await _row(k, sid)).state == "handed_over"
        await _move(k, sid, VM)
        await _reconcile(k, revoked)
        assert k.guest.of("end") == [(sid, pairing)]
        assert await moves.saved_state(k.env, sid) is None
        assert (await _row(k, sid)).state == "ended"
        await _reconcile(k, revoked)
        assert k.guest.of("end") == [(sid, pairing)]  # once
        assert await moves.step(k.env) == []
        # a save that read its row just before the revocation (a VM being retired) writes nothing back
        assert await moves.save(k.env, await _session(k, sid), before) == "withdrawn"
        assert await moves.saved_state(k.env, sid) is None
        # the owner connects the session anew: the guest is asked for fresh keys and they are registered
        assert await work.run_item(k.env, work.Item(sid, "keys", None)) == "registered"
        assert (await _row(k, sid)).state == "registered"

    run(store_dsn, body)


# -- the scenarios: a claimed orchestrator through a move of its VM -------------------------------------------------


async def _vouching(_context: Any, _row: Any, session_ids: list[str]) -> dict[str, str | None]:
    """A hook that vouches for every session (as the context hook does for a session that never worked)."""
    return dict.fromkeys(session_ids)


async def _nothing(_context: Any, _row: Any) -> None:
    return None


async def _keeps(_context: Any, _row: Any) -> bool:
    return False


async def _to_the_new_vm(k: Kit, sid: str, pairing: str) -> None:
    """The session runs on the new VM: measured missing, the hub orders the restore, the new guest takes the state."""
    await _move(k, sid, OTHER_VM)
    assert not await _serves(k, sid, OTHER_VM)  # the claim still stored is the former VM's
    await _reconcile(k, {"orchestrators": []})
    assert _claims(k)[-1] == ("missing", True, None)
    assert not await _serves(k, sid, OTHER_VM)
    assert k.guest.of("import") == []
    await _reconcile(k, _restore_order(sid, pairing))
    assert await _serves(k, sid, OTHER_VM)
    assert not await _serves(k, sid, VM)
    assert k.guest.of("import") == [(sid, {"pairing_id": pairing, **EXPORTED})]
    assert _claims(k)[-1] == ("claimed", True, "restored")
    assert k.guest.claimed_on == {VM, OTHER_VM}
    # the hub's order may come once more before it has the report: the guest takes the same state unchanged
    await _reconcile(k, _restore_order(sid, pairing))
    assert _claims(k)[-1] == ("claimed", True, "restored")


def test_scenario_golden_switch(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        k.guest.claimed_on = {VM}
        sid = await _claimed(k)
        pairing = k.guest.pairing_id
        context = SimpleNamespace()
        install(context, k.env)
        await _reconcile(k, {"orchestrators": []})
        assert _claims(k) == [("claimed", True, None)]
        # the golden switch pauses the idle session (the orchestrator hook keeps its state first), the session is
        # suspended, its VM is stopped (final read: nothing new) and the session is vouched for and moves
        k.guest.exported = {"pairing_id": pairing, **EXPORTED}
        retire = Retire(context, [RetireHook("a.vouch", _nothing, _keeps, _vouching), *vm_retire.RETIRE_HOOKS])
        assert await retire.pause(await k.vm(), [sid]) == {sid: False}
        await _move(k, sid, VM, "suspended")
        await retire.flush(await k.vm())
        assert await retire.checkpoints(await k.vm(), [sid]) == {sid: None}
        await _to_the_new_vm(k, sid, pairing)

    run(store_dsn, body)


def test_scenario_golden_switch_before_the_claim_was_ever_reported(store_dsn: str) -> None:
    """The guest claimed after the last measurement, so only the retire hook read the claim: the session on the new VM
    is no first connection, and its prompts wait there for the restore."""

    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        k.guest.claimed_on = {VM}
        sid = await _claimed(k)
        context = SimpleNamespace()
        install(context, k.env)
        assert await _serves(k, sid, OTHER_VM)  # nothing says yet that a claim was ever made: a first connection
        assert await vm_retire.pause(context, await k.vm(), [sid]) == {}
        assert _claims(k) == []
        assert (await _row(k, sid)).claim is None
        assert await _serves(k, sid, VM)
        await _move(k, sid, VM, "suspended")
        assert await vm_retire.checkpoints(context, await k.vm(), [sid]) == {sid: None}
        await _to_the_new_vm(k, sid, k.guest.pairing_id)

    run(store_dsn, body)


def test_a_state_is_never_kept_without_its_vm_confirmed(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both are written in one transaction: a kept state alone would let the session move as a first connection."""

    async def failing(*_args: object) -> None:
        raise RuntimeError("confirm")

    async def body(k: Kit) -> None:
        await k.add_vm()
        await _ck(k)
        sid = await _claimed(k)
        session, row = await _session(k, sid), await _row(k, sid)
        with monkeypatch.context() as patch:
            patch.setattr(store, "confirm", failing)
            with pytest.raises(RuntimeError):
                await moves.save(k.env, session, row)
        assert await moves.saved_state(k.env, sid) is None
        assert await moves.save(k.env, session, row) == "saved"
        assert await k.rows("SELECT confirmed_vm_id FROM runner.orchestrator") == [(VM,)]

    run(store_dsn, body)


def test_scenario_vm_made_anew_after_a_failed_restart(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        await _ck(k)
        k.guest.claimed_on = {VM}
        sid = await _claimed(k)
        await _reconcile(k, {"orchestrators": []})
        # the VM fails to start again and is set aside: no hook runs, the session resumes on a new VM
        await _exec(k, "UPDATE runner.vm SET state = 'stopped' WHERE id = %s", VM)
        await _to_the_new_vm(k, sid, k.guest.pairing_id)

    run(store_dsn, body)


def test_scenario_move_for_lack_of_room(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        await k.add_vm()
        await k.add_vm(OTHER_VM)
        k.guest.claimed_on = {VM}
        sid = await _claimed(k)
        context = SimpleNamespace()
        install(context, k.env)
        await _move(k, sid, VM, "suspended")
        retire = Retire(context, [RetireHook("a.vouch", _nothing, _keeps, _vouching), *vm_retire.RETIRE_HOOKS])
        # its state was never kept (no credential key): the hold binds, no other hook's vouch moves it
        assert await retire.checkpoints(await k.vm(), [sid]) == {sid: MISSING}
        await _ck(k)
        await _move(k, sid, VM)
        await _reconcile(k, {"orchestrators": []})
        await _move(k, sid, VM, "suspended")
        assert await retire.checkpoints(await k.vm(), [sid]) == {sid: None}
        await _to_the_new_vm(k, sid, k.guest.pairing_id)

    run(store_dsn, body)
