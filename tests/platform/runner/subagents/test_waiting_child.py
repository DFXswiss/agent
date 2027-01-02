"""U-RUN-subagents (ADR-4686): a subagent whose refused turn waits longer than its unit runs. It is suspended before the
runtime limit, resumed in a new unit once its try is due, and takes the instruction queued behind its turn exactly once,
also when the daemon restarted while it waited."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import access, fallback, ordered, retry
from agent_runner.prompts.resume import PLATFORM_WAKE
from agent_runner.sessions.records import time_text
from agent_runner.subagents import retries
from agent_runner.subagents.controller import Subagents, install
from agent_runner.subagents.query_tools import TOOLS
from agent_runner.terminal import attached

from ..reconcile.rig import Rig
from ..sessions.kit import PLATFORM
from ..settle import until
from .kit import SKit, knows_retry, run
from .test_restart import instructed
from .test_turns import controls, failed_at, full_child, guest, result, settle_turn, turn_ends
from .test_turns import setup as turns_setup

HOUR = 3600.0
SCHEDULE = {
    "waits": [{"after_s": 10, "spread_s": 0}, {"after_s": 900, "spread_s": 0}],
    "attempts": {"rate_limit": 515, "authentication_failed": 515},
    "worked_s": 900,
    "pace": {"answer_s": 60, "refused_s": 300},
}


async def setup(env: Any) -> SKit:
    """The kit with a parent whose guest may read what its waiting child waits for."""
    found = await turns_setup(env)
    await knows_retry(found)
    return found


class Scene:
    """The device with a wall clock the test moves, and the two steps of the daemon task `model_fallback`."""

    def __init__(self, found: SKit) -> None:
        self.found = found
        self.env = found.ops.kit.session_env
        self.now = self.env.wall()
        self.env.wall = lambda: self.now
        found.controller.wall = self.env.wall
        self.env.desired = {**(self.env.desired or {}), "model_fallback": {"api": 6, "retry": SCHEDULE}}
        locks: dict[str, asyncio.Lock] = {}
        self.deliverer = SimpleNamespace(
            env=self.env, lock=lambda sid: locks.setdefault(sid, asyncio.Lock()), resumer=None
        )

    async def pass_(self) -> None:
        await fallback.run_once(self.deliverer)
        await retry.run_once(self.deliverer)

    async def refused(self, child: str, error: str) -> None:
        await self.found.hook(child, "StopFailure")
        await self.found.state(child, "idle", stop_error=error)

    async def created(self, child: str, seconds_ago: float) -> None:
        async with self.found.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.session SET created_at = %s WHERE id = %s",
                (datetime.fromtimestamp(self.now - seconds_ago, UTC), child),
            )

    async def due(self, child: str) -> float:
        ((due_at,),) = await self.found.env.rows("SELECT due_at FROM runner.turn_retry WHERE session_id = %s", child)
        return float(due_at.timestamp())

    def restart(self) -> None:
        """A new daemon: the controller and the notes in memory are gone, the store and the guest stay."""
        found = self.found
        found.controller = Subagents(
            self.env, found.service, tools=TOOLS, sleep=found.env.clock.sleep, wall=self.env.wall
        )
        install(found.env.context, found.controller)
        for name in (retry.LOGIN_WAITS, retry.OWN_TIMES, retry.REPORTED, retry.PROVIDER_WAITS):
            vars(self.env).pop(name, None)
        access.provisions(self.env.context).stamps.clear()


def prompts(found: SKit) -> list[str]:
    return [prompt_id for _sid, prompt_id, _text, _line in guest(found).registered()]


async def refused_twice(scene: Scene, child: str, order: list[Any]) -> str:
    """The turn of `child` refused by a rate limit, its first try (the answer) by a revoked login; the order waits."""
    found = scene.found
    await scene.refused(child, "rate_limit")
    first_try = retry.prompt_id(child, await failed_at(found, child))
    scene.now += 10
    await scene.pass_()
    assert prompts(found) == [first_try]
    await found.state(child, "prompt_accepted", prompt_id=first_try)
    scene.now += 60
    await scene.refused(child, "authentication_failed")
    # the hub knows that the login needs a person: its order waits, and the try waits with it
    order[0] = replace(PLATFORM, seq=2, kind=None, until=scene.now + HOUR)
    await scene.pass_()
    assert await scene.due(child) == pytest.approx(scene.now + HOUR)
    await settle_turn(found)
    assert (controls(found), (await found.stored(child)).state) == ([], "idle")  # its unit is young
    return first_try


@pytest.mark.parametrize("restarted", [False, True])
def test_a_child_refused_twice_outlives_its_unit_and_takes_its_queued_instruction_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    """Refused by a rate limit, then by a revoked login, for longer than the 8 hours of its unit."""

    async def body(env: Any) -> None:
        found = await setup(env)
        scene = Scene(found)
        parent, child, _first = await full_child(found)
        await scene.created(child, 0)
        order = [PLATFORM]
        current = ordered.current
        monkeypatch.setattr(
            ordered, "current", lambda env, wanted: order[0] if wanted.session_id == child else current(env, wanted)
        )
        queued = await instructed(found, parent, child, delivered=False)
        handing = None if restarted else asyncio.ensure_future(found.ops.pipeline.process(queued))

        first_try = await refused_twice(scene, child, order)
        await scene.created(child, 7 * HOUR)
        await found.tick()
        assert (controls(found), (await found.stored(child)).state) == ([(child, "suspend")], "suspended")
        if restarted:
            scene.restart()
            handing = asyncio.ensure_future(found.ops.pipeline.process(queued))
        assert handing is not None

        # the wait is over, but the hub has ordered no access yet: a resume would end the child
        scene.now += HOUR + 1
        await scene.pass_()
        await found.tick()
        assert ((await found.stored(child)).state, prompts(found)) == ("suspended", [first_try])

        order[0] = replace(PLATFORM, seq=3)  # the login works again
        second_try = retry.prompt_id(child, await failed_at(found, child))
        await scene.pass_()
        stored = await found.stored(child)
        assert (stored.state, stored.resume_reason) == ("resuming", PLATFORM_WAKE)
        assert prompts(found) == [first_try, second_try]
        assert guest(found).registered()[-1][2] == retry.LOGIN_CONTINUATION
        await scene.pass_()
        await found.state(child, "agent_starting")
        await found.state(child, "prompt_delivering")
        await settle_turn(found)
        # its new unit has all its time again, and the instruction still waits behind the turn that goes on
        assert (await found.stored(child)).state == "idle"
        assert (controls(found), handing.done()) == ([(child, "suspend")], False)

        await found.state(child, "prompt_accepted", prompt_id=second_try)
        await found.output(child, "The first answer.", "msg_a", turn=2)
        await turn_ends(found, child)
        await until(handing.done, "the queued instruction handed over")
        assert (await found.ops.op(queued)).state == "succeeded"
        await found.state(child, "prompt_accepted", prompt_id=queued)
        await scene.pass_()
        assert prompts(found) == [first_try, second_try, queued]
        assert "failed" not in {state for state, _reason in await found.ops.kit.transitions(child)}

    run(rig, body)


def test_a_child_without_a_credential_keeps_its_queued_instruction_until_it_has_one(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its credential is deleted while its refused turn waits: nothing is typed into a gateway that holds nothing. With
    the new credential its turn goes on first, then the queued instruction is handed over once."""

    async def body(env: Any) -> None:
        found = await setup(env)
        scene = Scene(found)
        parent, child, _first = await full_child(found)
        await scene.created(child, 0)
        order = [PLATFORM]
        current = ordered.current
        monkeypatch.setattr(
            ordered, "current", lambda env, wanted: order[0] if wanted.session_id == child else current(env, wanted)
        )
        queued = await instructed(found, parent, child, delivered=False)
        handing = asyncio.ensure_future(found.ops.pipeline.process(queued))
        await scene.refused(child, "rate_limit")
        due = retry.prompt_id(child, await failed_at(found, child))
        await access.keep_held(scene.env, child, access.HELD_NONE)
        order[0] = replace(PLATFORM, seq=2, kind=None, until=scene.now)
        for _ in range(3):
            scene.now += 900
            await scene.pass_()
        await settle_turn(found)
        assert (prompts(found), (await found.stored(child)).state, handing.done()) == ([], "idle", False)

        order[0] = replace(PLATFORM, seq=3)
        await access.keep_held(scene.env, child, "owner:someone:a-new-record", "platform")
        await scene.pass_()
        assert (prompts(found), handing.done()) == ([due], False)
        await found.state(child, "prompt_accepted", prompt_id=due)
        await turn_ends(found, child)
        await until(handing.done, "the queued instruction handed over")
        assert (await found.ops.op(queued)).state == "succeeded"
        await scene.pass_()
        assert prompts(found) == [due, queued]

    run(rig, body)


