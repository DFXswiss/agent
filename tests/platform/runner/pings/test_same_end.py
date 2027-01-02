"""One end of a subagent's turn is one ping, although the hub and this device give it different IDs
(`agent_runner.pings.same_end`, ADR-4685)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.credentials import acting
from agent_runner.pings import reconcile, same_end, subagent_finished, wake
from agent_runner.pings.send import Pinger, install
from agent_runner.subagents import instructions, turns
from agent_runner.subagents.extensions import FinishedPing

from ..reconcile.rig import Rig
from ..sessions.kit import NOW, session_id
from .kit import ORG, TASK, WG, PKit, ping_id, run

AT = "2026-12-31T10:00:00.000Z"
CHILD = session_id(20)
FIRST, SECOND = session_id(31), session_id(32)
"""The IDs of two instructions of the subagent."""


@pytest.fixture(autouse=True)
def no_deliverer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The kit runs no prompt delivery: the wake after the ping (`pings.wake`, its own suite) finds none."""
    monkeypatch.setattr(wake, "deliverer_for", lambda _context: None)


async def instructed(p: PKit, parent: str, instruction: str, *, ended: bool = True) -> str:
    """The subagent took an instruction of `parent`, whose turn ended now or still runs; the ID of its ping here."""
    async with p.env.pool.connection() as conn:
        await instructions.add(
            conn,
            operation_id=instruction,
            child_id=CHILD,
            parent_id=parent,
            actor_id=None,
            created_at=NOW,
            delivered_at=NOW,
        )
    if ended:
        await over(p, instruction)
    return turns.ping_id(CHILD, instruction)


async def over(p: PKit, instruction: str) -> None:
    async with p.env.pool.connection() as conn:
        await conn.execute(
            "UPDATE runner.subagent_instruction SET accepted_at = created_at, ended_at = clock_timestamp()"
            " WHERE operation_id = %s",
            (instruction,),
        )


async def lists(p: PKit, session: str, *numbers: int) -> None:
    """The hub lists its pings `numbers` for the end of the subagent."""
    pings = [
        {"ping_id": ping_id(n), "session_id": session, "kind": "subagent.finished", "level": None, "ref": CHILD}
        for n in numbers
    ]
    await reconcile.apply_desired(p.pinger, {"pings": pings})


async def tells(p: PKit, parent: str, ping: str) -> None:
    """This device handles the end of the turn itself."""
    await subagent_finished.notify(p.env.context, FinishedPing(parent, CHILD, ping))


async def sees(p: PKit, session: str, ping: str, via: str = "hook") -> None:
    await p.journal([(session, "ping.delivered", {"ping_id": ping, "via": via})])


def sent(p: PKit) -> list[str]:
    return [body["ping_id"] for _session, body in p.guest.pings]


async def acknowledged(p: PKit) -> list[tuple[Any, ...]]:
    return [(item["detail"]["ping_id"], item["detail"]["via"]) for item in await p.env.audits()]


def test_an_end_listed_after_it_was_delivered_is_acknowledged_at_once(rig: Rig) -> None:
    """The hub was not told in time and lists the end under its own ID: the session saw it, so it is not woken."""

    async def body(p: PKit) -> None:
        parent = await p.session(1)
        own = await instructed(p, parent, FIRST)
        await tells(p, parent, own)
        await sees(p, parent, own, "tool")
        await lists(p, parent, 1)
        await lists(p, parent, 1)
        assert sent(p) == [own]
        assert await acknowledged(p) == [(own, "tool"), (ping_id(1), "tool")]
        assert [row[0] for row in await p.rows()] == [own]

    run(rig, body)


def test_an_end_listed_before_its_delivery_is_acknowledged_with_it(rig: Rig) -> None:
    async def body(p: PKit) -> None:
        parent = await p.session(1)
        own = await instructed(p, parent, FIRST)
        await tells(p, parent, own)
        await lists(p, parent, 1)
        assert await acknowledged(p) == []
        await sees(p, parent, own)
        await sees(p, parent, own, "tool")
        await lists(p, parent, 1)
        assert sent(p) == [own]
        assert await acknowledged(p) == [(own, "hook"), (ping_id(1), "hook")]

    run(rig, body)


