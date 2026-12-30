"""U-RUN-quota: a login that was just stored is read ahead of what the round only repeats (`quota.ahead`), for every
kind of subscription alike; before, it waited for each slow read of an unrelated subscription in front of it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from itertools import pairwise
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.credentials import subscriptions
from agent_runner.quota import after_limit, after_login, ahead, renewal, tasks
from agent_runner.quota.subscription import POLL_S
from agent_runner.sessions.records import time_text

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, WALL
from ..credentials.subscription_kit import KIND, PROGRAM_KIND
from .test_login_refusals import all_waiting_rows, lose_one_answer, refuse_one_write
from .test_passing_renewal_failures import EVERY_LOGIN, NOW, PRIMARY, Provider, Scene, login_of, run


def begin(scene: Scene) -> ahead.Pass:
    """The round of a new login is under way."""
    found = ahead.of(scene.env.context)
    found.running = found.reading = True
    return found


@EVERY_LOGIN
def test_a_login_read_before_waits_and_a_new_one_does_not(store_dsn: str, kind: str, owner: str) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        await scene.tick(NOW)
        found = begin(scene)
        await scene.tick(NOW + POLL_S)
        assert provider.reads == ["access-0"]
        found.reading = False
        await scene.tick(NOW + POLL_S + 1)  # made up for at once
        assert provider.reads == ["access-0", "access-0"]
        found.reading = True
        scene.store_login(login_of(kind, "new"), 2)
        await scene.notice()
        await scene.tick(NOW + POLL_S + 2)
        assert provider.reads == ["access-0", "access-0", "access-new"]

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("refused", [False, True], ids=["due", "refused"])
def test_a_renewal_that_is_only_due_waits(store_dsn: str, kind: str, owner: str, refused: bool) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = {"access-0"} if refused else set()
        found = begin(scene)
        await scene.tick(NOW)
        assert (provider.reads, provider.asked) == (["access-0"], int(refused))
        found.reading = False
        await scene.tick(NOW + 1)
        assert provider.asked == 1

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "expires_at": time_text(NOW + 60)})


@pytest.mark.parametrize("rounds", [0, 1, ahead.MOST_ROUNDS], ids=["regular", "between", "owed"])
@pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND])
def test_a_slow_read_of_another_subscription_holds_a_new_login_up_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, rounds: int
) -> None:
    """Two subscriptions are due and the first one's read is slow when the third one's login is noticed: that one is
    read next, the second one with the regular round after it - also when the slow read is of the round that makes up
    for the ones before it (Review 2 of #4453), or of the one before that (Review 2 of #4462)."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        context, lock, at = scene.env.context, asyncio.Lock(), [NOW]
        begun, answers = asyncio.Event(), asyncio.Event()
        scene.hub.add(login_of(kind, "1"), owner=ORG_A, kind=kind)
        await scene.tick(at[0])
        assert sorted(provider.reads) == ["access-0", "access-1"]

        async def slow(request: httpx.Request) -> httpx.Response:
            found = provider.usage(request)
            begun.set()
            await answers.wait()
            return found

        async def once(starts: Callable[[], None] = lambda: None) -> None:
            async with lock:
                ahead.begin_round(context)
                starts()
                await scene.tick(at[0])
                ahead.end_round(context, done=True)

        poller = scene.further if kind == KIND else scene.program
        poller.client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow))
        service = SimpleNamespace(env=SimpleNamespace(desired={"quota_poll_owners": [ORG_A]}))
        monkeypatch.setattr(after_login, "running_service", lambda _context: service)
        setattr(context, after_limit.ROUND, SimpleNamespace(run=once))
        at[0] += POLL_S
        ahead.of(context).rounds = rounds
        regular = asyncio.create_task(once())
        await begun.wait()
        new = scene.hub.add(login_of(kind, "new"), owner=ORG_A, kind=kind)
        await subscriptions.fetch(context, new, kind)
        after_login.soon(context, ORG_A)
        answers.set()
        await regular
        await after_limit.settle(context)
        first, second = provider.reads[2:]
        assert second == "access-new"
        assert not ahead.only_new(context)
        at[0] += 30
        await once()
        assert provider.reads[4:] == [{"access-0": "access-1", "access-1": "access-0"}[first]]

    run(store_dsn, kind, ORG_A, body)


