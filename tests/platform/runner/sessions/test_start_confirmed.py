"""U-RUN-sessions (ADR-2928): a session the hub placed on another device never starts on the first one: the guest
session is created only after the hub took the session's `vm_ready` (`agent_runner.sync.confirm`)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from agent_runner.sessions.start import Starter
from agent_runner.sync.confirm import Confirmations

from ..reconcile.rig import Rig
from ..settle import until
from .kit import desired, kit, session_id
from .test_start import run


async def _unasked() -> Mapping[str, object]:
    raise AssertionError("the answer to the push decides")


def test_the_guest_session_is_created_only_after_the_hub_took_the_vm(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        confirmations = found.session_env.confirm = Confirmations(_unasked, ask_s=60)
        sid = session_id()
        start = asyncio.ensure_future(Starter(found.session_env).start(desired()))

        async def vm_ready() -> bool:
            return ("vm_ready", None) in await found.transitions(sid)

        await until(vm_ready, "the reported VM")
        await asyncio.sleep(0.05)
        assert not start.done()
        assert found.guest.names() == ["health"]  # nothing of the session runs while the hub has not answered
        confirmations.answered(sid, "ok")
        assert (await start).started
        assert found.guest.names() == ["health", "create_session", "put_credential"]
        confirmations.answered(sid, "rejected", "failed")  # the start ended: nothing is kept of it
        with pytest.raises(KeyError):
            await confirmations.outcome(sid)

    run(rig, body)


@pytest.mark.parametrize(
    ("hub_state", "ended"),
    [("failed", ("failed", "stalled")), ("stopped", ("stopped", None)), (None, ("stopped", None))],
)
def test_a_start_the_hub_withdrew_never_reaches_the_guest(
    rig: Rig, hub_state: str | None, ended: tuple[str, str | None]
) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        confirmations = found.session_env.confirm = Confirmations(_unasked, ask_s=60)
        sid = session_id()

        def withdraw() -> None:
            # the hub ended the session while its VM was made ready; the answer comes with the push of `vm_ready`
            confirmations.expect(sid)
            confirmations.answered(sid, "rejected", hub_state)

        found.vms.on_ensure = withdraw
        report = await Starter(found.session_env).start(desired())
        assert (report.started, report.reason) == (False, "ended")
        assert found.guest.names() == ["health"]
        assert (await found.transitions(sid))[-1] == ended
        stored = await found.stored(sid)
        assert (stored.state, stored.failure_reason) == ended
        assert await found.of_kind("event") == []  # the hub ended it: the chat gets no failure of this device
        assert any(f"start_withdrawn session_id={sid}" in line for line in found.lines)
        # the same session listed by a stale state is never started again
        assert (await Starter(found.session_env).start(desired())).reason == "known"

    run(rig, body)
