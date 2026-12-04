"""The registry of a move of a task off this device (ADR-631, `agent_runner.sessions.moving`) and how the work VM
calls use it (`agent_runner.workvm.journal.Calls`): the gate and the leaving mark refuse a call before anything runs,
a call is counted the moment it is taken, and a call that ran is an effect of its task."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.sessions import moving
from agent_runner.sessions.moving import MOVING, Moves, effect_of, moves_of
from agent_runner.vm.records import VmRow
from agent_runner.workvm.journal import Calls

from ..workvm.kit import session

TASK = "0193000a-0000-7000-8000-0000000000a1"
SID = "0193000a-0000-7000-8000-0000000000a2"


def test_the_registry_closes_by_gate_or_leaving_mark_and_forgets_ended_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moves = Moves()
    assert not moves.closed(TASK, SID)
    moves.gated.add(TASK)
    assert moves.closed(TASK, "other")
    assert not moves.refuses("op", "other")
    moves.gated.clear()
    moves.leaving[SID] = TASK
    assert moves.closed(TASK, SID)
    assert not moves.closed(TASK, "other")
    assert moves.refuses("op", SID)
    moves.turn_began(SID, "p", None, 5.0)
    moves.turn_began("x", 12, "typed_prompt", 6.0)
    assert (moves.turns[SID], moves.turns["x"]) == (moving.Turn("p", None, 5.0), moving.Turn(None, "typed_prompt", 6.0))
    moves.effect(TASK, 9.0)
    moves.effect(TASK, 3.0)
    assert moves.effects[TASK] == 9.0
    moves.forget([SID, "unknown"])
    assert (moves.leaving, list(moves.turns)) == ({}, ["x"])
    monkeypatch.setattr(moving, "REFUSED_MAX", 2)
    for operation_id in ("a", "b", "c"):
        moves.refuse(operation_id)
    assert moves.refused == {"c"}
    assert moves.refuses("c", SID)


def test_an_effect_is_every_call_but_status_sync_and_a_start_that_only_goes_on() -> None:
    ran = {"status": "ok", "result": {"job_id": "j-000000000001"}}
    starting = {"status": "ok", "result": {"state": "starting", "workvm_id": "wvm-00000001"}}
    failed = {"status": "error", "error": {"error": "unavailable", "message": "x"}}
    assert [effect_of(tool, ran) for tool in ("workvm_exec", "workvm_browse", "workvm_kill", "browser_click")] == [
        True
    ] * 4
    assert [effect_of(tool, ran) for tool in ("workvm_status", "workvm_sync")] == [False, False]
    assert (effect_of("workvm_exec", starting), effect_of("workvm_exec", failed)) == (False, True)
    assert effect_of("workvm_output", {"status": "ok", "result": "text"})


def test_the_registry_lives_on_the_daemon_context() -> None:
    context = SimpleNamespace()
    assert moves_of(context) is moves_of(context)
    assert moves_of(None) is not moves_of(None)


@dataclass
class Guest:
    answers: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def __aenter__(self) -> Guest:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def answer_pending(self, pending_id: str, answer: dict[str, Any]) -> None:
        self.answers.append((pending_id, dict(answer)))


def test_calls_are_counted_when_taken_refused_while_moving_and_recorded_as_effects() -> None:
    """A call is in `running` before its task ran (a decision in the same step of the event loop sees it). Without work
    VMs a `workvm_exec` is answered `unavailable` - it may have reached the device, so it counts as an effect at the
    time it began; `workvm_status` never does. While the task's gate is closed the call is answered `MOVING`, runs
    nothing and is no effect; a profile's refusal stays `forbidden`."""

    async def main() -> list[Any]:
        guest = Guest()
        clock = iter([100.0, 200.0, 300.0, 400.0])
        context = SimpleNamespace()

        async def client(_vm: Any) -> Guest:
            return guest

        env = SimpleNamespace(context=context, wall=lambda: next(clock), client=client, log=lambda _text: None)
        calls, local, vm = Calls(None), session(SID, task_id=TASK), cast(VmRow, SimpleNamespace(id="vm-1"))
        exec_call = calls.spawn(env, vm, local, pending_id="p1", tool="workvm_exec", arguments={"command": "x"})
        counted = calls.running[SID]
        assert exec_call is not None
        await exec_call
        status = calls.spawn(env, vm, local, pending_id="p2", tool="workvm_status", arguments={})
        assert status is not None
        await status
        effects = dict(moves_of(context).effects)
        moves_of(context).gated.add(TASK)
        moved = calls.spawn(env, vm, local, pending_id="p3", tool="workvm_exec", arguments={"command": "x"})
        forbidden = calls.spawn(
            env, vm, local, pending_id="p4", tool="workvm_exec", arguments={"command": "x"}, refused="No."
        )
        assert moved is not None
        assert forbidden is not None
        await asyncio.gather(moved, forbidden)
        return [counted, effects, moves_of(context).effects, calls.running[SID], [a for _p, a in guest.answers]]

    counted, effects, after, running, answers = asyncio.run(main())
    assert (counted, effects, after, running) == (1, {TASK: 100.0}, {TASK: 100.0}, 0)
    assert answers[2] == {"status": "error", "error": {"error": "unavailable", "message": MOVING}}
    assert answers[3] == {"status": "error", "error": {"error": "forbidden", "message": "No."}}
