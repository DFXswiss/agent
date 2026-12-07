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
from agent_runner.workvm.manager import CallFailed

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
    moves.turn_began(SID, TASK, "p", None, 5.0)
    moves.effect(TASK)
    moves.effect(TASK)
    moves.turn_began("x", TASK, 12, "typed_prompt", 6.0)  # a turn remembers the task's count of effects then
    assert (moves.turns[SID], moves.turns["x"]) == (
        moving.Turn("p", None, 5.0, 0),
        moving.Turn(None, "typed_prompt", 6.0, 2),
    )
    assert (moves.effects[TASK], moves.effects_of("other")) == (2, 0)
    moves.forget([SID, "unknown"])
    assert (moves.leaving, list(moves.turns)) == ({}, ["x"])
    monkeypatch.setattr(moving, "REFUSED_MAX", 2)
    for operation_id in ("a", "b", "c"):
        moves.refuse(operation_id)
    assert moves.refused == {"c"}
    assert moves.refuses("c", SID)


def test_effects_and_ended_calls_are_kept_per_task_for_the_newest_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """`effects` counts the calls with an effect per task, `ended` the calls that ended; beyond `REFUSED_MAX` tasks the
    one touched longest ago goes from each."""
    monkeypatch.setattr(moving, "REFUSED_MAX", 2)
    moves = Moves()
    moves.effect("a")
    moves.effect("b")
    moves.effect("a")  # touched again: "b" is now the oldest
    moves.effect("c")
    assert moves.effects == {"a": 2, "c": 1}
    for task_id in ("a", "b", "a", "c"):
        moves.call_ended(task_id)
    assert [moves.calls_ended(task_id) for task_id in ("a", "b", "c")] == [2, 0, 1]


def test_turns_are_kept_for_the_newest_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #671, L3: `turns` is bounded like `effects` - a session that ended without the guest's report and
    without a releaser's prune leaves no entry for good: beyond `REFUSED_MAX` sessions the one whose turn began longest
    ago goes."""
    monkeypatch.setattr(moving, "REFUSED_MAX", 2)
    moves = Moves()
    for sid, at in (("a", 1.0), ("b", 2.0), ("a", 3.0), ("c", 4.0)):
        moves.turn_began(sid, TASK, None, None, at)
    assert {sid: turn.at for sid, turn in moves.turns.items()} == {"a": 3.0, "c": 4.0}


def test_an_effect_is_a_call_that_reached_a_vm_status_and_sync_aside() -> None:
    tools = ("workvm_exec", "workvm_browse", "workvm_kill", "workvm_output", "browser_click")
    assert [effect_of(tool, True) for tool in tools] == [True] * 5
    assert [effect_of(tool, True) for tool in ("workvm_status", "workvm_sync")] == [False, False]
    assert [effect_of(tool, False) for tool in tools] == [False] * 5


def test_a_call_is_marked_only_in_its_own_watch() -> None:
    moving.reached()  # outside a watch: nothing to mark
    with moving.watch() as outer:
        with moving.watch() as inner:
            moving.reached()
            moving.reached()
        assert (inner, outer) == ([True], [])
    moving.reached()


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


class ReachingVms:
    """The part of `WorkVms.call` that decides an effect: `_tool` marks the call (`moving.reached`) when it runs it; a
    call that fails before (`CallFailed`) or is answered `starting` never reaches it."""

    async def call(self, _env: Any, _session: Any, tool: str, arguments: Any) -> dict[str, Any]:
        if arguments.get("command") == "fail":
            raise CallFailed("unavailable", "The work VM is starting or being removed. Try again shortly.")
        if arguments.get("command") == "starting":
            return {"state": "starting", "workvm_id": "wvm-00000001"}
        moving.reached()
        return {"tool": tool}


def test_calls_are_counted_when_taken_refused_while_moving_and_recorded_as_effects() -> None:
    """A call is in `running` before its task ran (a decision in the same step of the event loop sees it). Only a call
    that reached a VM is counted as an effect of its task (no clock): not one without work VMs, one that failed
    before its VM, one answered `starting`, or `workvm_status`/`workvm_sync`. While the task's gate is closed the call
    is answered `MOVING` and runs nothing; a profile's refusal stays `forbidden`."""

    async def main() -> list[Any]:
        guest = Guest()
        context = SimpleNamespace()

        async def client(_vm: Any) -> Guest:
            return guest

        env = SimpleNamespace(context=context, client=client, log=lambda _text: None)
        local, vm = session(SID, task_id=TASK), cast(VmRow, SimpleNamespace(id="vm-1"))
        bare, reaching = Calls(None), Calls(cast(Any, ReachingVms()))
        exec_call = bare.spawn(env, vm, local, pending_id="p1", tool="workvm_exec", arguments={"command": "x"})
        counted = bare.running[SID]
        found: list[Any] = [counted]
        assert exec_call is not None
        await exec_call
        found.append(dict(moves_of(context).effects))
        for pending_id, tool, command in (
            ("p2", "workvm_exec", "fail"),
            ("p3", "workvm_exec", "starting"),
            ("p4", "workvm_sync", "x"),
        ):
            task = reaching.spawn(env, vm, local, pending_id=pending_id, tool=tool, arguments={"command": command})
            assert task is not None
            await task
            found.append(dict(moves_of(context).effects))
        ran = reaching.spawn(env, vm, local, pending_id="p5", tool="workvm_kill", arguments={"command": "x"})
        assert ran is not None
        await ran
        found.append(dict(moves_of(context).effects))
        moves_of(context).gated.add(TASK)
        moved = bare.spawn(env, vm, local, pending_id="p6", tool="workvm_exec", arguments={"command": "x"})
        forbidden = bare.spawn(
            env, vm, local, pending_id="p7", tool="workvm_exec", arguments={"command": "x"}, refused="No."
        )
        assert moved is not None
        assert forbidden is not None
        await asyncio.gather(moved, forbidden)
        return [found, bare.running[SID], reaching.running[SID], [a for _p, a in guest.answers]]

    found, running, reached_running, answers = asyncio.run(main())
    assert found == [1, {}, {}, {}, {}, {TASK: 1}]
    assert (running, reached_running) == (0, 0)
    assert answers[-2] == {"status": "error", "error": {"error": "unavailable", "message": MOVING}}
    assert answers[-1] == {"status": "error", "error": {"error": "forbidden", "message": "No."}}