def test_a_restarted_runner_still_knows_both_ids_of_an_end(rig: Rig) -> None:
    """The runner restarts between the listed end and its delivery: the new process sends nothing a second time, and
    acknowledges the delivery under both IDs."""

    async def body(p: PKit) -> None:
        parent = await p.session(1)
        own = await instructed(p, parent, FIRST)
        await tells(p, parent, own)
        await lists(p, parent, 1)
        p.pinger = install(p.env.context, Pinger(p.kit.session_env))  # a new process: nothing remembered
        await lists(p, parent, 1)
        await tells(p, parent, own)
        assert sent(p) == [own]
        assert await acknowledged(p) == []
        await sees(p, parent, own)
        assert await acknowledged(p) == [(own, "hook"), (ping_id(1), "hook")]

    run(rig, body)


def test_a_lost_ping_of_this_device_is_made_again_from_the_listed_one(rig: Rig) -> None:
    """The case the hub's search is for: the end's own ping never came to be. The listed end brings it, and the
    handling that follows late makes no second one."""

    async def body(p: PKit) -> None:
        parent = await p.session(1)
        own = await instructed(p, parent, FIRST)
        await lists(p, parent, 1)
        await tells(p, parent, own)
        assert sent(p) == [own]
        await sees(p, parent, own)
        assert await acknowledged(p) == [(own, "hook"), (ping_id(1), "hook")]

    run(rig, body)


def test_a_ping_that_no_longer_wakes_may_wake_again_once_when_the_hub_asks(rig: Rig) -> None:
    async def body(p: PKit) -> None:
        parent = await p.session(1, state="idle")
        own = await instructed(p, parent, FIRST)
        await tells(p, parent, own)
        async with p.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.ping SET created_at = now() - interval '2 hours', wake = false")
        young = "SELECT wake, created_at > now() - interval '1 hour' FROM runner.ping"
        await lists(p, parent, 1)
        assert await p.env.rows(young) == [(True, True)]
        async with p.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.ping SET created_at = now() - interval '2 hours'")
        await lists(p, parent, 1)  # listed as long as it is not delivered: its window ends all the same
        assert await p.env.rows(young) == [(True, False)]

    run(rig, body)


def test_an_end_the_hub_listed_first_is_not_pinged_a_second_time(rig: Rig) -> None:
    """The listed end arrives before this device knows of it, then this device handles the same end."""

    async def body(p: PKit) -> None:
        parent = await p.session(1)
        own = await instructed(p, parent, FIRST, ended=False)
        async with p.env.pool.connection() as conn:
            at = (await (await conn.execute("SELECT clock_timestamp()")).fetchone() or (None,))[0]
        await lists(p, parent, 1)
        async with p.env.pool.connection() as conn:  # it learns the end late, with the time it had
            await conn.execute("UPDATE runner.subagent_instruction SET accepted_at = created_at, ended_at = %s", (at,))
        await tells(p, parent, own)
        assert sent(p) == [ping_id(1)]
        await sees(p, parent, ping_id(1))
        assert await acknowledged(p) == [(ping_id(1), "hook")]

    run(rig, body)


async def may_wake(p: PKit) -> list[str]:
    """The pings a wake would be handed over for now (`wake.run_once`)."""
    async with p.env.pool.connection() as conn:
        cursor = await conn.execute(wake._CANDIDATES, wake._params())
        return [row[0] for row in await cursor.fetchall()]


async def one_end(p: PKit, parent: str, own: str) -> None:
    """Both sides told the end: one ping went out, it alone wakes the session, and its delivery ends both IDs."""
    assert sent(p) == [own]
    assert [row[0] for row in await p.rows()] == [own]
    assert await may_wake(p) == [own]
    await sees(p, parent, own)
    assert await acknowledged(p) == [(own, "hook"), (ping_id(1), "hook")]
    assert await may_wake(p) == []


