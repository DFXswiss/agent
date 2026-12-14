"""U-RUN-monitor turns (ADR-940 section 7, P3): the end of the turn a monitor wake or the orchestrator's prompt
started, marked by the state observer at the `idle` that ends that turn and reported to the hub - never the end of a
turn the prompt waited behind (`agent_runner.monitor.turns`, `session_state`)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.monitor import reconcile, runs, session_state, turns, wakes
from agent_runner.pings.send import stable_ping_id
from agent_runner.reconcile import wire
from agent_runner.sessions import records

from .kit import MAIN, TASK, UNREACHABLE, WAKE, Hub, refused, run_async, store, sync

PERSON = "0193000c-0000-7000-8000-0000000000f1"
ORCHESTRATOR = "0193000c-0000-7000-8000-0000000000f2"
WAKE_PROMPT = stable_ping_id(wakes.KIND, WAKE)


def test_the_section_s_turns_are_read() -> None:
    assert turns.section({}) == []
    assert turns.section({"monitor": {"api": 1, "runs": [], "wakes": []}}) == []  # a hub before them
    found = turns.section(
        {
            "monitor": {
                "turns": [
                    {"task_id": TASK, "kind": "wake", "ref": WAKE},
                    {"task_id": TASK, "kind": "asked", "ref": ORCHESTRATOR},
                ]
            }
        }
    )
    assert found == [turns.Turn(TASK, "wake", WAKE), turns.Turn(TASK, "asked", ORCHESTRATOR)]
    assert [turn.prompt_id for turn in found] == [WAKE_PROMPT, ORCHESTRATOR]
    for broken in ({"task_id": TASK, "kind": "other", "ref": WAKE}, {"task_id": "x", "kind": "wake", "ref": WAKE}):
        with pytest.raises(wire.ResponseInvalid):
            turns.section({"monitor": {"turns": [broken]}})


async def _delivery(conn: Any, event: str, state: str) -> None:
    """A prompt of a person or an agent handed to the main session (its delivery row)."""
    await conn.execute(
        "INSERT INTO runner.prompt_delivery (event_id, session_id, state, task_id) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (event_id) DO UPDATE SET state = EXCLUDED.state",
        (event, MAIN, state, TASK),
    )


async def _platform(conn: Any, prompt: str, *, accepted: bool) -> None:
    """A prompt the runner wrote for the main session (a monitor's wake)."""
    await conn.execute(
        "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause, accepted_at)"
        " VALUES (%s, %s, NULL, 'mode', CASE WHEN %s THEN now() END)"
        " ON CONFLICT (prompt_id) DO UPDATE SET accepted_at = EXCLUDED.accepted_at",
        (prompt, MAIN, accepted),
    )


async def _state(conn: Any, state: str, depth: int = 0) -> None:
    session = await records.get(conn, MAIN)
    assert session is not None
    target = session if depth == 0 else SimpleNamespace(id=MAIN, depth=depth)
    await session_state.observe(None, conn, target, {"state": state})  # type: ignore[arg-type]


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub()
    monkeypatch.setattr(turns, "runtime", lambda _context: sync(found))
    return found


def _reports(hub: Hub) -> list[str]:
    return [target.rsplit("/", 1)[1] for _method, target, _body in hub.calls]


def test_a_wake_queued_behind_a_person_s_prompt_is_reported_at_its_own_end(store_dsn: str, hub: Hub) -> None:
    wake = turns.Turn(TASK, "wake", WAKE)

    async def body() -> None:
        async with store(store_dsn) as context:
            async with context.pool.connection() as conn:
                await _delivery(conn, PERSON, "accepted")  # the person's turn runs
                await _platform(conn, WAKE_PROMPT, accepted=False)  # the wake's prompt waits behind it
                await _state(conn, "idle")  # the person's turn ends
            assert not await turns.report(context, wake)  # not the wake's turn: nothing reported
            assert hub.calls == []
            async with context.pool.connection() as conn:
                await _platform(conn, WAKE_PROMPT, accepted=True)  # the wake's own turn starts
                await _state(conn, "working")
            assert not await turns.report(context, wake)
            async with context.pool.connection() as conn:
                await _state(conn, "idle")  # and ends
            hub.queue("device-monitor-turn-put", {})
            assert await turns.report(context, wake)
            assert _reports(hub) == [WAKE]
            assert hub.calls[-1][1] == f"/v1/device/tasks/{TASK}/monitor/turns/{WAKE}"

    run_async(body)


def test_a_wake_queued_behind_the_orchestrator_s_prompt_is_reported_at_its_own_end(store_dsn: str, hub: Hub) -> None:
    asked, wake = turns.Turn(TASK, "asked", ORCHESTRATOR), turns.Turn(TASK, "wake", WAKE)

    async def body() -> None:
        async with store(store_dsn) as context:
            async with context.pool.connection() as conn:
                await _delivery(conn, ORCHESTRATOR, "registered")  # handed over, its turn not started
                await _platform(conn, WAKE_PROMPT, accepted=False)
                await _state(conn, "idle")  # an earlier turn ends: neither prompt's turn
            assert not await turns.report(context, asked)
            assert not await turns.report(context, wake)
            async with context.pool.connection() as conn:
                await _delivery(conn, ORCHESTRATOR, "accepted")
                await _state(conn, "idle")  # the orchestrator's turn ends
            hub.queue("device-monitor-turn-put", {}, {})
            assert await turns.report(context, asked)
            assert not await turns.report(context, wake)  # the wake still waits
            async with context.pool.connection() as conn:
                await _platform(conn, WAKE_PROMPT, accepted=True)
                await _state(conn, "idle")
            assert await turns.report(context, wake)
            assert _reports(hub) == [ORCHESTRATOR, WAKE]

    run_async(body)


def test_only_the_end_of_a_main_session_s_turn_marks_its_prompts(store_dsn: str) -> None:
    async def body() -> None:
        async with store(store_dsn) as context, context.pool.connection() as conn:
            await _platform(conn, WAKE_PROMPT, accepted=True)
            await _state(conn, "working")  # no end of a turn
            await _state(conn, "idle", depth=1)  # a child's end is no turn of the main session
            cursor = await conn.execute(
                "SELECT ended_at FROM runner.platform_prompt WHERE prompt_id = %s", (WAKE_PROMPT,)
            )
            assert (await cursor.fetchone()) == (None,)

    run_async(body)


def test_a_report_the_hub_did_not_take_is_made_again(store_dsn: str, hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    wake = turns.Turn(TASK, "wake", WAKE)

    async def body() -> None:
        async with store(store_dsn) as context:
            async with context.pool.connection() as conn:
                await _platform(conn, WAKE_PROMPT, accepted=True)
                await _state(conn, "idle")
            hub.queue("device-monitor-turn-put", UNREACHABLE, refused(404, "not_found"), {})
            assert not await turns.report(context, wake)
            assert not await turns.report(context, wake)  # the delivery of the wake is not reported yet
            assert await turns.report(context, wake)
            monkeypatch.setattr(turns, "runtime", lambda _context: None)
            assert not await turns.report(context, wake)

    run_async(body)


def test_the_step_starts_each_turn_once(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[str] = []

    async def report(_context: Any, turn: turns.Turn) -> bool:
        started.append(turn.ref)
        await asyncio.sleep(0)
        return True

    monkeypatch.setattr(turns, "report", report)

    async def body() -> None:
        context = SimpleNamespace()
        desired = {
            "monitor": {"api": 1, "runs": [], "wakes": [], "turns": [{"task_id": TASK, "kind": "wake", "ref": WAKE}]}
        }
        await reconcile.monitor_step(SimpleNamespace(context=context, desired=desired))  # type: ignore[arg-type]
        await runs.work_of(context).settle()
        assert started == [WAKE]

    run_async(body)
