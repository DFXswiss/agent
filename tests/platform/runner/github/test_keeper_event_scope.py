"""The scope of the conflict watch's early rounds (ADR-2032, the hub's switch `keeper_event_scope`):
`events.keeper_pause`, `events.route`, `events.publish` and `watch.run_once` step 12, on a clock that moves only when
the code sleeps. No repository here is real."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import events, watch

TICK = events.TICK_S
ONE, TWO = "Invented-Owner/One", "invented-owner/two"


@dataclass
class Clock:
    """The daemon's clock of a test: `sleep` moves it and yields to the loop."""

    now: float = 1000.0
    sleeps: list[float] = field(default_factory=list)
    during: Callable[[], None] | None = None
    """Something that happens one second into the next sleep, which ends there."""

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if self.during is not None:
            self.during()
            self.during = None
            seconds = 1.0
        self.now += seconds
        await asyncio.sleep(0)


@pytest.fixture
def scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's switch `keeper_event_scope` on, as a device state publishes it."""
    monkeypatch.setattr(events, "SCOPED", [False])
    events.publish({"limits": {"keeper_event_scope": True}})
    assert events.SCOPED == [True]


def daemon() -> tuple[Any, Clock]:
    clock = Clock()
    log = SimpleNamespace(write=lambda _text: None, flush=lambda: None)
    return SimpleNamespace(host=SimpleNamespace(clock=clock, sleep=clock.sleep), log=log), clock


async def delivered(context: Any, *items: dict[str, Any]) -> int:
    """Route a feed answer of `items` as `events.pull` does (no sealed fields, no hook)."""
    settings: Any = SimpleNamespace(cache=SimpleNamespace(touch=lambda *_args: None))
    answer = {"events": list(items), "hooks": [], "next": 1}
    return await events.route(context, b"", events.feed_for(context), settings, answer)


def push(repo: str) -> dict[str, Any]:
    return {"seq": 1, "event": "push", "repo": repo}


def test_the_switch_is_on_only_when_the_device_state_names_it_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "SCOPED", [False])
    cases: list[tuple[Mapping[str, Any] | None, bool]] = [
        ({"limits": {"keeper_event_scope": True}}, True),
        ({"limits": {"keeper_event_scope": "true"}}, False),
        ({"limits": {}}, False),
        ({}, False),
        (None, False),
    ]
    for state, on in cases:
        events.publish(state)
        assert [on] == events.SCOPED, state


def test_a_round_woken_by_an_event_names_the_events_repository_and_a_tick_names_none(scoped: None) -> None:
    async def body() -> None:
        context, clock = daemon()
        assert await events.keeper_pause(context, TICK) is None  # the first round is a full one
        assert clock.sleeps == [TICK]
        assert await delivered(context, push(ONE)) == 1
        clock.sleeps.clear()
        assert await events.keeper_pause(context, TICK) == frozenset({"/repos/invented-owner/one"})
        assert clock.sleeps == [events.KEEPER_MIN_S]
        feed = events.feed_for(context)
        assert not feed.keeper.is_set()
        assert feed.scope == set()
        clock.sleeps.clear()
        assert await events.keeper_pause(context, TICK) is None  # no event: the tick runs out, a full round
        assert clock.now == 1000.0 + 2 * TICK

    asyncio.run(body())


def test_two_events_of_different_repositories_before_one_round_name_both(scoped: None) -> None:
    async def body() -> None:
        context, _clock = daemon()
        assert await events.keeper_pause(context, TICK) is None
        assert await delivered(context, push(ONE), {"seq": 2, "event": "pull_request", "repo": TWO}) == 2
        assert await events.keeper_pause(context, TICK) == frozenset(
            {"/repos/invented-owner/one", "/repos/invented-owner/two"}
        )

    asyncio.run(body())


def test_an_event_without_a_repository_wakes_nothing(scoped: None) -> None:
    async def body() -> None:
        context, clock = daemon()
        assert await events.keeper_pause(context, TICK) is None
        assert await delivered(context, {"seq": 1, "event": "push"}) == 0
        feed = events.feed_for(context)
        assert not feed.keeper.is_set()
        assert feed.scope == set()
        clock.sleeps.clear()
        assert await events.keeper_pause(context, TICK) is None  # the full round of the tick, as before
        assert clock.sleeps == [TICK]

    asyncio.run(body())