def test_nothing_waits_for_a_login_nobody_serves() -> None:
    context = SimpleNamespace()
    assert not ahead.only_new(context)
    found = ahead.of(context)
    found.waiting.add(ORG_A)
    assert not ahead.only_new(context)  # the task that serves it does not run
    found.running = True
    assert ahead.only_new(context)
    found.waiting.clear()
    assert not ahead.only_new(context)


@EVERY_LOGIN
def test_notices_without_a_pause_do_not_keep_a_login_unread(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str
) -> None:
    """Review 2 of #4450: a new login waits in every round, so the ones read before were never read or renewed again."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        at = [NOW]

        async def tick(*_args: Any) -> None:
            await scene.tick(at[0])

        monkeypatch.setattr(tasks, "tick", tick)
        rounds = tasks.Round(scene.env.context, cast(Any, None), None)
        await rounds.run()
        found = ahead.of(scene.env.context)
        found.running = True
        found.waiting.add("somebody else")
        read = []
        for _round in range(7):
            at[0] += POLL_S
            before = len(provider.reads)
            await rounds.run()
            read.append(len(provider.reads) - before)
        assert read == [0, 0, 1, 0, 0, 1, 0]

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND])
def test_each_round_that_makes_up_reads_one_login_that_is_due(store_dsn: str, kind: str) -> None:
    """Review 2 of #4453: a new login waits for one of the overdue logins, never for all of them."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        scene.hub.add(login_of(kind, "1"), owner=ORG_A, kind=kind)
        await scene.tick(NOW)
        found = ahead.of(scene.env.context)
        found.running = True
        found.waiting.add("somebody else")
        read = []
        for step in range(5):
            before = len(provider.reads)
            ahead.begin_round(scene.env.context)
            await scene.tick(NOW + POLL_S + step)
            ahead.end_round(scene.env.context, done=True)
            read.append(len(provider.reads) - before)
        assert read == [0, 0, 1, 0, 1]
        assert sorted(provider.reads[2:]) == ["access-0", "access-1"]

    run(store_dsn, kind, ORG_A, body)


@pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND])
def test_a_round_that_makes_up_renews_one_login_that_is_only_due(store_dsn: str, kind: str) -> None:
    def due(name: str) -> dict[str, Any]:
        return {**login_of(kind, name), "expires_at": time_text(NOW + 60)}

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        scene.hub.add(due("1"), owner=ORG_A, kind=kind)
        found = ahead.of(scene.env.context)
        found.running, found.rounds = True, ahead.MOST_ROUNDS
        found.waiting.add("somebody else")
        made = []
        for step in range(8):
            ahead.begin_round(scene.env.context)
            await scene.tick(NOW + step)
            ahead.end_round(scene.env.context, done=True)
            made.append((len(provider.reads), provider.asked))
        # the first round renews one and reads the other login, which is new; then no round makes more than one read or
        # renewal, and the read of a renewed login is one of them (Review 2 of #4459)
        sums = [sum(one) for one in made]
        assert (sums[0], sums[-1]) == (2, 5)
        assert all(after - before <= 1 for before, after in pairwise(sums))
        assert (provider.asked, sorted(provider.reads[1:])) == (2, ["access-1", "access-2"])

    run(store_dsn, kind, ORG_A, body, login=due("0"))


