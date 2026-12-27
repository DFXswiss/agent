"""U-RUN-orchestrator (the hold of the prompts after a move, `orchestrator.gate`; ADR-320 section 4, 05-runner.md
section 17.7): the device applies the hub's rule `orchestrator_gate` with its own measurement of the VM that serves the
claimed orchestrator. The way of the prompts of a person through a whole move is
`prompts/test_orchestrator_moved.py`."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import agent_runner
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.orchestrator import gate, store
from agent_runner.sessions import records
from tests.platform.runner.orchestrator.kit import OTHER_VM, OWNER, VM, WALL, Kit, run, session_id

SINCE = "2026-11-18T07:00:00.000Z"
HOLD = 180
LINE = "agent.dfx.swiss instruction from: x"
PROMPT = "01a22cdd-9c7d-7aaa-b550-0000000000f1"


def _desired(k: Kit, sid: str, found: Any) -> None:
    k.env.sessions.desired = {"sessions": [{"session_id": sid, gate.FIELD: found}]}


def _wall(k: Kit, seconds: float) -> None:
    k.env.sessions.wall = lambda: WALL + seconds


async def _golden(k: Kit, *changes: str) -> None:
    async with k.env.sessions.transaction() as conn:
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at,"
            " state, guest_changes) VALUES ('g1', 'g', '2.1.330', '0.1.0', 'sha256:g', now(), 'ready', %s)",
            (list(changes),),
        )


async def _session(k: Kit, n: int = 1, *, state: str = "idle", vm: str | None = VM, change: bool = True) -> str:
    """A session of a VM whose guest takes an import before the first prompt, with the hub's rule."""
    if n == 1:
        await _golden(k, *([gate.GUEST.name] if change else []))
        await k.add_vm()
        await k.add_vm(OTHER_VM)
    sid = await k.add_session(n, state=state, vm_id=vm)
    _desired(k, sid, {"hold_s": HOLD, "since": None})
    return sid


async def _row(k: Kit, sid: str, *, state: str = "handed_over", claim: str | None = "claimed", vm: str = VM) -> None:
    """The session's orchestrator, last found claimed in `vm`."""
    async with k.env.sessions.transaction() as conn:
        await store.register(conn, sid, k.guest.pairing_id, k.env.now())
        if state != "registered":
            await store.handed_over(conn, sid, k.env.now())
        if claim is not None:
            await store.reported(conn, sid, k.guest.pairing_id, claim, None)
            await store.confirm(conn, sid, k.guest.pairing_id, vm)
        if state == "ended":
            assert await store.ended(conn, sid, k.guest.pairing_id)


async def _passed(k: Kit, sid: str, line: str | None = LINE, limit: int = 2048, vm: str = VM) -> str | None:
    return await gate.passed(k.env.sessions, sid, vm, PROMPT, line, limit=limit)


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ({"hold_s": 5, "since": SINCE}, gate.Rule(5, SINCE)),
        ({"hold_s": 0, "since": None}, gate.Rule(0, None)),
        ({"hold_s": 5, "since": 7}, gate.Rule(5, None)),
        ({"hold_s": -1, "since": None}, None),
        ({"hold_s": True, "since": None}, None),
        ({"hold_s": "5", "since": None}, None),
        ({}, None),
        ([], None),
        (None, None),
    ],
)
def test_the_rule_is_what_the_hub_names(found: Any, expected: gate.Rule | None) -> None:
    desired = {"sessions": [{"session_id": "s", gate.FIELD: found}]}
    assert gate.rule(desired, "s") == expected
    assert gate.rule(desired, "other") is None
    assert gate.rule(None, "s") is None


