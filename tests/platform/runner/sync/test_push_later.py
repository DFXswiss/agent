"""U-RUN-outbox-later (ADR-048, a push that waits is answered at once): while the device state names
`outbox_answers_later` the runner sends `later` with every push and asks for the answer of one the hub has not stored
yet. `queued` moves no position, a push the hub no longer knows goes again, and an older hub gets what it knows."""

from __future__ import annotations

import pytest

from agent_runner.sync.confirm import CONFIRMED
from agent_runner.sync.http import HubRefusal
from agent_runner.sync.push import ANSWER_ASK_S

from .conftest import Env, Harness, run, uuid
from .test_push import METRICS, adopt, enqueue_many, posts
from .test_push_hedge import acked
from .test_resync import combined_runtime
from .test_start_ahead import behind, sent_ahead

ANSWERS = {"outbox_answers_later": True}


def asks(env: Env) -> list[str]:
    return [request.body["push"] for request in env.hub.requests if request.target == "/v1/device/outbox/answer"]


async def ready(env: Env, items: int = 3) -> None:
    await adopt(env)
    env.sync.take(ANSWERS)
    await enqueue_many(env, "metrics", [METRICS] * items)


def test_a_push_the_hub_has_not_stored_yet_is_asked_for_until_it_is(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await ready(env)
            env.hub.queues = 3
            outcome = await env.sync.pusher.push_once()
            assert (outcome.sent, outcome.acked_through) == (3, 3)
            assert len(posts(env)) == 1
            assert posts(env)[0]["later"] is True
            assert len(asks(env)) == 3
            assert len(set(asks(env))) == 1
            assert env.clock.sleeps.count(ANSWER_ASK_S) == 3
            assert await acked(env) == 3

    run(body)


def test_an_answer_that_comes_at_once_is_asked_for_by_no_request(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await ready(env)
            assert (await env.sync.pusher.push_once()).acked_through == 3
            assert asks(env) == []

    run(body)


@pytest.mark.parametrize("state", [{}, {"outbox_answers_later": False}])
def test_a_hub_that_does_not_name_the_field_gets_none(harness: Harness, state: dict[str, bool]) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await ready(env)
            env.sync.take(state)
            env.hub.knows_later = False
            assert (await env.sync.pusher.push_once()).acked_through == 3
            assert ["later" in push for push in posts(env)] == [False]

    run(body)


def test_a_push_the_hub_no_longer_knows_goes_again_and_moves_nothing_before(harness: Harness) -> None:
    """The hub was restarted while the push waited: nothing of it was acknowledged."""

    async def body() -> None:
        async with harness.env() as env:
            await ready(env)
            env.hub.queues = 1
            env.hub.scripted = [(200, {"queued": uuid()}, {})]
            with pytest.raises(HubRefusal) as refused:
                await env.sync.pusher.push_once()
            assert (refused.value.status, refused.value.code) == (404, "not_found")
            assert (await acked(env), env.hub.last) == (0, 0)
            assert (await env.sync.pusher.push_once()).acked_through == 3
            assert [push["items"] for push in posts(env)] == [posts(env)[0]["items"]] * 2

    run(body)


def test_a_hub_gone_back_to_one_without_the_field_gets_the_push_at_once_without_it(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await ready(env)
            env.hub.knows_later = False
            assert (await env.sync.pusher.push_once()).acked_through == 3
            assert ["later" in push for push in posts(env)] == [True, False]
            await enqueue_many(env, "metrics", [METRICS])
            assert (await env.sync.pusher.push_once()).acked_through == 4
            assert "later" not in posts(env)[-1]  # until a device state names the field again
            env.sync.take(ANSWERS)
            assert env.sync.pusher.answers_later

    run(body)


def test_a_refusal_of_a_push_that_waited_is_handled_as_any_other(harness: Harness) -> None:
    """A gap: the runner goes back to the item the hub asks for."""

    async def body() -> None:
        async with harness.env() as env:
            await ready(env)
            await env.sync.pusher.drain()
            del env.hub.stored[3]  # the hub was restored from a backup
            await env.enqueue("metrics", METRICS)
            env.hub.queues = 2
            assert (await env.sync.pusher.push_once()).more
            await env.sync.pusher.drain()
            assert sorted(env.hub.stored) == [1, 2, 3, 4]
            assert await acked(env) == 4

    run(body)


def test_the_steps_of_a_start_ahead_are_asked_for_as_well(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            sid = uuid()
            await behind(env, sid, items=3)
            env.sync.take(ANSWERS | {"starts_ahead": True})
            env.hub.queues = 2
            async with env.sync.pusher.lock:  # the queue's own push is not on the way
                assert await env.sync.pusher.confirmations.outcome(sid) == CONFIRMED
            assert len(sent_ahead(env)) == 1
            assert len(asks(env)) == 2
            assert env.hub.last == 0

    run(body)


@pytest.mark.parametrize("older", [False, True])
def test_a_combined_item_keeps_its_rule_beside_the_field(harness: Harness, older: bool) -> None:
    """`needs` goes with `later`. A hub gone back to one that knows neither refuses the push twice, first for `later`
    and then for the item, which is divided only after the second."""

    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            env.sync.take(ANSWERS)
            sent = combined_runtime(session_id=uuid())
            await env.enqueue("runtime", sent)
            env.hub.queues = 1
            env.hub.knows_later = env.hub.takes_ticks = not older
            await env.sync.pusher.drain()
            fields = [set(push) - {"items"} for push in posts(env)]
            assert fields[:2] == ([{"needs", "later"}, {"needs"}] if older else [{"needs", "later"}])
            assert ("ticks" in env.hub.items()[0]["body"]) is not older
            assert ("runtime_divided" in env.log()) is older

    run(body)
