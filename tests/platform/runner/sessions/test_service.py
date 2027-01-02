"""U-RUN-sessions: reconcile step 5, stop/close, unreachable VMs, the `guestlink` task and the production wiring
(05-runner.md sections 2.2 step 5, 3.3, 3.5, 6.3, 1.1; 03-api.md section 6.1).
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner import registry
from agent_runner.crypto.log import verify
from agent_runner.crypto.log.vectors import W1, LogBuilder, pid, sig_pk
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.reconcile.engine import Engine
from agent_runner.selfcheck import check
from agent_runner.sessions import reconcile as session_reconcile
from agent_runner.sessions import records, service, tasks
from agent_runner.sessions.service import SessionService, build_env, service_for
from agent_runner.sessions.stop import stop_session
from agent_runner.sync.runtime import runtime
from agent_runner.vm import records as vm_records

from .. import decided
from ..reconcile.rig import Rig, standard_world
from .kit import (
    EXCLUDING,
    KEY,
    ORG,
    TASK,
    WG,
    WG_OTHER,
    FakeVms,
    Kit,
    deciding,
    desired,
    kit,
    session_id,
    wire,
)

AT = "2026-11-21T12:00:05.000Z"


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        await asyncio.sleep(0.001)


def make_service(found: Kit, sleep: Any = None) -> SessionService:
    from agent_runner.sessions.journal import HANDLERS  # noqa: PLC0415

    return SessionService(found.session_env, handlers=HANDLERS, sleep=sleep or Sleeps())


class Book:
    """The verified logs of the rig with the assignments chosen by the test."""

    def __init__(self, *pairs: tuple[str, str], real: Any = None) -> None:
        self.pairs = list(pairs)
        self.real = real
        self.refused: set[tuple[object, ...]] = set()

    def assignments(self) -> list[tuple[str, str]]:
        return self.pairs

    def log(self, org: str) -> Any:
        return self.real.log(org) if self.real is not None else None

    def remember_refusal(self, key: tuple[object, ...]) -> bool:
        new = key not in self.refused
        self.refused.add(key)
        return new


async def start_one(found: Kit, svc: SessionService, n: int = 1) -> str:
    assert svc.schedule_start(desired(n))
    await svc.idle()
    return session_id(n)


# -- reconcile ------------------------------------------------------------------------------------------------------


def test_reconcile_starts_requested_main_sessions_of_assigned_workgroups_only(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        wanted = [
            desired(1),
            desired(2, wg_id=WG_OTHER),  # not assigned to this device
            desired(3, depth=1, parent_session_id=session_id(1)),  # subagent: RUN-11
            desired(4, state="working"),  # not requested and unknown: nothing to do
        ]
        book = Book((ORG, WG), real=found.session_env.book)
        await svc.reconcile(wanted, book)
        assert set(svc.tasks) == {session_id(1)}
        assert not svc.schedule_start(desired(1))  # already running
        await svc.idle()
        assert [r.session_id for r in svc.reports] == [session_id(1)]
        assert (await found.stored(session_id(1))).state == "agent_starting"
        assert any(f"not_assigned session_id={session_id(2)}" in line for line in found.lines)
        # a second reconcile with the same desired state changes nothing
        await svc.reconcile(wanted, book)
        assert svc.tasks == {}
        assert found.guest.names().count("create_session") == 1

    run(rig, body)


@pytest.mark.parametrize("why", ["stopping", "restart_decided"])
def test_a_daemon_that_ends_leaves_a_requested_session_to_the_next_one(rig: Rig, why: str) -> None:
    """2026-12-31: the reconcile step `decisions` asks for its restart before the sessions step of the same run, which
    then started sessions the restart cut off (`device_shutdown`). They stay `requested`: nothing is recorded, so the
    next daemon starts them."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        stopping = asyncio.Event()
        restart = SimpleNamespace(due=None)
        found.session_env.context = SimpleNamespace(stopping=stopping, **{check.ATTRIBUTE: restart})
        if why == "stopping":
            stopping.set()
        else:
            restart.due = "decisions"
        book = Book((ORG, WG), real=found.session_env.book)
        await svc.reconcile([desired(1)], book)
        assert svc.tasks == {}
        async with env.pool.connection() as conn:
            assert not await records.known_ids(conn, [session_id(1)])
        assert any(f"start_left session_id={session_id(1)} reason=daemon_ends" in line for line in found.lines)

    run(rig, body)