def test_a_session_without_a_rule_passes_and_reads_nothing(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        class NoStore:
            def __init__(self) -> None:
                self.desired = {"sessions": [{"session_id": "s"}]}

        assert await gate.unserved(NoStore(), "s") is None  # any use of the store or the clock would fail
        assert not await gate.holds(NoStore(), "s")
        assert not await gate.waking(NoStore(), "s")
        assert await gate.passed(NoStore(), "s", VM, PROMPT, LINE, limit=2048) == LINE
        # with a rule but no session here, or one without a VM: nothing to hold either
        _desired(k, session_id(9), {"hold_s": HOLD, "since": None})
        assert not await gate.holds(k.env.sessions, session_id(9))
        sid = await _session(k, vm=None)
        assert not await gate.holds(k.env.sessions, sid)

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("state", "claim", "vm", "held"),
    [
        ("registered", None, VM, False),  # a first pairing: its keys are drawn, nobody approved yet
        ("handed_over", None, VM, False),  # handed over for the first time: the guest claims in the background
        ("handed_over", "claimed", VM, False),
        ("handed_over", "claimed", OTHER_VM, True),  # moved: the claim still stored is the former VM's
        ("handed_over", "missing", VM, True),
        ("ended", "claimed", VM, True),
    ],
)
def test_only_the_claim_in_the_present_vm_lets_a_prompt_pass(
    store_dsn: str, state: str, claim: str | None, vm: str, *, held: bool
) -> None:
    async def body(k: Kit) -> None:
        sid = await _session(k)
        await _row(k, sid, state=state, claim=claim, vm=vm)
        assert await gate.holds(k.env.sessions, sid) is held
        if held:
            with pytest.raises(RunnerError) as refused:
                await _passed(k, sid)
            assert refused.value.code == gate.RESTORING
        else:
            assert await _passed(k, sid) == LINE
        if claim == "claimed" and state == "handed_over":
            # the VM named by the caller counts, before the session's row names it
            assert await gate.holds(k.env.sessions, sid, OTHER_VM) is not held

    run(store_dsn, body)


