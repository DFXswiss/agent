"""U-RUN-inbox / reconcile: the engine (order, halting, failures, triggers, period) and step 1 (pending polling)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.inbox import pull
from agent_runner.inbox.pull import Inbox
from agent_runner.reconcile import connect, hints, tasks
from agent_runner.reconcile import engine as engine_module
from agent_runner.reconcile.engine import PERIOD_S, Engine, Run, describe, engine_for
from agent_runner.reconcile.reconcile import STEPS
from agent_runner.registry import ReconcileStep
from agent_runner.sync.http import HubRefusal, HubTransportError

from .rig import Env, Rig, World, standard_world


def recorder(calls: list[str], name: str, *, halt: str | None = None, error: Exception | None = None) -> Any:
    async def step(run: Run) -> None:
        calls.append(name)
        if halt is not None:
            run.halt(halt)
            run.halt("ignored: the first reason stays")
        if error is not None:
            raise error

    return step


def test_steps_run_in_order_and_a_halt_skips_the_rest(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env:
            calls: list[str] = []
            engine = Engine(
                env.context,
                [
                    ReconcileStep(10, "one", recorder(calls, "one")),
                    ReconcileStep(20, "two", recorder(calls, "two", halt="pending_certification")),
                    ReconcileStep(30, "three", recorder(calls, "three")),
                ],
            )
            run = await engine.run_once()
            assert run is not None
            assert calls == ["one", "two"]
            assert run.halted == "pending_certification"
            assert engine.last is run
            assert engine.runs == 1
            assert run.pool is env.pool
            await engine.run_once()
            assert env.log().count("runner.reconcile state=pending_certification") == 1

    asyncio.run(body())


def test_a_failing_step_is_logged_by_type_and_halts_the_run(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env:
            for error, text in (
                (HubRefusal(401, "key_revoked"), "error=HubRefusal code=key_revoked"),
                (HubTransportError("response_unsigned"), "error=HubTransportError reason=response_unsigned"),
                (RuntimeError("secret detail"), "error=RuntimeError"),
            ):
                calls: list[str] = []
                engine = Engine(
                    env.context,
                    [
                        ReconcileStep(10, "bad", recorder(calls, "bad", error=error)),
                        ReconcileStep(20, "never", recorder(calls, "never")),
                    ],
                )
                run = await engine.run_once()
                assert run is not None
                assert run.halted == "failed"
                assert calls == ["bad"]
                assert f"runner.reconcile step_failed step=bad {text}" in env.log()
            assert "secret detail" not in env.log()
            assert describe(ValueError("x")) == "ValueError"

    asyncio.run(body())


def test_runs_never_overlap(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env:
            active: list[int] = []
            peak: list[int] = []

            async def slow(run: Run) -> None:
                active.append(1)
                peak.append(len(active))
                await asyncio.sleep(0.01)
                active.pop()

            engine = Engine(env.context, [ReconcileStep(10, "slow", slow)])
            await asyncio.gather(engine.run_once(), engine.run_once(), engine.run_once())
            assert max(peak) == 1
            assert engine.runs == 3

    asyncio.run(body())


def test_the_start_part_holds_every_step_a_start_builds_on_and_no_step_that_waits_for_a_vm(rig: Rig) -> None:
    """ADR-2928: the state, the logs, the keys and what a session starts with come before the sessions; the steps that
    hand over prompts, work for the hub, transfer or delete come after them in the rest of the run."""

    async def body() -> None:
        async with rig.env() as env:
            engine = engine_for(env.context)
            assert engine is not None
            starts = [step.name for step in engine.starts]
            assert starts[0] == "revoked"
            assert starts[-4:] == ["sessions", "subagents", "run_placements", "work_placements"]
            assert {"state", "logs", "wraps", "assignments", "task_modes", "agent_profiles", "dfx_keys"} < set(starts)
            later = {step.name for step in engine.later}
            assert {"workvm", "mac", "prompts", "central_operations", "model", "catchup", "task_wipe"} < later
            assert len(engine.starts) + len(engine.later) == len(engine.steps)

    asyncio.run(body())


class Split:
    """An engine whose rest waits for `gate`: `seen` holds the runs whose start part ran, `rests` those of the rest."""

    def __init__(self, env: Env) -> None:
        self.gate = asyncio.Event()
        self.seen: list[Run] = []
        self.rests: list[Run] = []
        self.engine = Engine(
            env.context, [ReconcileStep(50, "sessions", self.start), ReconcileStep(60, "prompts", self.rest)]
        )
        env.context.reconcile_engine = self.engine

    async def start(self, run: Run) -> None:
        self.seen.append(run)

    async def rest(self, run: Run) -> None:
        self.rests.append(run)
        await self.gate.wait()

    async def until(self, starts: int, rests: int) -> None:
        async def reached() -> None:
            while (len(self.seen), len(self.rests)) != (starts, rests):
                await asyncio.sleep(0)

        await asyncio.wait_for(reached(), 5)


def test_a_start_never_waits_for_the_rest_of_the_run_before_it(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """intern#800: while a run hands over prompts, transfers or asks a provider, a session placed now is picked up at
    once; the rests follow one after the other, only the newest one is kept."""

    async def body() -> None:
        async with rig.env() as env:
            monkeypatch.setattr(env.context.host, "sleep", lambda _seconds: asyncio.Event().wait())
            split = Split(env)
            loop = asyncio.ensure_future(split.engine.loop(env.context.stopping))
            await split.until(1, 1)
            for starts in (2, 3):
                await hints.HANDLERS["session.start"](env.context, {"type": "session.start"})
                await split.until(starts, 1)
            split.engine.request()  # no start is announced: it waits for the rest
            await asyncio.sleep(0.05)
            assert (len(split.seen), split.engine.runs) == (3, 0)
            split.gate.set()
            await split.until(4, 3)
            assert [run.number for run in split.rests] == [1, 3, 4]  # the rest of 2 was replaced by the one of 3
            env.context.stopping.set()
            await asyncio.wait_for(loop, 5)
            assert split.engine.last is split.seen[-1]

    asyncio.run(body())


@pytest.mark.parametrize(("order", "name"), [(76, "run_placements"), (77, "work_placements")])
def test_a_placement_never_waits_for_the_rest_of_the_run_before_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, order: int, name: str
) -> None:
    """The hub's hint of a placement (`reconcile`) reaches the step that follows it while a rest still goes on, here
    one that reads credentials for longer than the lease of a placement."""

    async def body() -> None:
        async with rig.env() as env:
            monkeypatch.setattr(env.context.host, "sleep", lambda _seconds: asyncio.Event().wait())
            split = Split(env)
            split.engine = Engine(
                env.context, [ReconcileStep(70, "credentials", split.rest), ReconcileStep(order, name, split.start)]
            )
            env.context.reconcile_engine = split.engine
            loop = asyncio.ensure_future(split.engine.loop(env.context.stopping))
            await split.until(1, 1)
            await hints.HANDLERS["reconcile"](env.context, {"type": "reconcile"})
            await split.until(2, 1)
            assert split.engine.runs == 0  # the first rest still goes on
            split.gate.set()
            env.context.stopping.set()
            await asyncio.wait_for(loop, 5)
            assert len(split.seen) == 2  # once for each run, never again with its rest

    asyncio.run(body())


def test_a_long_rest_does_not_hold_the_period(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A lost hint costs a period, not the length of the running rest."""

    async def body() -> None:
        async with rig.env() as env:
            asked: list[float] = []
            passed = asyncio.Event()

            async def sleep(seconds: float) -> None:
                asked.append(seconds)
                await passed.wait()

            monkeypatch.setattr(env.context.host, "sleep", sleep)
            monkeypatch.setattr(engine_module, "REST_S", 0.01)
            split = Split(env)
            loop = asyncio.ensure_future(split.engine.loop(env.context.stopping))
            await split.until(1, 1)
            await asyncio.sleep(0.1)
            assert (asked, len(split.seen)) == ([PERIOD_S], 1)
            passed.set()
            while len(split.seen) < 2:
                await asyncio.sleep(0)
            loop.cancel()  # the daemon ends hard: the rest goes with the loop
            await asyncio.gather(loop, return_exceptions=True)
            assert split.engine.runs == 0
            assert not split.engine.lock.locked()

    asyncio.run(body())


