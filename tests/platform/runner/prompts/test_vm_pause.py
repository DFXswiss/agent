"""U-RUN-prompts HOT-38: the idle main sessions of a VM that moves to the newest golden are paused at once
(`Deliverer.pause`, the retire hook `prompts.pause`), with the exceptions of the idle suspend."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agent_runner.prompts import deliver, vm_retire
from agent_runner.vm.extensions import retire_hooks

from ..reconcile.rig import Rig
from ..sessions.kit import session_id
from .kit import add_prompt, pull, run, setup


def test_idle_main_sessions_are_paused_at_once_and_nothing_else(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=3600)  # far from the idle time
        idle = await pk.add_session(state="idle")
        busy = await pk.add_session(2, state="idle")
        event_id = add_prompt(env, 1, "p")
        await pull(env)
        await pk.route(busy, 1, event_id)  # an open prompt: never paused
        orchestrator = await pk.add_session(3, state="idle")
        async with env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at, handed_over_at)"
                " VALUES (%s, %s, 'handed_over', now(), now())",
                (orchestrator, session_id(9)),
            )
        paused = await pk.add_session(4, state="suspended")
        working = await pk.add_session(5, state="working")
        child = await pk.add_session(6, state="idle", depth=1)
        unknown = session_id(7)
        found = await pk.deliverer.pause([idle, busy, orchestrator, paused, working, child, unknown])
        assert found == {
            idle: True,
            busy: False,
            orchestrator: False,
            paused: True,
            working: False,
            child: False,
            unknown: False,
        }
        assert [call for call in pk.guest.calls if call[0] == "control"] == [("control", (idle, "suspend"))]
        assert (await pk.session(idle)).state == "suspended"
        assert (await pk.session(working)).state == "working"

    run(rig, body)


def test_the_retire_hook_pauses_through_the_deliverer_of_the_daemon(rig: Rig) -> None:
    async def body(env: Any) -> None:
        pk = await setup(env, idle_seconds=3600)
        idle = await pk.add_session(state="idle")
        row = await pk.vm()
        context = SimpleNamespace(identity=None)
        assert await vm_retire.pause(context, row, [idle]) == {}  # not enrolled: nothing is paused
        deliver.install(context, pk.deliverer)
        assert await vm_retire.pause(context, row, [idle]) == {idle: True}
        await vm_retire.flush(context, row)  # nothing to take before a stop
        assert await vm_retire.pending(context, row) is False

    run(rig, body)


def test_the_prompts_area_registers_its_pause() -> None:
    (hook,) = [item for item in retire_hooks() if item.name == "prompts.pause"]
    assert hook.pause is vm_retire.pause