async def _renewed(scene: Scene, provider: Provider) -> None:
    """The round that makes up renewed the login, which is not read yet; the next round finds out what is due."""
    context = scene.env.context
    provider.refused = set()
    found = ahead.of(context)
    found.running, found.rounds = True, ahead.MOST_ROUNDS
    found.waiting.add("somebody else")
    ahead.begin_round(context)
    await scene.tick(NOW)
    ahead.end_round(context, done=True)
    assert (provider.asked, "access-1" in provider.reads) == (1, False)
    found.rounds = ahead.MOST_ROUNDS - 1
    ahead.begin_round(context)


@EVERY_LOGIN
def test_a_login_stored_again_under_the_version_of_a_renewal_is_read_at_once(
    store_dsn: str, kind: str, owner: str
) -> None:
    """Review 1 of #4462: the record is removed and stored again, and its login has the version this device renewed. It
    is a new one, while the renewed one waits for its turn."""

    async def body(scene: Scene, provider: Provider) -> None:
        await _renewed(scene, provider)
        await scene.tick(NOW + 1)
        assert "access-1" not in provider.reads
        of: dict[str, Any] = {"owner": owner, "kind": scene.record_kind, "primary": scene.primary}
        scene.hub.add(login_of(kind, "new"), version=2, record_id=scene.id, ts=WALL + 10, **of)
        await scene.notice()
        await scene.tick(NOW + 2)
        assert provider.reads[-1:] == ["access-new"]

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "expires_at": time_text(NOW + 60)})


@EVERY_LOGIN
@pytest.mark.parametrize("before", ["found", "noticed", "failed-again"])
def test_a_renewal_whose_answer_was_lost_is_no_new_login(store_dsn: str, kind: str, owner: str, before: str) -> None:
    """The hub stored the renewal. The device finds it with the next try of its write, or reads the record before; then
    the next try may fail as well (Review 1 of #4462)."""

    async def body(scene: Scene, provider: Provider) -> None:
        lose_one_answer(scene)
        await _renewed(scene, provider)
        assert await all_waiting_rows(scene) == 1
        at = NOW + 1
        if before != "found":
            await scene.notice()
            await scene.tick(at)
            assert "access-1" not in provider.reads
        if before == "failed-again":
            refuse_one_write(scene)
            at += renewal.RETRY_S
            await scene.tick(at)
            await scene.tick(at + 1)
            assert await all_waiting_rows(scene) == 1
            assert "access-1" not in provider.reads
        await scene.tick(at + renewal.RETRY_S)
        await scene.tick(at + renewal.RETRY_S + 1)
        assert await all_waiting_rows(scene) == 0
        assert (provider.asked, "access-1" in provider.reads) == (1, False)
        ahead.of(scene.env.context).waiting.clear()
        await scene.tick(at + renewal.RETRY_S + 2)
        assert provider.reads[-1:] == ["access-1"]

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "expires_at": time_text(NOW + 60)})


@EVERY_LOGIN
def test_a_record_stored_again_with_the_tokens_of_a_waiting_renewal_is_a_new_login(
    store_dsn: str, kind: str, owner: str
) -> None:
    """Review 2 of #4462: the hub did not take the renewal, and then its tokens were stored as another login."""

    async def body(scene: Scene, provider: Provider) -> None:
        refuse_one_write(scene)
        await _renewed(scene, provider)
        assert await all_waiting_rows(scene) == 1
        of: dict[str, Any] = {"owner": owner, "kind": scene.record_kind, "primary": scene.primary}
        scene.hub.add(login_of(kind, "1"), version=2, record_id=scene.id, ts=WALL + 10, **of)
        await scene.notice()
        await scene.tick(NOW + renewal.RETRY_S + 1)
        assert await all_waiting_rows(scene) == 0
        assert provider.reads[-1:] == ["access-1"]  # in the round that ends the renewal (Review 2 of #4465)

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "expires_at": time_text(NOW + 60)})