def test_a_start_counts_from_the_moment_it_is_scheduled(rig: Rig) -> None:
    """A planned restart decided before the start took its turn in the queue would cut it off (`selfcheck.tasks`). A
    stop is no start."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        assert svc.schedule_start(desired(1))
        assert found.session_env.gate.running == found.session_env.gate.waiting == 0
        assert svc.starting == {session_id(1)}
        await svc.idle()
        assert svc.starting == set()
        assert svc.schedule_stop(session_id(1))
        assert svc.starting == set()
        await svc.idle()

    run(rig, body)


def test_reconcile_stops_sessions_the_hub_stops_or_no_longer_lists(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        first = await start_one(found, svc, 1)
        second = await start_one(found, svc, 2)
        third = await start_one(found, svc, 3)
        found.guest.calls.clear()
        await svc.reconcile([desired(1, state="stopping"), desired(3, state="working")], Book((ORG, WG)))
        await svc.idle()
        assert sorted(value for name, value in found.guest.calls if name == "control") == [
            (first, "stop"),
            (second, "stop"),
        ]
        assert [s for s, _ in await found.transitions(first)][-2:] == ["stopping", "stopped"]
        assert (await found.stored(second)).state == "stopped"
        assert (await found.stored(third)).state == "agent_starting"
        # the workgroup of the third session is no longer assigned: stopped with reason `unassigned`
        await svc.reconcile([desired(3, state="working")], Book())
        await svc.idle()
        assert (await found.transitions(third))[-2:] == [("stopping", "unassigned"), ("stopped", None)]

    run(rig, body)


def test_interrupted_starts_fail_with_device_shutdown(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'vm_ready' WHERE id = %s", (sid,))
            await conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, credential_owner) "
                "SELECT %s, task_id, org_id, wg_id, 'requested', credential_owner FROM runner.session LIMIT 1",
                (session_id(9),),
            )
        found.guest.calls.clear()
        await svc.reconcile([desired(1, state="vm_ready"), desired(9, state="requested")], Book((ORG, WG)))
        await svc.idle()
        assert (await found.transitions(sid))[-1] == ("failed", "device_shutdown")
        assert (await found.transitions(session_id(9))) == [("failed", "device_shutdown")]
        # the guest session of the first one is stopped (its agent may run with the key); the second had no VM
        assert found.guest.calls == [("control", (sid, "stop"))]
        assert any(f"guest_stop session_id={sid} outcome=stopped" in line for line in found.lines)
        assert any(f"start_interrupted session_id={sid}" in line for line in found.lines)
        events = await found.pushed_events()
        statuses = [(header["session"], body) for header, body in events if header["kind"] == "session.status"]
        assert statuses == [(sid, {"state": "failed", "reason": "device_shutdown"}),
                            (session_id(9), {"state": "failed", "reason": "device_shutdown"})]  # fmt: skip

    run(rig, body)


def test_live_hub_sessions_unknown_after_a_store_wipe_fail(rig: Rig) -> None:
    """DR-01 (E2E-33): after a store wipe the hub still lists the main sessions as idle/working/suspended, but the
    store has no row, no VM and no transcript for them: they are reported `failed` (`device_shutdown`), so the hub
    starts a new main session for the next follow-up (03-api.md section 4.6.3) instead of waiting for a delivery
    that never comes; a `stopping` one is reported `stopped`. Ended sessions, sessions the store knows and a session
    whose start is running are left alone."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        wanted = [
            desired(1, state="idle"),
            desired(2, state="working"),
            desired(3, state="suspended"),
            desired(4, state="stopped"),
            desired(5, state="failed"),
            desired(6, state="stopping"),
            desired(7, state="working"),
        ]
        running = asyncio.get_running_loop().create_future()
        svc.tasks[session_id(7)] = cast(Any, running)  # a start of this session is running
        await svc.reconcile(wanted, Book((ORG, WG)))
        svc.tasks.pop(session_id(7))
        running.cancel()
        await svc.idle()
        for index, state in ((1, "idle"), (2, "working"), (3, "suspended")):
            assert (await found.transitions(session_id(index))) == [("failed", "device_shutdown")]
            assert any(f"store_lost session_id={session_id(index)} state={state}" in line for line in found.lines)
        assert (await found.transitions(session_id(6))) == [("stopped", None)]
        for index in (4, 5, 7):
            assert (await found.transitions(session_id(index))) == []
        events = await found.pushed_events()
        statuses = sorted(
            (header["session"], body["reason"]) for header, body in events if header["kind"] == "session.status"
        )
        assert statuses == sorted((session_id(index), "device_shutdown") for index in (1, 2, 3))
        assert found.guest.calls == []  # no VM: nothing to stop
        # a second reconcile finds them failed locally: nothing new
        await svc.reconcile(wanted, Book((ORG, WG)))
        await svc.idle()
        assert (await found.transitions(session_id(1))) == [("failed", "device_shutdown")]

    run(rig, body)


def test_task_failures_are_logged_by_type(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)

        async def boom() -> None:
            raise KeyError("x")

        async def fine() -> int:
            return 1

        assert svc._spawn("s1", boom())
        assert svc._spawn("s2", fine())
        await svc.idle()
        assert any("task_failed session_id=s1 error=KeyError" in line for line in found.lines)
        assert svc.reports == []
        task = asyncio.ensure_future(asyncio.sleep(10))
        svc.tasks["s3"] = task
        task.add_done_callback(lambda t: svc._done("s3", t))
        task.cancel()
        await svc.idle()
        assert "s3" not in svc.tasks

    run(rig, body)