def test_the_daemon_waits_for_a_rest_when_it_stops(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env:
            split = Split(env)
            loop = asyncio.ensure_future(split.engine.loop(env.context.stopping))
            await split.until(1, 1)
            env.context.stopping.set()
            await asyncio.sleep(0.05)
            assert not loop.done()
            split.gate.set()
            await asyncio.wait_for(loop, 5)
            assert split.engine.runs == 1

    asyncio.run(body())


def test_the_rest_of_an_older_run_is_left_out_and_exclusive_keeps_every_part_out(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env:
            split = Split(env)
            split.gate.set()
            older, newer = await split.engine.begin(), await split.engine.begin()
            assert older is not None
            assert newer is not None
            await split.engine.finish(newer)
            await split.engine.finish(older)
            assert (split.rests, split.engine.runs, split.engine.last) == ([newer], 1, newer)
            async with split.engine.exclusive():
                run = asyncio.ensure_future(split.engine.run_once())
                await asyncio.sleep(0.05)
                assert len(split.seen) == 2
            await run
            assert (len(split.seen), split.engine.runs) == (3, 2)

    asyncio.run(body())


def test_loop_runs_every_period_and_on_request_until_stopping(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env:
            calls: list[str] = []
            engine = Engine(env.context, [ReconcileStep(10, "count", recorder(calls, "count"))])
            env.clock.on_sleep = lambda seconds: (
                env.context.stopping.set() if len(env.clock.sleeps) == 3 else engine.request()
            )
            await engine.loop(env.context.stopping)
            assert env.clock.sleeps == [PERIOD_S] * 3
            assert len(calls) == 3
            stopping = asyncio.Event()
            task = asyncio.ensure_future(engine.wait(3600.0, stopping))
            await asyncio.sleep(0)
            engine.request()
            await asyncio.wait_for(task, 1)

    asyncio.run(body())


def test_not_enrolled_devices_have_no_engine(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env(enrolled=False) as env:
            assert engine_for(env.context) is None
            assert await Engine(env.context, STEPS).run_once() is None
            await tasks.run_reconcile(env.context)
            await connect.reconcile_now(env.context)
            await hints.wake(env.context, {"type": "reconcile"})
            assert "runner.reconcile not_enrolled" in env.log()

    asyncio.run(body())


def test_engine_for_discovers_the_steps_and_is_kept_on_the_context(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env() as env:
            engine = engine_for(env.context)
            assert engine is not None
            assert engine is engine_for(env.context)
            names = [step.name for step in engine.steps]
            assert [name for name in names if name in ("state", "logs", "wraps")] == ["state", "logs", "wraps"]
            assert [(s.order, s.name) for s in STEPS] == [(10, "state"), (20, "logs"), (30, "wraps")]

    asyncio.run(body())


def use_engine(env: Env) -> Engine:
    """The engine with exactly this package's steps (later packages add their own steps to the discovery)."""
    engine = Engine(env.context, STEPS)
    env.context.reconcile_engine = engine
    return engine


def test_pending_device_polls_the_state_every_30_seconds_until_active(rig: Rig) -> None:
    async def body() -> None:
        world = standard_world()
        world.state = "pending_certification"
        async with rig.env(world) as env:
            engine = use_engine(env)

            def tick(_seconds: float) -> None:
                if len(env.clock.sleeps) == 2:
                    world.state = "active"
                if len(env.clock.sleeps) == 3:
                    env.context.stopping.set()

            env.clock.on_sleep = tick
            await tasks.run_reconcile(env.context)
            assert env.clock.sleeps == [30.0, 30.0, 30.0]
            assert len(env.hub.targets("/v1/device/state")) == 3
            # nothing else is fetched while pending: the platform log only in the one active run
            assert len(env.hub.targets("/v1/device/platform-log")) == 1
            log = env.log()
            assert log.count("state=pending_certification") == 1
            assert log.count("state=active") == 1
            assert engine.last is not None
            assert engine.last.halted is None
            assert engine.last.book.acting_orgs() == list(world.orgs)

    asyncio.run(body())


def test_hints_and_connect_hook_drive_the_engine(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env(standard_world()) as env:
            engine = use_engine(env)
            for kind in ("reconcile", "log", "wraps", "session.start"):
                engine.trigger.clear()
                await hints.HANDLERS[kind](env.context, {"type": kind})
                assert engine.trigger.is_set()
                assert engine.start.is_set() is (kind in ("reconcile", "session.start"))
                engine.start.clear()
            engine.trigger.clear()
            await hints.HANDLERS["decertified"](env.context, {"type": "decertified"})
            assert engine.trigger.is_set()
            assert "runner.reconcile hint=decertified" in env.log()
            await connect.HOOKS[0].run(env.context)
            assert engine.runs == 1
            assert (connect.HOOKS[0].phase, connect.HOOKS[0].name) == ("reconcile", "reconcile")
            assert [spec.name for spec in tasks.TASKS] == ["reconcile"]

    asyncio.run(body())


def test_the_reconcile_hint_also_wakes_the_inbox(rig: Rig) -> None:
    """ADR-1191: the hub sends `reconcile {}` also for hints of the device it lost, which may hold an `events` hint of a
    consumed kind that a runner of `wait.self_pull` never gets again: the hint wakes the inbox's pull besides the
    engine; the other hints of the engine leave the inbox alone."""

    async def body() -> None:
        async with rig.env(standard_world()) as env:
            use_engine(env)
            inbox = Inbox(env.context, [])
            env.context.inbox = inbox
            await hints.HANDLERS["reconcile"](env.context, {"type": "reconcile"})
            assert inbox.trigger.is_set()
            for kind in ("log", "wraps", "session.start"):
                inbox.trigger.clear()
                await hints.HANDLERS[kind](env.context, {"type": kind})
                assert not inbox.trigger.is_set()
            pull.hints_lost(object())  # a daemon without an inbox: nothing to wake

    asyncio.run(body())


def test_every_device_state_says_anew_whether_the_hub_takes_null_in_a_transition(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`transition_resets`: only `true` counts, and a hub rolled back to one that does not send it ends it at once."""

    async def body() -> None:
        async with rig.env(World()) as env:
            engine = use_engine(env)
            assert env.sync.transition_resets is False
            request = env.sync.client.request
            said: dict[str, Any] = {}

            async def answered(method: str, target: str, *args: Any, **options: Any) -> Any:
                answer = await request(method, target, *args, **options)
                return {**answer, **said} if target == "/v1/device/state" else answer

            monkeypatch.setattr(env.sync.client, "request", answered)
            seen = []
            for value in ({"transition_resets": True}, {}, {"transition_resets": True}, {"transition_resets": 1}):
                said.clear()
                said.update(value)
                await engine.run_once()
                seen.append(env.sync.transition_resets)
            assert seen == [True, False, True, False]

    asyncio.run(body())


def test_the_hub_position_is_adopted_from_the_state(rig: Rig) -> None:
    async def body() -> None:
        async with rig.env(World()) as env:
            env.hub.stored = {1: b"{}", 2: b"{}", 3: b"{}"}
            run = await use_engine(env).run_once()
            assert run is not None
            assert run.desired is not None
            assert run.desired["last_origin_seq"] == 3
            rows = await env.rows("SELECT value FROM runner.sync_state WHERE key = 'pushed_origin_seq'")
            assert rows == [("3",)]

    asyncio.run(body())
