"""HOT-42, 1 December, one workgroup VM: two starts of a new task failed `agent_start_failed`
(`agent_start_timeout`) while their agents were still starting - `tools_ready` came after 130-551 s, once after the
start had been failed. A start never fails at a VM while another attempt is possible: an agent that makes progress
keeps its start, and one that makes none is set up again by the runner itself on another VM.

The tests use only what the runner had before HOT-42 (the start, reconcile step 56, the session kit), so they show
the old behaviour as red."""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner.orgs.book import book_for
from agent_runner.reconcile.engine import Run
from agent_runner.sessions.service import ATTRIBUTE, SessionService
from agent_runner.sessions.start import Starter
from agent_runner.startguard.reconcile import AGENT_START_TIMEOUT_S, STEPS

from ..reconcile.rig import Rig, standard_world
from .kit import OTHER_VM, Kit, deciding, desired, kit, session_id, wire


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


async def started(env: Any) -> tuple[Kit, SessionService, list[float]]:
    found = await kit(env)
    now = [1000.0]
    found.session_env.clock = lambda: now[0]
    assert (await Starter(found.session_env).start(desired())).started
    # the hub lists the starting session with its access order and names another VM for it by now: a start set up
    # again provisions that order there
    entry = wire(desired(state="agent_starting", vm=OTHER_VM))
    found.session_env.desired = deciding({"sessions": [entry]})
    found.guest.calls.clear()
    service = SessionService(found.session_env)
    setattr(env.context, ATTRIBUTE, service)
    return found, service, now


async def step(env: Any, service: SessionService) -> None:
    await STEPS[0].run(Run(context=env.context, sync=env.sync, book=book_for(env.context)))
    await service.idle()


def test_a_slow_agent_that_makes_progress_keeps_its_start(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, service, now = await started(env)
        sid = session_id()
        await step(env, service)
        for used in (2_000_000, 5_000_000, 9_000_000):  # 3 x 120 s: its sandbox keeps using CPU
            found.guest.cpu_usec = {sid: used}
            now[0] += AGENT_START_TIMEOUT_S
            await step(env, service)
        assert (await found.stored(sid)).state == "agent_starting"
        assert not [state for state, _ in await found.transitions(sid) if state == "failed"]

    run(rig, body)


def test_a_start_without_progress_is_set_up_again_on_another_vm_instead_of_failing(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found, service, now = await started(env)
        sid = session_id()
        old = (await found.stored(sid)).vm_id
        await step(env, service)
        now[0] += AGENT_START_TIMEOUT_S
        await step(env, service)
        moved = await found.stored(sid)
        assert moved.state == "agent_starting"
        assert moved.vm_id == OTHER_VM.id != old
        assert not [state for state, _ in await found.transitions(sid) if state == "failed"]
        assert ("control", (sid, "stop")) in found.guest.calls  # its old guest session goes

    run(rig, body)