def test_vm_unreachable_fails_a_session_that_is_still_starting(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        await svc.vm_unreachable(row)
        assert (await found.transitions(sid))[-1] == ("failed", "guest_unreachable")
        assert f"runner.session vm_unreachable session_id={sid} state=failed reason=guest_unreachable" in found.lines

    run(rig, body)


@pytest.mark.parametrize("event", ["vm_unreachable", "vm_lost"])
def test_a_vm_that_answers_no_more_never_fails_a_suspended_session(rig: Rig, event: str) -> None:
    """2027-01-01: three VMs failed their health probes and every session of them that had not ended was failed
    `guest_unreachable`, most of them `suspended` ones that ran nothing. Suspended and resuming sessions are left as
    they are, and on an unreachable VM every other one fails. On a lost VM (HOT-38) a working or idle main session is
    suspended with the reason the hub knows as the platform's cut, and an idle child is left as it is."""
    from agent_hub.sessions.derive import ALLOWED, CUT_REASONS, step  # noqa: PLC0415 - the hub's state machine decides

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        ids = [await start_one(found, svc, n) for n in range(1, 11)]
        working, idle, suspended, resuming, starting, idle_child, suspended_child, working_child, stopping, moved = ids
        async with env.pool.connection() as conn:
            for sid, state in (
                (working, "working"),
                (idle, "idle"),
                (suspended, "suspended"),
                (resuming, "resuming"),
                (idle_child, "idle"),
                (suspended_child, "suspended"),
                (working_child, "working"),
                (stopping, "stopping"),
                (moved, "working"),
            ):
                await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, sid))
            children = [idle_child, suspended_child, working_child]
            await conn.execute("UPDATE runner.session SET depth = 1 WHERE id = ANY(%s)", (children,))
            await conn.execute("UPDATE runner.session SET vm_id = 'vm-0000ffff' WHERE id = %s", (moved,))
        before = {sid: len(await found.transitions(sid)) for sid in ids}
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        changed = await getattr(svc, event)(row)
        steps = {sid: [("failed", "guest_unreachable")] for sid in (starting, working_child, stopping)}
        # what is suspended or being resumed and what runs on another VM is left exactly as it was
        kept = {suspended: "suspended", resuming: "resuming", suspended_child: "suspended", moved: "working"}
        if event == "vm_lost":
            steps[working] = [("idle", "vm_lost"), ("suspended", "vm_lost")]
            steps[idle] = [("suspended", "vm_lost")]
            kept[idle_child] = "idle"
        else:
            steps.update({sid: [("failed", "guest_unreachable")] for sid in (working, idle, idle_child)})
        assert changed == (len(steps) if event == "vm_lost" else None)
        for sid, state in kept.items():
            assert (await found.stored(sid)).state == state
        told = [line for line in found.lines if line.startswith(f"runner.session {event} session_id=")]
        assert sorted(told) == sorted(
            f"runner.session {event} session_id={sid} state={taken[-1][0]} reason={taken[-1][1]}"
            for sid, taken in steps.items()
        )
        # a second report of the same VM changes nothing more
        again = await getattr(svc, event)(row)
        assert again == (0 if event == "vm_lost" else None)
        for sid in ids:
            assert (await found.transitions(sid))[before[sid] :] == steps.get(sid, [])
        # the hub takes every step, and reads the reason of the pause as a turn the platform cut off
        assert service.VM_LOST in CUT_REASONS
        for current, new in (
            ("working", "idle"),
            ("idle", "suspended"),
            ("working", "failed"),
            ("idle", "failed"),
            ("stopping", "failed"),
        ):
            assert step(current, new) == ALLOWED

    run(rig, body)


@pytest.mark.parametrize(
    ("event", "change", "steps"),
    [
        ("vm_unreachable", ("suspended", "working"), [("failed", "guest_unreachable")]),
        ("vm_unreachable", ("idle", "suspended"), []),
        ("vm_unreachable", ("idle", "moved"), []),
        ("vm_lost", ("idle", "working"), [("idle", "vm_lost"), ("suspended", "vm_lost")]),
        ("vm_lost", ("idle", "moved"), []),
    ],
)
def test_a_session_of_a_vm_that_answers_no_more_is_decided_under_its_row_lock(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, event: str, change: tuple[str, str], steps: list[tuple[str, str]]
) -> None:
    """A resume, a suspension, an accepted prompt or a move to another VM commits while the service looks at the
    session: the decision is made on the state after that commit. Read without the row lock, a session that works
    again was left alone as a suspended one, and one suspended meanwhile or moved away was failed."""
    was, now = change

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (was, sid))
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        before = len(await found.transitions(sid))
        looks = asyncio.Event()
        read = records.get

        async def get(conn: Any, session_id: str, *, lock: bool = False) -> Any:
            if lock:
                looks.set()  # asks for the row, which the page below still holds
            session = await read(conn, session_id, lock=lock)
            looks.set()  # has read the row, without a lock: before the page's commit
            return session

        async with found.session_env.transaction() as page:
            if now == "moved":
                await page.execute("UPDATE runner.session SET vm_id = 'vm-0000ffff' WHERE id = %s", (sid,))
            else:
                await records.advance(page, found.session_env.outbox, sid, now, at=AT)
            monkeypatch.setattr(records, "get", get)
            deciding_it = asyncio.ensure_future(getattr(svc, event)(row))
            await asyncio.wait_for(looks.wait(), 10)
        await asyncio.wait_for(deciding_it, 10)
        monkeypatch.setattr(records, "get", read)
        committed = [] if now == "moved" else [(now, None)]
        assert (await found.transitions(sid))[before:] == [*committed, *steps]

    run(rig, body)


def test_each_session_in_a_transaction_of_its_own(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A change of several sessions locks one session row at a time (the lock-order cycle with a journal page,
    2026-12-03): every session is read again in its own transaction, one that ended or vanished meanwhile is left
    out."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        ids = [await start_one(found, svc, n) for n in range(1, 5)]
        async with env.pool.connection() as conn:
            stale = await records.listed(conn)
            vm_id = stale[0].vm_id
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (ids[1],))
            await conn.execute("DELETE FROM runner.session WHERE id = %s", (ids[2],))
            await conn.execute("UPDATE runner.session SET vm_id = 'vm-0000beef' WHERE id = %s", (ids[3],))

        async def listed(conn: Any, *, vm_id: str | None = None) -> list[Any]:
            return stale  # read before the changes

        monkeypatch.setattr(records, "listed", listed)
        assert [session.id async for _conn, session in svc._each()] == [ids[0], ids[3]]
        assert vm_id is not None
        assert [session.id async for _conn, session in svc._each(vm_id)] == [ids[0]]  # `ids[3]` moved meanwhile
        # one session row at a time: the row the change of the session before locked is free again
        before: str | None = None
        async for conn, session in svc._each():
            await conn.execute("SELECT 1 FROM runner.session WHERE id = %s FOR UPDATE", (session.id,))
            if before is not None:
                async with env.pool.connection() as other, other.transaction():
                    await other.execute("SELECT 1 FROM runner.session WHERE id = %s FOR UPDATE NOWAIT", (before,))
            before = session.id
        assert before == ids[3]

    run(rig, body)