def test_an_event_during_a_round_is_kept_for_the_next_round(scoped: None) -> None:
    async def body() -> None:
        context, clock = daemon()
        assert await events.keeper_pause(context, TICK) is None
        await delivered(context, push(ONE))
        assert await events.keeper_pause(context, TICK) == frozenset({"/repos/invented-owner/one"})
        await delivered(context, push(TWO))  # while the round runs
        clock.sleeps.clear()
        assert await events.keeper_pause(context, TICK) == frozenset({"/repos/invented-owner/two"})
        assert clock.sleeps == [events.KEEPER_MIN_S]  # no wait for the tick: the event was set already

    asyncio.run(body())


def test_the_deadline_forces_a_full_round_under_a_steady_stream_of_events(scoped: None) -> None:
    async def body() -> None:
        context, clock = daemon()
        assert await events.keeper_pause(context, TICK) is None
        full_at = clock.now
        kinds: list[bool] = []
        for _ in range(20):
            await delivered(context, push(ONE))  # an event before every pause: never a quiet tick
            ended = clock.now
            scope = await events.keeper_pause(context, TICK)
            assert clock.now - ended >= events.KEEPER_MIN_S  # never back to back
            kinds.append(scope is None)
            if scope is None:  # the later of the deadline and `KEEPER_MIN_S` after the previous round ended
                assert clock.now <= max(full_at + TICK, ended + events.KEEPER_MIN_S)
                full_at = clock.now
            await clock.sleep(1.0)  # the round itself
        assert kinds.count(True) >= 2
        assert kinds[: kinds.index(True)] == [False] * kinds.index(True)

    asyncio.run(body())


def test_a_full_round_that_took_longer_than_the_tick_is_followed_by_a_full_round(scoped: None) -> None:
    async def body() -> None:
        context, clock = daemon()
        assert await events.keeper_pause(context, TICK) is None
        await clock.sleep(TICK + 1)  # the full round took longer than the tick
        await delivered(context, push(ONE))
        clock.sleeps.clear()
        assert await events.keeper_pause(context, TICK) is None
        assert clock.sleeps == [events.KEEPER_MIN_S]  # the full round is due, but never back to back
        await clock.sleep(TICK - 10)  # a full round shorter than the tick, ended less than `KEEPER_MIN_S` before it
        clock.sleeps.clear()
        assert await events.keeper_pause(context, TICK) is None  # no event
        assert clock.sleeps == [10.0, events.KEEPER_MIN_S - 10.0]

    asyncio.run(body())


def test_the_switch_turned_off_after_a_scoped_round_keeps_the_deadline_of_the_last_full_round(scoped: None) -> None:
    async def body() -> None:
        context, clock = daemon()
        assert await events.keeper_pause(context, TICK) is None
        full_at = clock.now
        await delivered(context, push(ONE))
        assert await events.keeper_pause(context, TICK) == frozenset({"/repos/invented-owner/one"})
        await clock.sleep(1.0)  # the scoped round
        events.SCOPED[0] = False
        assert await events.keeper_pause(context, TICK) is None
        assert clock.now == full_at + TICK  # not a whole tick after the scoped round
        assert events.feed_for(context).full_at is None
        clock.sleeps.clear()
        assert await events.keeper_pause(context, TICK) is None
        assert clock.sleeps == [TICK]  # from then on as before the switch

    asyncio.run(body())


def test_a_wait_begun_with_the_switch_on_gives_a_full_round_once_it_is_off(scoped: None) -> None:
    async def body() -> None:
        context, clock = daemon()
        assert await events.keeper_pause(context, TICK) is None
        feed = events.feed_for(context)

        def off_and_event() -> None:
            events.SCOPED[0] = False
            feed.scope.add(events.repo_path(ONE))
            feed.keeper.set()

        clock.during = off_and_event
        assert await events.keeper_pause(context, TICK) is None
        assert feed.full_at is None
        assert feed.scope == set()
        assert not feed.keeper.is_set()

    asyncio.run(body())