def test_a_suspended_child_whose_order_waits_takes_an_instruction_once_it_names_an_access(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resume without an access would end the child, and with it the instruction."""

    async def body(env: Any) -> None:
        found = await setup(env)
        found.controller.idle_seconds = 60
        parent, child, _first = await full_child(found)
        await turn_ends(found, child)
        await settle_turn(found)
        found.env.clock.now += 60
        await found.tick()
        assert (await found.stored(child)).state == "suspended"
        began = found.ops.kit.session_env.wall() - 1800
        until_ = began + 1799
        order = [replace(PLATFORM, seq=2, kind=None, until=until_, reason="model_access_unavailable", since=began)]
        current = ordered.current
        monkeypatch.setattr(
            ordered, "current", lambda env, wanted: order[0] if wanted.session_id == child else current(env, wanted)
        )
        given = await instructed(found, parent, child, delivered=False)
        op = await found.ops.op(given)
        turns = found.controller.turns
        assert await turns._hand_over(op, parent, child, "Go on.") is None
        assert ((await found.stored(child)).state, prompts(found)) == ("suspended", [])
        # the parent reads that the child waits, for what and since when, not that it works
        for reason, cause in (
            ("model_access_unavailable", retries.CAUSE_MISSING),
            ("model_quota_exhausted", retries.CAUSE_USED_UP),
        ):
            order[0] = replace(order[0], seq=order[0].seq + 1, until=began + 2700, reason=reason)
            assert await result(found, parent, child) == {
                "session_id": child,
                "state": "idle",
                "instruction_id": given,
                "cause": cause.format(code=reason, since=time_text(began)),
            }
        order[0] = replace(PLATFORM, seq=5)
        assert await turns._hand_over(op, parent, child, "Go on.") == {"session_id": child, "instruction_id": given}
        assert ((await found.stored(child)).state, prompts(found)) == ("resuming", [given])
        assert "cause" not in await result(found, parent, child)

    run(rig, body)


@pytest.mark.parametrize("restarted", [False, True])
def test_a_child_without_a_credential_names_no_next_try(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    """Its credential is deleted while its refused turn waits, and the hub renews the waiting order every 15 minutes.
    The end of an order is no next try: the hub is told once that no time is known, and the parent reads the missing
    access with the beginning of that wait. The time is named again with the next access."""

    async def body(env: Any) -> None:
        found = await setup(env)
        scene = Scene(found)
        parent, child, _first = await full_child(found)
        await scene.created(child, 0)
        order = [PLATFORM]
        current = ordered.current
        monkeypatch.setattr(
            ordered, "current", lambda env, wanted: order[0] if wanted.session_id == child else current(env, wanted)
        )

        async def named() -> list[Any]:
            return [item["wait_until"] for item in await found.ops.kit.of_kind("session_wait")]

        await scene.refused(child, "rate_limit")
        (first_time,) = await named()
        assert first_time is not None
        await access.keep_held(scene.env, child, access.HELD_NONE)
        began = scene.now
        missing = replace(PLATFORM, kind=None, reason="model_access_unavailable", since=began)
        for renewal in range(4):
            order[0] = replace(missing, seq=2 + renewal, until=scene.now + 900)
            await scene.pass_()
            assert await named() == [first_time, None]
            answer = await result(found, parent, child)
            expected = retries.CAUSE_MISSING.format(code="model_access_unavailable", since=time_text(began))
            assert (answer["state"], answer["cause"]) == ("idle", expected)
            scene.now += 901  # past the end of this order, before the next one
            await scene.pass_()
        assert (await named(), prompts(found)) == ([first_time, None], [])
        if restarted:
            scene.restart()

        # another access serves the child, but it is used up until a known time
        until_ = scene.now + 600
        order[0] = replace(PLATFORM, seq=6, kind=None, until=until_, reason="model_quota_exhausted", since=scene.now)
        await scene.pass_()
        await scene.pass_()
        assert await named() == [first_time, None, time_text(until_)]
        answer = await result(found, parent, child)
        assert answer["cause"].startswith("The model provider refused the subagent's last request (rate_limit)")

    run(rig, body)


def test_the_parent_reads_the_same_next_try_as_the_hub_while_the_child_is_held(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another session on the child's access was refused after it, so the child's due try waits for that answer. Its own
    time has passed then: the parent on this device reads the end of the hold, as the hub hears it for a parent on
    another one, and no time at all once that passed without a try."""

    async def one_access(_env: Any, _session: str) -> str:
        return "operator:x"

    monkeypatch.setattr(retry, "_access_key", one_access)

    async def body(env: Any) -> None:
        found = await setup(env)
        scene = Scene(found)
        parent, child, first = await full_child(found)
        refused = scene.now = float(int(scene.now))
        await scene.refused(child, "rate_limit")

        async def answers(due: float) -> None:
            cause = retries.CAUSE_REFUSED.format(code="rate_limit", since=time_text(refused), due=time_text(due))
            assert await result(found, parent, child) == {
                "session_id": child,
                "state": "idle",
                "instruction_id": first,
                "cause": cause,
            }
            waits = await found.ops.kit.of_kind("session_wait")
            named = [item["wait_until"] for item in waits if item["session_id"] == child]
            assert named[-1] == time_text(due)

        await answers(refused + 10)
        async with found.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at, attempts)"
                " VALUES (%s, 'rate_limit', %s, %s, 0)",
                (parent, datetime.fromtimestamp(refused + 5, UTC), datetime.fromtimestamp(refused + HOUR, UTC)),
            )
        scene.now = refused + 11
        await scene.pass_()
        assert prompts(found) == []
        assert await scene.due(child) == pytest.approx(refused + 10)  # the longest hold counts from it
        for later in (11, 200, 305 + retries.STARTS_S - 1):
            scene.now = refused + later
            await answers(refused + 305)
        scene.now = refused + 305 + retries.STARTS_S
        answer = await result(found, parent, child)
        assert answer["cause"] == retries.CAUSE_REFUSED_OPEN.format(code="rate_limit", since=time_text(refused))

    run(rig, body)


def test_a_waiting_child_is_not_suspended_for_a_near_try_or_under_a_terminal(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await setup(env)
        scene = Scene(found)
        _parent, child, _first = await full_child(found)
        await scene.created(child, 7.5 * HOUR)
        await scene.refused(child, "rate_limit")  # tried again in 10 seconds
        await settle_turn(found)
        assert controls(found) == []
        await scene.found.env.rows(
            "UPDATE runner.turn_retry SET due_at = %s WHERE session_id = %s RETURNING session_id",
            datetime.fromtimestamp(scene.now + 900, UTC),
            child,
        )
        with attached.held(child):
            await found.tick()
            assert controls(found) == []
        await found.tick()
        assert controls(found) == [(child, "suspend")]

    run(rig, body)