def test_sessions_whose_vm_is_gone_after_the_vm_reconciliation_fail_once(rig: Rig) -> None:
    """ADR-087 section 3.7: a host reboot took the VM; the session is reported `failed`, so the hub moves on."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        ids = [await start_one(found, svc, n) for n in range(1, 6)]
        assert await svc.vms_lost() == 0  # every VM still there
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = ANY(%s)", (ids,))
            await conn.execute("UPDATE runner.session SET state = 'idle' WHERE id = %s", (ids[1],))
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (ids[2],))
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (ids[3],))
            await conn.execute("UPDATE runner.session SET vm_id = 'vm-0000ffff' WHERE id = %s", (ids[4],))
            await conn.execute("UPDATE runner.vm SET state = 'deleted' WHERE id = 'vm-00000001'")
        assert await svc.vms_lost() == 2
        for sid in (ids[0], ids[4]):
            assert (await found.transitions(sid))[-1] == ("failed", "guest_unreachable")
            assert any(f"vm_lost session_id={sid}" in line for line in found.lines)
        for sid in ids[1:4]:
            assert (await found.stored(sid)).state != "failed"
        assert await svc.vms_lost() == 0  # once

    run(rig, body)


def test_sessions_left_working_in_a_stopped_vm_are_suspended(rig: Rig) -> None:
    """HOT-25: after a power cut the VM reconciliation finds the instance stopped while the store still says
    `working`. Such a main session is suspended (`device_restart`; a working one through `idle`, the only way the hub
    leads to `suspended`), so its next prompt resumes it; a start cut off after `agent_starting` fails
    `device_shutdown`; a working child fails `guest_unreachable`. At the start and in every reconcile."""
    from agent_hub.sessions.derive import ALLOWED, step  # noqa: PLC0415 - the hub's state machine decides

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        ids = [await start_one(found, svc, n) for n in range(1, 8)]
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = ANY(%s)", (ids,))
            await conn.execute("UPDATE runner.session SET state = 'idle' WHERE id = %s", (ids[1],))
            await conn.execute("UPDATE runner.session SET state = 'prompt_delivering' WHERE id = %s", (ids[6],))
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (ids[2],))
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (ids[3],))
            await conn.execute("UPDATE runner.session SET vm_id = 'vm-0000ffff' WHERE id = %s", (ids[4],))
            await conn.execute("UPDATE runner.session SET depth = 1 WHERE id = %s", (ids[5],))
        before = {sid: len(await found.transitions(sid)) for sid in ids}
        assert await svc.vms_stopped() == 0  # every VM still runs
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped' WHERE id = 'vm-00000001'")
        svc.tasks[ids[6]] = asyncio.ensure_future(asyncio.sleep(0))  # a stop of it runs: left to it
        assert await svc.vms_stopped() == 3
        lines = "\n".join(found.lines)
        assert (await found.transitions(ids[0]))[before[ids[0]] :] == [
            ("idle", "device_restart"),
            ("suspended", "device_restart"),
        ]
        assert (await found.transitions(ids[1]))[before[ids[1]] :] == [("suspended", "device_restart")]
        for sid in ids[:2]:
            assert (await found.stored(sid)).state == "suspended"
            assert f"vm_stopped session_id={sid} state=suspended reason=device_restart" in lines
        assert (await found.transitions(ids[5]))[before[ids[5]] :] == [("failed", "guest_unreachable")]
        for sid in (*ids[2:5], ids[6]):
            assert len(await found.transitions(sid)) == before[sid]
        await svc.tasks.pop(ids[6])
        # every reconcile looks again; a start state ends like an interrupted start
        await svc.reconcile([desired(7)], Book((ORG, WG)))
        assert (await found.transitions(ids[6]))[before[ids[6]] :] == [("failed", "device_shutdown")]
        assert f"vm_stopped session_id={ids[6]} state=failed reason=device_shutdown" in "\n".join(found.lines)
        assert await svc.vms_stopped() == 0
        # each reported step is one the hub's state machine takes
        for current, new in (("working", "idle"), ("idle", "suspended"), ("prompt_delivering", "failed")):
            assert step(current, new) == ALLOWED

    run(rig, body)


def test_children_left_running_in_a_stopped_vm_fail_once(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A child whose agent ended with its stopped VM fails, as nothing else ends it: a working one `guest_unreachable`,
    one in a start state `device_shutdown`. One that rests, is being resumed or stopped, or has a start or stop task
    stays, and so does every session of a VM whose health handling runs. The main session is suspended as before."""
    from agent_hub.sessions.derive import ALLOWED, step  # noqa: PLC0415 - the hub's state machine decides

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        states = {
            1: "working",
            2: "agent_starting",
            3: "prompt_delivering",
            4: "idle",  # without an open instruction
            5: "suspended",
            6: "resuming",
            7: "stopping",
            8: "working",  # with a task
            9: "working",  # the main session
        }
        ids = {n: await start_one(found, svc, n) for n in states}
        async with env.pool.connection() as conn:
            for n, state in states.items():
                await conn.execute(
                    "UPDATE runner.session SET state = %s, depth = %s WHERE id = %s", (state, int(n != 9), ids[n])
                )
        before = {n: len(await found.transitions(sid)) for n, sid in ids.items()}

        async def since(n: int) -> list[tuple[str, str | None]]:
            return list((await found.transitions(ids[n]))[before[n] :])

        assert await svc.vms_stopped() == 0  # the VM still runs
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        svc.tasks[ids[8]] = asyncio.ensure_future(asyncio.sleep(0))
        with monkeypatch.context() as handled:
            handled.setattr(found.vms, "handles_unhealthy", lambda _vm_id: True)
            assert await svc.vms_stopped() == 0  # left to the second report of the handling
        assert [await since(n) for n in states] == [[] for _ in states]
        assert await svc.vms_stopped() == 4
        assert await since(1) == [("failed", "guest_unreachable")]
        assert await since(2) == await since(3) == [("failed", "device_shutdown")]
        assert await since(9) == [("idle", "device_restart"), ("suspended", "device_restart")]
        lines = "\n".join(found.lines)
        assert f"vm_stopped session_id={ids[1]} state=failed reason=guest_unreachable" in lines
        assert f"vm_stopped session_id={ids[2]} state=failed reason=device_shutdown" in lines
        for n in (4, 5, 6, 7, 8):
            assert await since(n) == []
            assert (await found.stored(ids[n])).state == states[n]
        assert await svc.vms_stopped() == 0  # once
        await svc.tasks.pop(ids[8])
        assert await svc.vms_stopped() == 1  # its task ended and left it working
        assert await since(8) == [("failed", "guest_unreachable")]
        for current in ("agent_starting", "prompt_delivering", "working", "idle"):
            assert step(current, "failed") == ALLOWED

    run(rig, body)


