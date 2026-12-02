"""U-RUN-sessions (HOT-51, owner's addendum of 2026-12-01): no session "working" without a running agent. The VM
`vm-54eeaeb1` ran out of memory at 21:40 CET, six agents ended, their units were gone, the guest answered `Request timed
out`, and the hub listed all six as working. The task `agent_liveness` reads the active agent units of each VM past the
guest (`VmManager.active_agents`) and ends a session whose unit is missing at `MISSES` reads in a row `failed`/
`agent_exited` - the hub then starts it again (`agent_hub.sessions.recovery`). Store, start, outbox and the fake guest
of the session kit are real; the read of the VM is the test's."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any

from agent_runner.prompts.deliver import Deliverer, install
from agent_runner.sessions import records
from agent_runner.sessions.service import ATTRIBUTE, SessionService
from agent_runner.sessions.start import Starter
from agent_runner.startguard import liveness, reconcile, tasks
from agent_runner.vm.records import VmRow

from ..reconcile.rig import Rig, standard_world
from .kit import Kit, desired, kit, session_id


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


class Units:
    """The read of the VM: the active agent units it answers, None while it does not answer."""

    def __init__(self) -> None:
        self.active: set[str] | None = set()
        self.asked: list[str] = []

    async def __call__(self, row: VmRow) -> set[str] | None:
        self.asked.append(row.id)
        return None if self.active is None else set(self.active)


async def working(env: Any, n: int = 1) -> tuple[Kit, SessionService]:
    found = await kit(env)
    for index in range(1, n + 1):
        assert (await Starter(found.session_env).start(desired(index))).started
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (session_id(index),))
    found.guest.calls.clear()
    service = SessionService(found.session_env)
    setattr(env.context, ATTRIBUTE, service)
    return found, service


async def tick(env: Any, units: Units) -> list[str]:
    ended = await liveness.run_once(env.context, units)
    await asyncio.gather(*getattr(env.context, reconcile.STOPS, set()))
    return ended


def test_a_session_whose_agent_is_gone_ends_and_is_reported(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, _service = await working(env, 2)
        first, second = session_id(1), session_id(2)
        units = Units()
        units.active = {second}  # only the second agent still runs
        for _ in range(liveness.MISSES - 1):
            assert await tick(env, units) == []
        assert (await found.stored(first)).state == "working"
        assert await tick(env, units) == [first]
        assert (await found.stored(first)).state == "failed"
        assert (await found.stored(second)).state == "working"
        assert (await found.transitions(first))[-1] == ("failed", "agent_exited")
        assert ("control", (first, "stop")) in found.guest.calls
        line = f"agent_gone session_id={first} vm_id=vm-00000001 misses={liveness.MISSES}"
        assert line in "\n".join(found.lines)
        assert liveness._misses(env.context) == {}
        assert units.asked.count("vm-00000001") == liveness.MISSES  # one read per VM and round
        await found.env.sync.pusher.drain()  # the contract-checking hub takes the transition

    run(rig, body)


def test_a_unit_that_is_back_or_a_vm_that_does_not_answer(rig: Rig) -> None:
    """A unit seen again resets the count (a reload restarts it); a VM that does not answer or does not run is not
    judged and keeps the count."""

    async def body(env: Any) -> None:
        found, _service = await working(env)
        sid = session_id()
        units = Units()
        await tick(env, units)
        assert liveness._misses(env.context) == {sid: 1}
        units.active = {sid}
        await tick(env, units)
        assert liveness._misses(env.context) == {}
        units.active = set()
        await tick(env, units)
        units.active = None
        for _ in range(liveness.MISSES):
            assert await tick(env, units) == []
        assert liveness._misses(env.context) == {sid: 1}
        units.active = set()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.vm SET state = 'stopped'")
        assert await tick(env, units) == []
        assert liveness._misses(env.context) == {sid: 1}
        assert (await found.stored(sid)).state == "working"

    run(rig, body)


def test_a_session_that_moved_on_or_is_not_watched(rig: Rig, monkeypatch: Any) -> None:
    """A session the guest suspended or ended meanwhile is not failed (its state is read again under the lock); a
    suspended session, one whose start or stop runs, and one without VM are not read at all."""

    async def body(env: Any) -> None:
        found, service = await working(env)
        sid = session_id()
        units = Units()
        listed = records.listed

        async def stale(conn: Any) -> Any:
            rows = await listed(conn)
            async with env.pool.connection() as other:  # read as working, then suspended by the idle timer
                await other.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (sid,))
            return rows

        monkeypatch.setattr(records, "listed", stale)
        for _ in range(liveness.MISSES):
            assert await tick(env, units) == []
        assert (await found.stored(sid)).state == "suspended"
        monkeypatch.setattr(records, "listed", listed)
        assert await tick(env, units) == []  # suspended: not watched, the count is dropped
        assert liveness._misses(env.context) == {}
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'idle' WHERE id = %s", (sid,))
        busy: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        service.tasks[sid] = asyncio.ensure_future(busy)  # its stop runs
        assert await tick(env, units) == []
        del service.tasks[sid]
        busy.cancel()
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (sid,))
        units.asked.clear()
        assert await tick(env, units) == []
        assert units.asked == []
        # read as working, then the session is gone from the store before the end: nothing to fail
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET vm_id = 'vm-00000001', state = 'working' WHERE id = %s", (sid,)
            )
        liveness._misses(env.context)[sid] = liveness.MISSES - 1

        async def vanished(conn: Any) -> Any:
            rows = await listed(conn)
            async with env.pool.connection() as other:
                await other.execute("DELETE FROM runner.session WHERE id = %s", (sid,))
            return rows

        monkeypatch.setattr(records, "listed", vanished)
        assert await tick(env, units) == []

    run(rig, body)


def test_the_prompt_deliverers_lock_is_held(rig: Rig) -> None:
    """With the prompt area installed the end waits for the deliverer's lock of the session: no prompt is handed over
    and no suspend or resume runs meanwhile."""

    async def body(env: Any) -> None:
        found, _service = await working(env)
        sid = session_id()
        deliverer = install(env.context, Deliverer(found.session_env, idle_seconds=3600.0))
        units = Units()
        for _ in range(liveness.MISSES - 1):
            await tick(env, units)
        async with deliverer.lock(sid):
            pending = asyncio.ensure_future(tick(env, units))
            await asyncio.sleep(0)
            assert (await found.stored(sid)).state == "working"
        assert await pending == [sid]

    run(rig, body)


def test_without_a_service_or_a_read_nothing_happens(rig: Rig) -> None:
    async def body(env: Any) -> None:
        assert await liveness.run_once(env.context, Units()) == []  # no session service yet
        found, service = await working(env)
        assert liveness.default_probe(service) is None  # the kit's VMs have no unit read
        assert await liveness.run_once(env.context) == []
        found.vms.active_agents = Units()  # type: ignore[attr-defined]
        assert liveness.default_probe(service) is found.vms.active_agents  # type: ignore[attr-defined]

    run(rig, body)


def test_the_daemon_task(monkeypatch: Any) -> None:
    assert [spec.name for spec in tasks.TASKS] == ["agent_liveness"]
    stopping = asyncio.Event()
    sleeps: list[float] = []
    calls: list[int] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            stopping.set()

    async def failing(_context: Any, _probe: Any = None) -> list[str]:
        calls.append(1)
        raise RuntimeError("store")

    log = io.StringIO()
    context = SimpleNamespace(stopping=stopping, host=SimpleNamespace(sleep=sleep), log=log)
    monkeypatch.setattr(liveness, "run_once", failing)
    asyncio.run(liveness.run(context))
    assert sleeps == [liveness.TICK_S, liveness.TICK_S]
    assert len(calls) == 2
    assert log.getvalue() == "runner.session agent_liveness_failed error=RuntimeError\n" * 2