def test_the_login_of_a_renewal_stays_known_while_the_next_one_is_written() -> None:
    """Review 2 of #4465: the write of the next renewal fails, and the record still holds the login before it."""
    context = SimpleNamespace()
    first, again, second, third = ("a", 2, "1"), ("a", 2, "2"), ("a", 3, "3"), ("a", 4, "4")
    for login in (first, again, second):
        ahead.stored(context, login)
    assert all(ahead.renewed(context, login) for login in (first, again, second))
    ahead.stored(context, third)
    assert [ahead.renewed(context, login) for login in (first, again, second, third)] == [False, False, True, True]
    assert not ahead.renewed(context, ("a", 3, "another"))


async def _both(scene: Scene, at: float) -> None:
    """One round of both pollers of the first program: the owner's primary record, then the further ones."""
    desired = {"quota_poll_owners": [scene.owner], "subscriptions": {"api": scene.api, "primary_renewal": True}}
    ahead.begin_round(scene.env.context)
    await scene.first.tick(desired, at)
    await scene.further.tick(desired, at)
    ahead.end_round(scene.env.context, done=True)


def test_the_marked_record_and_a_further_one_take_turns(store_dsn: str) -> None:
    """Review 1 of #4458: the read of the marked record uses the round up like that of any other one."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        scene.hub.add(login_of(KIND, "1"), owner=ALICE, kind=KIND)
        await _both(scene, NOW)
        assert provider.reads == ["access-0", "access-1"]
        found = ahead.of(scene.env.context)
        found.running, found.rounds = True, ahead.MOST_ROUNDS
        found.waiting.add("somebody else")
        for step in range(3):
            await _both(scene, NOW + POLL_S + step)
        assert provider.reads[2:] == ["access-0", "access-1"]

    run(store_dsn, PRIMARY, ALICE, body)


@pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND])
def test_a_renewal_that_keeps_failing_leaves_the_others_their_turn(store_dsn: str, kind: str) -> None:
    """Review 1 of #4458: the renewals fail and are due again before each round that makes up. The one in front does not
    take every one of these rounds, each login is read as well, and a held-back renewal uses no round up."""

    def due(name: str) -> dict[str, Any]:
        return {**login_of(kind, name), "expires_at": time_text(NOW + 60)}

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused, provider.broken = set(), httpx.ConnectError
        scene.hub.add(due("1"), owner=ORG_A, kind=kind)
        found = ahead.of(scene.env.context)
        await scene.tick(NOW)
        assert (sorted(provider.reads), provider.asked) == (["access-0", "access-1"], 2)
        found.running, found.rounds = True, ahead.MOST_ROUNDS
        found.waiting.add("somebody else")
        made = []
        for step in range(1, 11):
            before = len(provider.reads), provider.asked
            ahead.begin_round(scene.env.context)
            await scene.tick(NOW + step * POLL_S)
            ahead.end_round(scene.env.context, done=True)
            made.append((len(provider.reads) - before[0], provider.asked - before[1]))
        assert all(sum(one) <= 1 for one in made)  # a new login waits for one of them, never for more
        assert sorted(provider.reads[2:4]) == ["access-0", "access-1"]
        assert provider.asked >= 4

    run(store_dsn, kind, ORG_A, body, login=due("0"))


def test_logins_that_become_due_anew_do_not_push_in() -> None:
    """Review 2 of #4459: before each round another login in front became due, and the one behind them never had its
    turn. What is no longer due leaves the queue."""
    context, taken = SimpleNamespace(), list[str]()
    found = ahead.of(context)
    found.running, found.waiting = True, {ORG_A}
    for step in range(6):
        ahead.begin_round(context)
        taken += [name for name in (f"front-{step}", "behind") if ahead.takes(context, name)]
        ahead.end_round(context, done=True)
        assert len(found.queue) <= 3
    assert "behind" in taken


def test_a_login_in_front_that_is_always_due_leaves_the_others_their_turn() -> None:
    """Review 1 of #4465: regular rounds and those of a new login alternate, and each notice comes during the read of
    the login in front. The round that makes up takes the one that waits longest, although no new login waits yet."""
    context, taken = SimpleNamespace(), list[str]()
    found = ahead.of(context)
    found.running = True
    for step in range(6):
        ahead.begin_round(context)
        for name in ("front", "behind"):
            if ahead.takes(context, name):
                taken.append(name)
                found.waiting.add(ORG_A)
        ahead.end_round(context, done=True)
        if step % 2:
            found.waiting.clear()
    assert taken == ["front", "behind", "front"]


def test_a_round_that_makes_up_waits_for_nothing_that_is_no_longer_due() -> None:
    """What waited longest is not due any more: the next round goes on with the one behind it."""
    context = SimpleNamespace()
    found = ahead.of(context)
    found.running, found.rounds, found.queue = True, ahead.MOST_ROUNDS, ["gone", "a"]
    took = []
    for _round in range(2):
        ahead.begin_round(context)
        took.append(ahead.takes(context, "a"))
        ahead.end_round(context, done=True)
    assert took == [False, True]


def test_rounds_that_keep_failing_wait_for_nothing_that_is_no_longer_due() -> None:
    """Review 1 of #4467: a round that fails drops nothing from the queue, so its front held every other one up."""
    context, taken = SimpleNamespace(), list[str]()
    found = ahead.of(context)
    found.running, found.rounds, found.queue = True, ahead.MOST_ROUNDS, ["gone", "a", "b"]
    for _round in range(8):
        ahead.begin_round(context)
        taken += [name for name in ("a", "b") if ahead.takes(context, name)]
        ahead.end_round(context, done=False)
    assert {"a", "b"} <= {*taken}