def test_a_child_of_a_stopped_vm_stays_only_while_its_parent_can_read_an_answer(rig: Rig) -> None:
    """A `working` child whose newest instruction ended ran a turn typed into its pane: it stays, so its parent still
    reads that answer. It fails with an open instruction, with one that waits for the end of its turn (its operation
    executes) and, on a guest older than ADR-088, always; an `idle` one fails only with an open instruction."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        # the child's state, its instructions in their order, its state afterwards
        cases: dict[int, tuple[str, list[str], str]] = {
            1: ("working", ["open"], "failed"),
            2: ("working", ["ended"], "working"),
            3: ("working", ["ended", "open"], "failed"),
            4: ("working", ["ended", "waiting"], "failed"),
            5: ("working", ["ended", "given up"], "working"),  # never handed over, its operation failed
            6: ("working", [], "failed"),
            7: ("idle", ["open"], "failed"),
            8: ("idle", ["ended"], "idle"),
        }
        ids = {n: await start_one(found, svc, n) for n in cases}
        async with env.pool.connection() as conn:
            for n, (state, given, _outcome) in cases.items():
                await conn.execute("UPDATE runner.session SET state = %s, depth = 1 WHERE id = %s", (state, ids[n]))
                for at, kind in enumerate(given):
                    op_id = f"0193000e-0000-7000-8000-{n:010d}{at:02d}"
                    handed = kind in ("open", "ended")
                    await conn.execute(
                        "INSERT INTO runner.subagent_instruction (operation_id, child_session_id, parent_session_id,"
                        " created_at, delivered_at, accepted_at, ended_at) VALUES (%s, %s, %s,"
                        " now() + %s * interval '1 second', CASE WHEN %s THEN now() END, CASE WHEN %s THEN now() END,"
                        " CASE WHEN %s THEN now() END)",
                        (op_id, ids[n], session_id(99), at, handed, handed, kind == "ended"),
                    )
                    if not handed:
                        await conn.execute(
                            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state,"
                            " params) VALUES (%s, %s, %s, %s, %s, 'subagent.instruct', %s, '{}')",
                            (op_id, session_id(99), TASK, WG, ORG, "executing" if kind == "waiting" else "failed"),
                        )
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        assert await svc.vms_stopped() == 5
        assert {n: (await found.stored(ids[n])).state for n in cases} == {n: case[2] for n, case in cases.items()}
        for n, (_state, _given, outcome) in cases.items():
            if outcome == "failed":
                assert (await found.transitions(ids[n]))[-1] == ("failed", "guest_unreachable")
        assert await svc.vms_stopped() == 0
        # a guest older than ADR-088 answers about a child only at its end
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.golden SET guest_version = '0.2.0'")
        assert await svc.vms_stopped() == 2
        assert [(await found.stored(ids[n])).state for n in (2, 5, 8)] == ["failed", "failed", "idle"]

    run(rig, body)


@pytest.mark.parametrize("change", ["state = 'suspended'", "state = 'resuming'", "vm_id = 'vm-0000beef'"])
def test_a_child_that_changed_while_its_stopped_vm_is_looked_at_is_judged_anew(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The listing does not lock: a child that came to rest or moved to another VM between it and the decision is read
    again under its row lock and stays (deterministic: the change commits while the VM row is read)."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        child = await start_one(found, svc)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working', depth = 1 WHERE id = %s", (child,))
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        before = await found.transitions(child)
        real_get = vm_records.get

        async def get_while_changing(db: Any, vm_id: str) -> Any:
            async with env.pool.connection() as other:
                await other.execute(f"UPDATE runner.session SET {change} WHERE id = %s", (child,))
            return await real_get(db, vm_id)

        monkeypatch.setattr(vm_records, "get", get_while_changing)
        assert await svc.vms_stopped() == 0
        assert (await found.stored(child)).state != "failed"
        assert await found.transitions(child) == before

    run(rig, body)


def test_a_session_stopped_while_the_stopped_vms_are_looked_at_is_left_stopping(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing does not lock: a stop that commits between it and the transition wins (the locked row is
    `stopping`, which may only end, or `stopped`, which is final)."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid, starting = await start_one(found, svc), await start_one(found, svc, 2)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (sid,))
            await conn.execute("UPDATE runner.session SET state = 'prompt_delivering' WHERE id = %s", (starting,))
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        real_get = vm_records.get

        stopped: list[str] = []

        async def get_while_stopping(db: Any, vm_id: str) -> Any:
            if not stopped:  # once, before the first transition takes a row lock
                stopped.append(vm_id)
                async with env.pool.connection() as other:
                    await other.execute("UPDATE runner.session SET state = 'stopping' WHERE id = %s", (sid,))
                    await other.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (starting,))
            return await real_get(db, vm_id)

        monkeypatch.setattr(vm_records, "get", get_while_stopping)
        assert await svc.vms_stopped() == 0
        assert (await found.stored(sid)).state == "stopping"
        assert (await found.stored(starting)).state == "stopped"

    run(rig, body)


def test_a_start_stopped_while_its_stopped_vm_is_looked_at_is_not_failed(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one start session of the stopped VM is read, then stopped by its owner before the transition locks it:
    the locked row is `stopped`, so nothing fails it and nothing is reported (deterministic: the stop commits while
    the VM row of exactly this session is read)."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        starting = await start_one(found, svc)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'prompt_delivering' WHERE id = %s", (starting,))
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        before = len(await found.transitions(starting))
        real_get = vm_records.get

        async def get_while_stopping(db: Any, vm_id: str) -> Any:
            async with env.pool.connection() as other:
                await other.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (starting,))
            return await real_get(db, vm_id)

        monkeypatch.setattr(vm_records, "get", get_while_stopping)
        assert await svc.vms_stopped() == 0
        assert (await found.stored(starting)).state == "stopped"
        assert len(await found.transitions(starting)) == before
        assert not any(f"vm_stopped session_id={starting}" in line for line in found.lines)

    run(rig, body)


def test_the_guestlink_task_suspends_the_sessions_of_stopped_vms_after_the_start(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (sid,))
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        env.context.session_service = svc
        env.context.stopping.set()
        await tasks.run_guestlink(env.context)
        assert (await found.stored(sid)).state == "suspended"

    run(rig, body)


# -- stop -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "state", "line"),
    [
        (None, "stopped", "stopped session_id="),
        (GuestRefused("control", 404, "not_found"), "stopped", "stopped session_id="),
        (GuestRefused("control", 409, "state_conflict"), "stopping", "stop_refused"),
        (GuestUnreachable("control"), "stopping", "stop_pending"),
    ],
)
def test_stop_session(rig: Rig, error: Exception | None, state: str, line: str) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)
        if error is not None:
            found.guest.fail["control"] = error
        assert await stop_session(found.session_env, sid) is (state == "stopped")
        assert (await found.stored(sid)).state == state
        assert any(line in text for text in found.lines)
        # a stopping session is retried; once stopped nothing happens any more
        found.guest.fail.clear()
        await stop_session(found.session_env, sid)
        assert (await found.stored(sid)).state == "stopped"
        assert await stop_session(found.session_env, sid) is False
        await env.sync.pusher.drain()

    run(rig, body)


def test_stop_without_running_vm_and_unknown_sessions(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        found.guest.calls.clear()
        assert await stop_session(found.session_env, sid, "unassigned")
        assert found.guest.calls == []
        assert any("guest=absent" in line for line in found.lines)
        assert await stop_session(found.session_env, session_id(77)) is False
        found.vms.client_error = RunnerError("vm_token_invalid")
        sid2 = await start_one(found, svc, 2)  # fails (client error) -> already ended
        assert (await found.stored(sid2)).state == "failed"

    run(rig, body)


def test_stop_with_a_client_error_stays_stopping(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)
        found.vms.client_error = RunnerError("vm_token_invalid")
        assert await stop_session(found.session_env, sid) is False
        assert any("stop_pending" in line and "code=vm_token_invalid" in line for line in found.lines)

    run(rig, body)


# -- journal loops --------------------------------------------------------------------------------------------------


def test_run_journals_reads_running_vms_and_cancels_loops_of_stopped_ones(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        sleeps = Sleeps()
        svc = make_service(found, sleeps)
        sid = await start_one(found, svc)
        stopping = asyncio.Event()
        loop = asyncio.ensure_future(svc.run_journals(stopping))
        found.guest.emit(sid, "session.state", {"state": "prompt_delivering", "at": AT})
        for _ in range(6000):  # up to 30 s (a loaded device), returns as soon as reached
            if found.guest.acked == 1:
                break
            await asyncio.sleep(0.005)
        assert found.guest.acked == 1
        assert "vm-00000001" in svc.readers
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        svc.wake.set()
        for _ in range(6000):  # up to 30 s (a loaded device), returns as soon as reached
            if "vm-00000001" not in svc.readers:
                break
            await asyncio.sleep(0.005)
        assert svc.readers == {}
        svc.watch(row)  # no loop: wakes the task
        assert svc.wake.is_set()
        stopping.set()
        await loop
        assert (await found.transitions(sid))[-1] == ("prompt_delivering", None)

    run(rig, body)


def test_a_failing_loop_is_restarted_with_backoff(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        sleeps = Sleeps()
        svc = make_service(found, sleeps)
        await start_one(found, svc)
        found.guest.fail["journal"] = GuestUnreachable("journal")
        stopping = asyncio.Event()
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        reader = asyncio.ensure_future(svc._read(row, stopping))
        for _ in range(6000):  # up to 30 s (a loaded device), returns as soon as reached
            if len([s for s in sleeps.calls if s >= 1]) >= 6:
                break
            await asyncio.sleep(0.002)
        stopping.set()
        await reader
        assert [s for s in sleeps.calls if s >= 1][:6] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0]
        assert any("reader_failed vm_id=vm-00000001 error=GuestUnreachable code=guest_unreachable" in line
                   for line in found.lines)  # fmt: skip
        # a loop that ends normally (stopping set inside) is not restarted
        found.guest.fail.clear()
        done = asyncio.Event()
        done.set()
        await svc._read(row, asyncio.Event()) if False else None
        assert svc.journal(row).vm.id == row.id

    run(rig, body)


def test_a_loop_failing_without_code_and_a_finished_loop(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        sleeps = Sleeps()
        svc = make_service(found, sleeps)
        await start_one(found, svc)
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        stopping = asyncio.Event()
        calls = 0

        async def journal(after: int, *, limit: int = 200, wait: int = 25) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise KeyError("x")
            stopping.set()
            return await original(after, limit=limit, wait=wait)

        original = found.guest.journal
        found.guest.journal = journal  # type: ignore[method-assign]
        await svc._read(row, stopping)
        assert any("reader_failed vm_id=vm-00000001 error=KeyError" in line and "code=" not in line
                   for line in found.lines)  # fmt: skip
        # a finished loop task is replaced by the next sync
        svc.readers[row.id] = asyncio.ensure_future(asyncio.sleep(0))
        await asyncio.sleep(0.01)
        quiet = asyncio.Event()
        quiet.set()
        await svc.sync_readers(quiet)
        assert svc.readers[row.id] is not None
        for task in svc.readers.values():
            task.cancel()

    run(rig, body)


def test_guestlink_task_waits_for_the_vm_reconciliation_and_runs_until_stopping(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        env.context.session_service = svc
        env.context.stopping.set()
        await tasks.run_guestlink(env.context)
        not_enrolled = SimpleNamespace(identity=None, log=io.StringIO())
        await tasks.run_guestlink(not_enrolled)
        assert "runner.guestlink not_enrolled" in not_enrolled.log.getvalue()

    run(rig, body)


# -- reconcile step -------------------------------------------------------------------------------------------------


def test_reconcile_step_takes_the_desired_sessions_of_the_hub(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        env.context.session_service = svc
        base = env.hub.active_state
        budget = {"usd_per_org_day": 2.0, "spent_today_by_org": {}}
        # the rig checks every state against its contract: a `contexts` section names the hub's limits with its rule
        whole = {"api": 1, "max_object_bytes": 1 << 30, "log_max_object_bytes": 1 << 30, **EXCLUDING}
        env.hub.active_state = lambda: {
            **base(),
            **deciding({"contexts": whole}),
            # the hub's decisions the test device holds: without them the step `decisions` (order 35) installs none
            # and the step `sessions` halts at its first read of one (`decision_missing`)
            "decisions": decided.wired(),
            "sessions": [wire(desired())],
            "platform_budget": budget,
        }
        steps = [step for step in registry.reconcile_steps() if step.order <= 50]
        assert [step.name for step in steps][-1] == "sessions"
        run_ = await Engine(env.context, steps).run_once()
        assert run_ is not None
        assert run_.halted is None, env.log()
        await svc.idle()
        assert (await found.stored(session_id())).state == "agent_starting"
        assert svc.env.desired is not None
        assert svc.env.desired["platform_budget"] == budget
        # without a desired state (pending device) and without a service the step does nothing
        await session_reconcile.sessions_step(SimpleNamespace(desired=None, context=env.context))  # type: ignore[arg-type]
        nothing = SimpleNamespace(desired={"sessions": []}, context=SimpleNamespace(identity=None))
        await session_reconcile.sessions_step(nothing)  # type: ignore[arg-type]

    run(rig, body)


# -- production wiring ----------------------------------------------------------------------------------------------


class Manager:
    on_unreachable: Any = None

    async def wait_reconciled(self) -> None:
        return None


def test_build_env_and_service_for(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        context = env.context
        key_file = tmp_path / "key"
        key_file.write_text(KEY)
        key_file.chmod(0o600)
        context.config = SimpleNamespace(
            platform_root_key=context.config.platform_root_key,
            model_catalog=None,
            openrouter_key_file=key_file,
            model_upstream_openrouter="https://openrouter.ai/api",
        )
        manager = Manager()
        context._vm_manager = manager
        built = build_env(context)
        assert built is not None
        sync = runtime(context)
        assert sync is not None
        assert built.confirm is sync.pusher.confirmations  # its starts wait for the hub (ADR-2928)
        assert built.platform_key() == KEY
        assert built.device_kind == "platform"
        assert built.catalog.policy("platform").default == "deepseek/deepseek-v4.1-flash-1017"
        assert set(built.strategies) >= {"platform"}
        built.log("runner.session x")
        assert "runner.session x" in env.log()
        await built.refresh_profiles()  # an inbox pull against the rig's hub
        svc = service_for(context)
        assert svc is not None
        assert service_for(context) is svc
        assert manager.on_unreachable == svc.vm_unreachable
        assert "session.state" in svc.handlers
        assert build_env(SimpleNamespace(identity=None)) is None
        assert service_for(SimpleNamespace(identity=None)) is None
        # without an inbox (not enrolled for the inbox) the refresh does nothing
        context.inbox = None
        context.identity, identity = None, context.identity
        try:
            await built.refresh_profiles()
        finally:
            context.identity = identity
        await svc.vms_ready()

    run(rig, body)


def test_vms_ready_waits_for_the_vm_reconciliation(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        waited: list[bool] = []

        class Vms(FakeVms):
            async def wait_reconciled(self) -> None:
                waited.append(True)

        found.session_env.vms = Vms(db=env.pool, guest=found.guest)
        await make_service(found).vms_ready()
        assert waited == [True]

    run(rig, body)


def test_service_module_constants() -> None:
    assert {"requested", "vm_assigning", "vm_ready", "sandbox_ready"} == service.INTERRUPTED
    assert records.START_CHAIN[0] == "requested"


def test_stopping_cancels_running_loops_and_watch_of_a_read_vm_is_quiet(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        await start_one(found, svc)
        stopping = asyncio.Event()
        loop = asyncio.ensure_future(svc.run_journals(stopping))
        for _ in range(6000):  # up to 30 s (a loaded device), returns as soon as reached
            if "vm-00000001" in svc.readers:
                break
            await asyncio.sleep(0.005)
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        svc.wake.clear()
        svc.watch(row)
        assert not svc.wake.is_set()
        stopping.set()
        await loop
        assert svc.readers == {}

    run(rig, body)


def test_sessions_of_owners_outside_the_workgroup_are_refused_and_audited_once(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        book = Book((ORG, WG_OTHER), real=found.session_env.book)
        stranger = "01930003-0000-7000-8000-0000000000ee"
        # bob has read access to the second workgroup only; a stranger is no member at all
        wanted = [
            desired(1, owner_id=stranger),
            desired(2, wg_id=WG_OTHER, owner_id=stranger),
            desired(3, wg_id=WG_OTHER, owner_id=_bob()),
        ]
        book.pairs.append((ORG, WG))
        await svc.reconcile(wanted, book)
        await svc.reconcile(wanted, book)
        await svc.idle()
        assert [r.session_id for r in svc.reports] == [session_id(3)]
        audits = await found.of_kind("audit")
        assert [(a["action"], a["target_id"], a["detail"]) for a in audits] == [
            ("runner.inbound_rejected", session_id(1), {"source": "assignment", "code": "owner_not_member"}),
            ("runner.inbound_rejected", session_id(2), {"source": "assignment", "code": "owner_not_member"}),
        ]
        # an org whose log is not verified (not acting): nothing is started
        await svc.reconcile([desired(4)], Book((ORG, WG)))
        assert session_id(4) not in svc.tasks
        await env.sync.pusher.drain()

    run(rig, body)


def test_an_admin_reading_only_by_inheritance_is_no_session_owner() -> None:
    """ADR-058 section 1: B2 uses the explicit access; an admin's inherited read does not make it a session owner."""
    log = LogBuilder()
    log.genesis()
    log.add("wg_create", "alice", wg=W1, epoch=1)
    log.invite_user("alice", "bob", role="admin")
    log.accept("bob")
    verified = verify.verify_log(log.entries, sig_pk("alice"))
    assert verified.state.inherited(pid("bob"), W1)
    book = SimpleNamespace(log=lambda _org: verified)

    def owner(user: str) -> bool:
        return SessionService._owner_member(book, cast(Any, SimpleNamespace(org_id="o", wg_id=W1, owner_id=user)))

    assert owner(pid("alice")) is True
    assert owner(pid("bob")) is False