def test_the_hold_ends_with_the_claim_or_with_its_time(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        sid = await _session(k)
        await _row(k, sid, vm=OTHER_VM)
        env = k.env.sessions
        assert await gate.holds(env, sid)
        assert k.lines == [f"runner.session orchestrator_gate held session_id={sid} vm_id={VM} hold_s={HOLD}"]
        _wall(k, HOLD - 1)
        assert await gate.holds(env, sid)
        assert len(k.lines) == 1  # said at its begin
        _wall(k, HOLD)
        assert not await gate.holds(env, sid)
        since = records.time_text(WALL)
        assert await _passed(k, sid) == LINE + gate.NOTICE.format(since=since)
        assert k.lines[-1].endswith(
            f"orchestrator_gate without_tools session_id={sid} prompt_id={PROMPT} since={since}"
        )
        # the hub's time of the first report goes first; a line that would not fit, or none, stays as it is
        _desired(k, sid, {"hold_s": HOLD, "since": SINCE})
        assert await _passed(k, sid) == LINE + gate.NOTICE.format(since=SINCE)
        assert await _passed(k, sid, limit=len(LINE) + 10) == LINE
        assert await _passed(k, sid, line=None) is None
        # the claim is found here after all: nothing is said any more, and the time is forgotten
        async with env.transaction() as conn:
            await store.confirm(conn, sid, k.guest.pairing_id, VM)
        assert await _passed(k, sid) == LINE
        rows = await k.rows("SELECT confirmed_vm_id, held_vm_id, held_since FROM runner.orchestrator")
        assert rows == [(VM, None, None)]
        # another move starts a new time
        assert await gate.holds(env, sid, OTHER_VM)
        [(held_vm, at)] = await k.rows("SELECT held_vm_id, held_since FROM runner.orchestrator")
        assert (held_vm, at) == (OTHER_VM, datetime.fromtimestamp(WALL + HOLD, UTC))

    run(store_dsn, body)


def test_a_resume_begins_a_new_time_only_from_suspended(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        sid = await _session(k, state="suspended", vm=OTHER_VM)
        await _row(k, sid, vm=OTHER_VM)
        env = k.env.sessions

        async def session(state: str) -> records.LocalSession:
            async with env.transaction() as conn:
                await records.update(conn, sid, state=state)
                found = await records.get(conn, sid)
            assert found is not None
            return found

        assert not await gate.begins(env, await session("suspended"), OTHER_VM)  # back in its own VM
        assert await gate.begins(env, await session("suspended"), VM)
        _wall(k, HOLD)
        assert not await gate.begins(env, await session("resuming"), VM)  # the same wait
        assert await gate.begins(env, await session("suspended"), VM)
        # on its way back without its prompt, until it is ready or the time is over
        async with env.transaction() as conn:
            await records.update(conn, sid, vm_id=VM)
        await session("resuming")
        assert await gate.waking(env, sid)
        await session("idle")
        assert not await gate.waking(env, sid)
        await session("resuming")
        _wall(k, 2 * HOLD)
        assert not await gate.waking(env, sid)

    run(store_dsn, body)


def test_a_takeover_not_carried_out_yet_is_held_from_the_new_sessions_begin(store_dsn: str) -> None:
    """The hub gave a parked orchestrator to a new main session (ADR-940 section 7): it has no row here until the
    restore moved it (`moves.adopt`), so the time counts from the session itself and nothing is stored."""

    async def body(k: Kit) -> None:
        sid = await _session(k)
        env = k.env.sessions
        _wall(k, HOLD - 1)
        assert await gate.holds(env, sid)
        _wall(k, HOLD)
        assert not await gate.holds(env, sid)
        async with env.transaction() as conn:
            await records.update(conn, sid, ready_at=datetime.fromtimestamp(WALL + 60, UTC))
        assert await gate.holds(env, sid)
        _wall(k, HOLD + 60)
        assert await _passed(k, sid) == LINE + gate.NOTICE.format(since=records.time_text(WALL + 60))
        assert await k.rows("SELECT 1 FROM runner.orchestrator") == []

    run(store_dsn, body)


def test_a_guest_that_takes_no_import_before_a_prompt_is_not_held(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        sid = await _session(k, change=False)
        await _row(k, sid, vm=OTHER_VM)
        assert not await gate.holds(k.env.sessions, sid)
        assert await _passed(k, sid) == LINE

    run(store_dsn, body)


def test_before_the_first_device_state_only_a_handed_over_orchestrator_is_held(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        moved = await _session(k)
        ordinary = await _session(k, 2)
        env = k.env.sessions
        env.desired = None
        await _row(k, moved, vm=OTHER_VM)
        _wall(k, 100 * HOLD)
        assert await gate.holds(env, moved)
        assert not await gate.holds(env, ordinary)
        async with env.transaction() as conn:
            assert await store.ended(conn, moved, k.guest.pairing_id)
        assert not await gate.holds(env, moved)

    run(store_dsn, body)


def test_a_new_pairing_forgets_the_vm_and_the_time(store_dsn: str) -> None:
    async def body(k: Kit) -> None:
        sid = await _session(k)
        await _row(k, sid, vm=OTHER_VM)
        assert await gate.holds(k.env.sessions, sid)
        async with k.env.sessions.transaction() as conn:
            await store.register(conn, sid, k.guest.pairing_id, k.env.now())
            # a claim of another pairing confirms nothing
            await store.confirm(conn, sid, "01a22cdd-9c7d-7aaa-b550-0000000000bb", VM)
        assert await k.rows("SELECT confirmed_vm_id, held_vm_id, held_since FROM runner.orchestrator") == [
            (None, None, None)
        ]
        assert not await gate.holds(k.env.sessions, sid)

    run(store_dsn, body)


def test_every_registration_of_a_prompt_at_a_guest_asks_the_gate() -> None:
    """No way to the guest goes past the gate: `register_prompt` is called only where `gate.passed` was asked just
    before (`speaker.register`, which every other sender uses, and the hub's fix order)."""
    root = Path(agent_runner.__file__).parent
    callers = {
        str(path.relative_to(root)): text
        for path in sorted(root.rglob("*.py"))
        if re.search(r"await \w+\.register_prompt\(", text := path.read_text(encoding="utf-8"))
    }
    assert set(callers) == {"prompts/speaker.py", "github/autofix.py"}
    for name, text in callers.items():
        assert text.index("await gate.passed(") < text.index(".register_prompt("), name


def test_the_migration_confirms_the_vm_of_a_claim_measured_before(store_dsn: str) -> None:
    """The update of the runner holds no prompt of a session that did not move: a kept state whose claim is `claimed`
    or was never reported is confirmed on the VM it was read from; a missing claim, or one without a kept state, is
    not."""

    async def body(k: Kit) -> None:
        sql = (Path(agent_runner.__file__).parent / "store/migrations/20261226101959_orchestrator_gate.sql").read_text(
            encoding="utf-8"
        )
        update = sql[sql.index("UPDATE runner.orchestrator") :]
        sids = [await _session(k, n) for n in (1, 2, 3, 4)]
        async with k.env.sessions.transaction() as conn:
            cases = (("claimed", True), ("missing", True), ("claimed", False), (None, True))
            for sid, (claim, kept) in zip(sids, cases, strict=True):
                pairing = uuid7()  # unique per row
                await store.register(conn, sid, pairing, k.env.now())
                await store.handed_over(conn, sid, k.env.now())
                if claim is not None:
                    await store.reported(conn, sid, pairing, claim, None)
                if kept:
                    await conn.execute(
                        "INSERT INTO runner.orchestrator_state (session_id, pairing_id, owner_id, epoch, ct, vm_id,"
                        " saved_at) VALUES (%s, %s, %s, 1, %s, %s, now())",
                        (sid, pairing, OWNER, b"x" * 64, OTHER_VM),
                    )
            await conn.execute(update)
        rows = await k.rows("SELECT session_id::text, confirmed_vm_id FROM runner.orchestrator")
        assert dict(rows) == {sids[0]: OTHER_VM, sids[1]: None, sids[2]: None, sids[3]: OTHER_VM}

    run(store_dsn, body)