async def given_up(p: PKit, _parent: str) -> None:
    """The runner gave the subagent up: its session failed, the turn itself never got an end."""
    assert await p.session(20, state="failed", ended_ago_s=1, vm=False) == CHILD


async def ended_elsewhere(p: PKit, parent: str) -> None:
    """The subagent ran on another device and ended there; this device saw no end of the turn."""
    async with p.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.remote_child (session_id, parent_id, task_id, org_id, wg_id, operation_id, state,"
            " ended_at) VALUES (%s, %s, %s, %s, %s, %s, 'stopped', now() - interval '1 second')",
            (CHILD, parent, TASK, ORG, WG, FIRST),
        )


@pytest.mark.parametrize("listed_first", [False, True], ids=["handled-first", "listed-first"])
@pytest.mark.parametrize("ends", [given_up, ended_elsewhere])
def test_a_subagent_that_ended_without_an_end_of_its_turn_is_one_end(
    rig: Rig, ends: Callable[[PKit, str], Awaitable[None]], listed_first: bool
) -> None:
    """The turn has no end of its own, so the end of the subagent stands for it."""

    async def body(p: PKit) -> None:
        parent = await p.session(1, state="idle")
        own = await instructed(p, parent, FIRST, ended=False)
        await ends(p, parent)
        if listed_first:
            await lists(p, parent, 1)
            await tells(p, parent, own)
        else:
            await tells(p, parent, own)
            await lists(p, parent, 1)
        await one_end(p, parent, own)

    run(rig, body)


def test_an_end_handled_before_its_time_is_stored_is_one_end(rig: Rig) -> None:
    """The turn still counts as running when the end is handled: no listed ping can tell it yet, so this device sends
    its own, and the end the hub lists afterwards takes that one."""

    async def body(p: PKit) -> None:
        parent = await p.session(1, state="idle")
        own = await instructed(p, parent, FIRST, ended=False)
        assert not await same_end.told(p.env.context, FinishedPing(parent, CHILD, own))
        await tells(p, parent, own)
        await over(p, FIRST)
        await lists(p, parent, 1)
        await one_end(p, parent, own)

    run(rig, body)


def test_an_earlier_end_listed_late_hides_no_later_one(rig: Rig) -> None:
    """While the subagent works on its second instruction the hub lists the end of the first: the end of the second is
    another one and gets its own ping."""

    async def body(p: PKit) -> None:
        parent = await p.session(1)
        await instructed(p, parent, FIRST)
        second = await instructed(p, parent, SECOND, ended=False)
        async with p.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.subagent_instruction SET created_at = created_at + interval '1 second'"
                " WHERE operation_id = %s",
                (SECOND,),
            )
        await lists(p, parent, 1)
        await over(p, SECOND)
        await tells(p, parent, second)
        assert sent(p) == [ping_id(1), second]

    run(rig, body)


@pytest.mark.parametrize("restarted", [False, True], ids=["same-process", "restarted"])
@pytest.mark.parametrize("ended", [False, True], ids=["second-runs", "second-ended"])
def test_an_adopted_end_listed_again_after_another_instruction_stays_with_its_ping(
    rig: Rig, ended: bool, restarted: bool
) -> None:
    """The hub lists the end of the first turn until it is told the delivery, also after the subagent got its next
    instruction: no second ping comes of it, and the end of the second turn does not take its ID."""

    async def body(p: PKit) -> None:
        parent = await p.session(1)
        first = await instructed(p, parent, FIRST)
        await lists(p, parent, 1)
        second = await instructed(p, parent, SECOND, ended=False)
        async with p.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.subagent_instruction SET created_at = created_at + interval '1 second'"
                " WHERE operation_id = %s",
                (SECOND,),
            )
        if ended:
            await over(p, SECOND)
        if restarted:
            p.pinger = install(p.env.context, Pinger(p.kit.session_env))
        await lists(p, parent, 1)
        await lists(p, parent, 1)
        assert sent(p) == [first]
        if not ended:
            await over(p, SECOND)
        await tells(p, parent, second)
        await lists(p, parent, 1)
        assert sent(p) == [first, second]
        assert await p.env.rows("SELECT id::text, hub_id::text FROM runner.ping ORDER BY hub_id NULLS LAST") == [
            (first, ping_id(1)),
            (second, None),
        ]
        await sees(p, parent, second)
        assert await acknowledged(p) == [(second, "hook")]
        await sees(p, parent, first)
        assert await acknowledged(p) == [(second, "hook"), (first, "hook"), (ping_id(1), "hook")]

    run(rig, body)