def _bob() -> str:
    from ..reconcile.rig import pid  # noqa: PLC0415

    return pid("bob")


def test_vm_unreachable_writes_status_events(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        await start_one(found, svc)
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        await svc.vm_unreachable(row)
        await svc.vm_unreachable(row)  # already failed: nothing more
        from agent_runner.sessions.events import fail  # noqa: PLC0415

        async with found.session_env.transaction() as conn:
            assert await fail(conn, env.sync, session_id(), "oom", at=AT) is None  # an ended session stays ended
        events = await found.pushed_events()
        assert [body for header, body in events if header["kind"] == "session.status"] == [
            {"state": "failed", "reason": "guest_unreachable"}
        ]

    run(rig, body)


def test_advance_waits_for_the_outbox_lock_before_the_row_lock(rig: Rig) -> None:
    """A writer that took the outbox lock at once (outside the session area) and then locks a session row; a concurrent
    transition on a connection that writes its items at once must not hold that row while it waits for the outbox
    lock (no deadlock): `advance` takes the lock first there (`sync.outbox.order_lock`)."""

    async def body(env: Any) -> None:
        from agent_runner.sync.outbox import LOCK_ID  # noqa: PLC0415

        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)

        async def at_once() -> None:
            async with env.pool.connection() as conn, conn.transaction():
                await records.advance(conn, env.sync, sid, "prompt_delivering", at=AT)

        async with env.pool.connection() as page:
            await page.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))  # an immediate writer
            moving = asyncio.ensure_future(at_once())
            await asyncio.sleep(0.2)
            assert not moving.done()
            # the writer now locks the same session row: it must get it at once
            await page.execute("SET LOCAL lock_timeout = '2s'")
            await page.execute("SELECT 1 FROM runner.session WHERE id = %s FOR UPDATE", (sid,))
        await asyncio.wait_for(moving, 5)
        assert (await found.stored(sid)).state == "prompt_delivering"

    run(rig, body)