def test_with_the_switch_off_every_round_is_full_and_waits_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "SCOPED", [False])

    async def body() -> None:
        context, clock = daemon()
        assert await events.keeper_pause(context, TICK) is None
        assert clock.sleeps == [TICK]
        await delivered(context, push(ONE))
        clock.sleeps.clear()
        assert await events.keeper_pause(context, TICK) is None
        assert clock.sleeps == [events.KEEPER_MIN_S]
        assert events.feed_for(context).scope == set()
        assert events.feed_for(context).full_at is None

    asyncio.run(body())


def link(repo: str, number: int) -> watch.Link:
    return watch.Link("wg", 1, f"tag-{number}", "task", f"session-{number}", repo, number, None, b"k", b"m")


def rounds(monkeypatch: pytest.MonkeyPatch, links: list[watch.Link]) -> tuple[Any, list[int]]:
    """A deliverer whose assignment names `links`; the numbers of the links each round reads (`watch._one`)."""
    read: list[int] = []
    context = SimpleNamespace()
    deliverer = SimpleNamespace(env=SimpleNamespace(context=context, wall=lambda: 1_000_000.0))

    async def assignment(_deliverer: Any) -> tuple[list[watch.Link], list[Any], list[Any]]:
        return list(links), [], []

    async def none(*_args: Any) -> Any:
        return None

    async def no_forks(_env: Any) -> dict[Any, str]:
        return {}

    async def no_locals(_env: Any, _links: Any) -> list[watch.Link]:
        return []

    async def one(_deliverer: Any, found: watch.Link, _notice: Any = None) -> None:
        read.append(found.number)

    monkeypatch.setattr(watch, "assignment", assignment)
    monkeypatch.setattr(watch, "local_links", no_locals)
    monkeypatch.setattr(watch, "own_forks", no_forks)
    monkeypatch.setattr(watch, "_one", one)
    monkeypatch.setattr(watch, "settled", none)
    return deliverer, read


def test_a_scoped_round_reads_only_the_links_of_the_named_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    links = [link(ONE, 1), link(TWO, 2), link(ONE.upper(), 3)]
    deliverer, read = rounds(monkeypatch, links)

    async def body() -> None:
        assert await watch.run_once(deliverer, frozenset({events.repo_path(ONE)})) == 0
        assert sorted(read) == [1, 3]  # names compared in lower case on both sides
        read.clear()
        assert await watch.run_once(deliverer, None) == 0  # a full round, also the round of a tick
        assert sorted(read) == [1, 2, 3]
        read.clear()
        assert await watch.run_once(deliverer) == 0  # as `tasks._watch` calls it with the switch off
        assert sorted(read) == [1, 2, 3]
        read.clear()
        assert await watch.run_once(deliverer, frozenset()) == 0  # a scope without a link: nothing is read
        assert read == []

    asyncio.run(body())


def test_only_a_full_round_drops_the_rules_of_the_bases_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    deliverer, _read = rounds(monkeypatch, [link(ONE, 1), link(TWO, 2)])

    async def body() -> None:
        kept = watch.memory(deliverer.env.context)
        reading: asyncio.Future[tuple[Any, str]] = asyncio.get_running_loop().create_future()
        reading.set_result((None, "digest"))
        key = ("invented-owner/two", "develop", "key")
        kept.rules[key] = ("a" * 40, reading)
        kept.rules_asked = {key}
        await watch.run_once(deliverer, frozenset({events.repo_path(ONE)}))
        assert key in kept.rules  # a scoped round keeps the rule of the base it did not read
        assert kept.rules_asked == {key}
        await watch.run_once(deliverer, None)
        assert key not in kept.rules  # the full round asked for it no more
        assert kept.rules_asked == set()

    asyncio.run(body())


def test_a_scoped_round_keeps_the_maps_of_every_assigned_link(monkeypatch: pytest.MonkeyPatch) -> None:
    links = [link(ONE, 1), link(TWO, 2)]
    deliverer, _read = rounds(monkeypatch, links)

    async def body() -> None:
        kept = watch.memory(deliverer.env.context)
        for found in links:
            kept.clean_at[found.candidate_key] = datetime(2026, 12, 24, tzinfo=UTC)
        await watch.run_once(deliverer, frozenset({events.repo_path(ONE)}))
        assert set(kept.clean_at) == {found.candidate_key for found in links}

    asyncio.run(body())
