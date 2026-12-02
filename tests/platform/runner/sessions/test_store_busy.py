"""HOT-42: a busy store (`PoolTimeout`) fails no start and no resume - they queue (`sessions.gate`) and take their
steps up again - and the queue is shown to the metrics (`service.start_queue`)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from psycopg_pool import PoolTimeout

from agent_runner.prompts.resume import MAX_ATTEMPTS, Resumer
from agent_runner.sessions import service
from agent_runner.sessions.gate import QueueState
from agent_runner.sessions.service import SessionService, start_queue
from agent_runner.sessions.start import STORE_ATTEMPTS, Starter

from ..prompts.kit import setup
from ..reconcile.rig import Rig, standard_world
from .kit import desired, kit, session_id


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


def busy_for(found: Any, times: int) -> None:
    """The VM choice of the next `times` starts finds the store busy (`PoolTimeout`)."""
    left = [times]

    def ensure() -> None:
        found.vms.error = PoolTimeout() if left[0] > 0 else None
        left[0] -= 1

    found.vms.on_ensure = ensure


def test_a_start_that_found_the_store_busy_takes_its_steps_up_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        busy_for(found, STORE_ATTEMPTS - 1)
        report = await Starter(found.session_env).start(desired())
        assert report.started
        assert [line for line in found.lines if "start_deferred" in line] == [
            f"runner.session start_deferred session_id={session_id()} attempt={n} reason=store_busy"
            for n in range(1, STORE_ATTEMPTS)
        ]
        assert [state for state, _ in await found.transitions(session_id())] == [
            "vm_assigning",
            "vm_ready",
            "sandbox_ready",
            "agent_starting",
        ]

    run(rig, body)


def test_a_start_taken_up_again_keeps_the_path_of_its_first_run(rig: Rig) -> None:
    """Review of HOT-42: the store was busy after the VM was chosen (here: at the guest's health check); the second run
    finds the VM booked and running, but the start came the way the first run found (a new VM), not `running`."""

    async def body(env: Any) -> None:
        found = await kit(env)
        real = found.guest.health
        busy = [True]

        async def health(**kwargs: Any) -> Any:
            if busy[0]:
                busy[0] = False
                raise PoolTimeout()
            return await real(**kwargs)

        setattr(found.guest, "health", health)  # noqa: B010 - a method replaced on the fake
        report = await Starter(found.session_env).start(desired())
        assert report.started
        assert any("start_deferred" in line for line in found.lines)
        assert report.path == "clone"  # the kit made a new VM in the first run; before: `running`

    run(rig, body)


def test_a_store_that_stays_busy_fails_the_start_in_the_end(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        busy_for(found, STORE_ATTEMPTS)
        report = await Starter(found.session_env).start(desired())
        assert (report.started, report.reason) == (False, "agent_start_failed")
        assert any("start_error" in line and "error=PoolTimeout" in line for line in found.lines)

    run(rig, body)


def test_a_busy_store_after_the_guest_session_exists_fails_the_start_and_stops_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.guest.fail["put_credential"] = PoolTimeout()
        report = await Starter(found.session_env).start(desired())
        assert (report.started, report.reason) == (False, "agent_start_failed")
        assert ("control", (session_id(), "stop")) in found.guest.calls
        assert not [line for line in found.lines if "start_deferred" in line]

    run(rig, body)


def test_a_resume_that_found_the_store_busy_is_tried_again(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        resumer = Resumer(pk.kit.session_env)
        pk.kit.vms.error = PoolTimeout()
        assert await resumer.resume(await pk.session(sid)) == "retry"
        assert (
            f"runner.session resume_deferred session_id={sid} reason=store_busy attempt=1 guest_stopped=0" in pk.lines
        )
        pk.kit.vms.error = None
        assert await resumer.resume(await pk.session(sid)) == "resumed"
        assert resumer.attempts == {}

    run(rig, body)


def test_a_busy_store_after_the_guest_took_the_resume_stops_that_guest_session_first(rig: Rig) -> None:
    """Review of HOT-42: the store timed out after the guest created the session and its credential started the agent.
    The guest session is stopped before the resume is tried again, so no agent runs on while the session says
    `resuming` and the next attempt creates nothing twice."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        resumer = Resumer(pk.kit.session_env)
        pk.kit.guest.fail["put_credential"] = PoolTimeout()
        assert await resumer.resume(await pk.session(sid)) == "retry"
        assert ("control", (sid, "stop")) in pk.kit.guest.calls
        assert any(f"resume_deferred session_id={sid}" in line and "guest_stopped=1" in line for line in pk.lines)
        del pk.kit.guest.fail["put_credential"]
        assert await resumer.resume(await pk.session(sid)) == "resumed"

    run(rig, body)


def test_a_store_that_stays_busy_fails_the_resume_in_the_end(rig: Rig) -> None:
    """`resume_deferred` is bounded: after `MAX_ATTEMPTS` busy rounds the session fails instead of retrying forever."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session(state="suspended")
        resumer = Resumer(pk.kit.session_env)
        pk.kit.vms.error = PoolTimeout()
        answers = [await resumer.resume(await pk.session(sid)) for _ in range(MAX_ATTEMPTS)]
        assert answers == ["retry"] * (MAX_ATTEMPTS - 1) + ["agent_start_failed"]
        assert any("resume_error" in line and "error=PoolTimeout" in line for line in pk.lines)

    run(rig, body)


def test_the_queue_of_the_daemon_is_shown_once_the_service_exists(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        context = SimpleNamespace()
        assert start_queue(context) is None
        setattr(context, service.ATTRIBUTE, SessionService(found.session_env))
        assert start_queue(context) == QueueState(running=0, waiting=0, longest_wait_s=0.0)

    run(rig, body)