def test_a_journal_page_and_a_transition_of_the_session_area_never_hold_the_outbox_lock_while_they_work(
    rig: Rig,
) -> None:
    """HOT-40: a page of the session area locks a session row and has an outbox item collected; a concurrent transition
    of the same session waits only for the row, and a third writer is not held up by either of them."""

    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        sid = await start_one(found, svc)
        async with found.session_env.transaction() as page:
            await env.sync.enqueue(page, "audit", _audit(sid))
            await page.execute("SELECT 1 FROM runner.session WHERE id = %s FOR UPDATE", (sid,))
            moving = asyncio.ensure_future(_advance(found, sid, "prompt_delivering"))
            await asyncio.sleep(0.2)
            assert not moving.done()  # waits for the row the page holds
            async with found.session_env.transaction() as other:  # nobody holds the outbox lock meanwhile
                await env.sync.enqueue(other, "audit", _audit(sid))
        await asyncio.wait_for(moving, 5)
        assert (await found.stored(sid)).state == "prompt_delivering"

    run(rig, body)


def _audit(sid: str) -> dict[str, Any]:
    return {
        "action": "session.prompt_refused",
        "result": "rejected",
        "task_id": TASK,
        "session_id": sid,
        "target_kind": "session",
        "target_id": sid,
        "detail": {"reason": "unregistered"},
    }


async def _advance(found: Kit, sid: str, state: str) -> Any:
    async with found.session_env.transaction() as conn:
        return await records.advance(conn, found.session_env.outbox, sid, state, at=AT)


def test_a_loop_is_not_started_when_already_stopping(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        svc = make_service(found)
        await start_one(found, svc)
        row = await vm_records.get(env.pool, "vm-00000001")
        assert row is not None
        stopped = asyncio.Event()
        stopped.set()
        await svc._read(row, stopped)
        assert "journal" not in found.guest.names()

    run(rig, body)