def test_two_listed_ends_of_one_subagent_stay_two_pings(rig: Rig) -> None:
    """The ping of this device stands for one ID of the hub; the other one is delivered and acknowledged as its own."""

    async def body(p: PKit) -> None:
        parent = await p.session(1)
        own = await instructed(p, parent, FIRST)
        await lists(p, parent, 1, 2)
        await lists(p, parent, 1, 2)
        assert sent(p) == [own, ping_id(2)]
        await sees(p, parent, own)
        await sees(p, parent, ping_id(2))
        assert await acknowledged(p) == [(own, "hook"), (ping_id(1), "hook"), (ping_id(2), "hook")]

    run(rig, body)


async def accepts(p: PKit, session: str, ping: str) -> None:
    """The guest accepted the prompt that wakes the session for the ping."""
    async with p.env.pool.connection() as conn:
        await acting.continuation(
            conn, session_id=session, prompt_id=wake.wake_id(ping), actor_id=None, cause=wake.CAUSE
        )
    state = {"state": "prompt_accepted", "prompt_id": wake.wake_id(ping), "at": AT}
    await p.journal([(session, "session.state", state)])


@pytest.mark.parametrize("was_sent", [True, False], ids=["sent-to-the-vm-before", "not-sent-yet"])
def test_an_accepted_wake_delivers_its_ping_without_the_guest_s_own_report(rig: Rig, was_sent: bool) -> None:
    """The guest that takes the wake prompt does not hold the ping: it was sent to the VM the session had before, or not
    yet when the session was resumed. The turn began for it, so the hub is told under both IDs, and once."""

    async def body(p: PKit) -> None:
        parent = await p.session(1, state="idle")
        own = await instructed(p, parent, FIRST)
        if was_sent:
            await lists(p, parent, 1)
        else:
            async with p.env.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.ping (id, session_id, kind, ref, hub_id) VALUES (%s, %s, %s, %s, %s)",
                    (own, parent, "subagent.finished", CHILD, ping_id(1)),
                )
        assert sent(p) == ([own] if was_sent else [])
        assert await acknowledged(p) == []
        await accepts(p, parent, own)
        both = [(own, "hook"), (ping_id(1), "hook")]
        assert await acknowledged(p) == both
        await p.pinger.flush()  # the ping still reaches the guest, which shows it in this turn
        assert sent(p) == [own]
        await sees(p, parent, own)
        assert await acknowledged(p) == both

    run(rig, body)


def test_another_accepted_prompt_delivers_no_ping(rig: Rig) -> None:
    """Only the prompt that names the end tells it: a turn begun for anything else proves nothing (ADR-4685)."""

    async def body(p: PKit) -> None:
        parent = await p.session(1, state="idle")
        own = await instructed(p, parent, FIRST)
        await tells(p, parent, own)
        await accepts(p, parent, ping_id(7))
        assert await acknowledged(p) == []
        assert [row[6] for row in await p.rows()] == [False]

    run(rig, body)


def test_a_subagent_of_an_earlier_session_keeps_the_id_of_the_hub(rig: Rig) -> None:
    async def body(p: PKit) -> None:
        earlier, current = await p.session(1, state="stopped"), await p.session(2)
        await instructed(p, earlier, FIRST)
        await lists(p, current, 1)
        assert sent(p) == [ping_id(1)]
        await sees(p, current, ping_id(1))
        assert await acknowledged(p) == [(ping_id(1), "hook")]

    run(rig, body)