def test_the_rounds_that_make_up_take_turns() -> None:
    """Each of three that are always due is taken before one is taken again."""
    context, taken = SimpleNamespace(), list[str]()
    found = ahead.of(context)
    found.running, found.waiting = True, {ORG_A}
    for _round in range(14):
        ahead.begin_round(context)
        took = [name for name in ("a", "b", "c") if ahead.takes(context, name)]
        assert len(took) <= 1
        taken += took
        ahead.end_round(context, done=True)
    assert taken == ["a", "b", "c", "a", "b", "c"]
    found.waiting.clear()
    found.rounds = ahead.MOST_ROUNDS
    ahead.begin_round(context)
    assert all(ahead.takes(context, name) for name in ("a", "b", "c"))
    ahead.end_round(context, done=True)
    assert (found.rounds, found.queue) == (0, [])


def test_a_round_that_fails_after_its_one_read_lets_a_new_login_go_first() -> None:
    """Review 2 of #4458: a login noticed during that read waited for another one after the error."""
    context = SimpleNamespace()
    found = ahead.of(context)
    found.running, found.rounds = True, ahead.MOST_ROUNDS
    ahead.begin_round(context)
    assert ahead.takes(context, "a")
    found.waiting.add(ORG_A)
    ahead.end_round(context, done=False)
    ahead.begin_round(context)
    assert not ahead.takes(context, "b")
    ahead.end_round(context, done=True)
    ahead.begin_round(context)
    assert [name for name in ("a", "b") if ahead.takes(context, name)] == ["b"]


def test_a_round_that_fails_makes_up_for_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    context, asked, fails = SimpleNamespace(), list[bool](), [True]

    async def tick(*_args: Any) -> None:
        if fails[0] and ahead.of(context).whole:
            raise OSError("the store is away")
        asked.append(ahead.takes(context, "a"))

    async def main() -> None:
        monkeypatch.setattr(tasks, "tick", tick)
        rounds, found = tasks.Round(context, cast(Any, None), None), ahead.of(context)
        found.running, found.waiting = True, {ORG_A}
        await rounds.run()
        await rounds.run()
        with pytest.raises(OSError, match="store"):
            await rounds.run()
        fails[0] = False
        await rounds.run()
        await rounds.run()
        assert asked == [False, False, True, False]

    asyncio.run(main())
