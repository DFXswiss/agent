"""U-RUN-inbox ahead: what a session waits for never waits behind the events of other sessions (2026-12-26: a device
stood 38,000 events behind its workgroup, and every prompt of a person reached its session about 20 minutes late).

The pull asks only for the kinds a consumer reads and passes everything else in one step; what is named - a routed
prompt, the request of a child placed here, an operation's result - is fetched by its own key also above the cursor and
while a pull runs."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.inbox import pull
from agent_runner.inbox.pull import FETCHES, FetchFailed
from agent_runner.operations import results

from ..reconcile.rig import Env, OrgSpec, Rig, World, pid, prompt, seal
from .test_begin import KINDS, SETTINGS, begun, history
from .test_pull import Recorder, cursors, ready, rejections

FOREIGN = 40_000
TASK = pid("task/ahead")


def foreign(world: World, wg: str, first: int, count: int) -> int:
    """`count` events of a kind no device reads from `first` on; the next free position. The hub double never sends
    them to a pull that names its kinds: one that asked for them would fail the contract check of its answer."""
    world.events.setdefault(wg, []).extend(
        (seq, {"header": {"kind": "session.tool"}}) for seq in range(first, first + count)
    )
    return first + count


def pulls(env: Env) -> list[str]:
    return env.hub.targets("/v1/device/pull")


def mine(spec: OrgSpec, label: str) -> dict[str, Any]:
    return seal(spec, "alice", "prompt", label=label, task=TASK)


def test_a_prompt_behind_tens_of_thousands_of_foreign_events_comes_with_the_first_page(rig: Rig) -> None:
    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox, recorder = await begun(env)
            at = foreign(world, wg, head + 1, FOREIGN)
            world.add_event(wg, at, prompt(spec, label="wanted"))
            last = foreign(world, wg, at + 1, FOREIGN) - 1
            asked, sent = len(pulls(env)), env.hub.pulled_events
            assert await inbox.pull_all() == 1
            assert recorder.seen[-1].scope_seq == at
            # one request, one event, and the cursor stands at the scope's present position
            assert (len(pulls(env)) - asked, env.hub.pulled_events - sent) == (1, 1)
            assert (await cursors(env))[wg] == last
            assert inbox.drained[wg] == inbox.started
            # nothing but foreign events: no event is sent, and the cursor moves with them
            foreign(world, wg, last + 1, FOREIGN)
            assert await inbox.pull_all() == 0
            assert env.hub.pulled_events - sent == 1
            assert (await cursors(env))[wg] == last + FOREIGN
            assert await rejections(env) == []

    asyncio.run(body())


def test_the_cursor_of_a_blocked_or_unfinished_scope_is_never_set_to_the_head(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox, recorder = await begun(env)
            for seq in (head + 1, head + 2):
                world.add_event(wg, seq, prompt(spec, label=f"p{seq}"))
            foreign(world, wg, head + 3, 10)
            # pages left at the end of the pull: the cursor stands behind the last event handled
            world.pull_page = 1
            monkeypatch.setattr(pull, "MAX_ROUNDS", 1)
            assert await inbox.pull_all() == 1
            assert (await cursors(env))[wg] == head + 1
            # a consumer that fails: the scope stays where it is
            monkeypatch.setattr(pull, "MAX_ROUNDS", 10)
            recorder.fail = 1
            assert await inbox.pull_all() == 0
            assert (await cursors(env))[wg] == head + 1
            assert await inbox.pull_all() == 1
            assert (await cursors(env))[wg] == head + 12

    asyncio.run(body())


def test_a_scope_whose_org_stops_during_the_pull_keeps_its_cursor(rig: Rig) -> None:
    """An event of one scope stops the organization, so what the page brought of the other scope is left unread: neither
    cursor passes it, and it comes once the stop is over."""

    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        first, second = sorted([wg, spec.org])  # the order of the page
        async with rig.env(world) as env:
            recorder = Recorder(KINDS | {"org.profile"})
            inbox = await ready(env, recorder)
            await inbox.pull_all()
            before = await cursors(env)
            assert before == {wg: head, spec.org: 1}

            def event(scope_id: str, label: str, **extra: Any) -> dict[str, Any]:
                if scope_id == wg:
                    return prompt(spec, label=label, **extra)
                return seal(spec, "alice", "org.profile", scope="org", label=label, body={"name": "n"}, **extra)

            world.add_event(first, before[first] + 1, event(first, "stops", lh=99))
            world.add_event(second, before[second] + 1, event(second, "unread"))
            handled = len(recorder.seen)
            assert await inbox.pull_all() == 0
            book = env.context.org_book
            assert book.stopped == {spec.org: "log_fork"}
            assert await cursors(env) == before
            assert (len(recorder.seen), inbox.drained.get(second) == inbox.started) == (handled, False)
            # the stop is over (the event that caused it is gone): the event left unread is handed over
            book.stopped.clear()
            world.events[first].pop()
            assert await inbox.pull_all() == 1
            assert (recorder.seen[-1].scope_id, recorder.seen[-1].scope_seq) == (second, before[second] + 1)

    asyncio.run(body())


def test_a_scope_that_has_not_begun_is_left_to_its_begin(rig: Rig) -> None:
    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        async with rig.env(world) as env:
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            asked = len(pulls(env))
            assert await inbox.fetch(wg, ("prompt",), upto=head, ahead=True) == 0
            assert (len(pulls(env)), recorder.seen) == (asked, [])  # none of the scope's history
            await inbox.pull_all()
            assert (await cursors(env))[wg] == head
            assert await inbox.fetch(wg, ("prompt",), after=head - 1, upto=head, ahead=True) == 1

    asyncio.run(body())


def test_a_named_event_above_the_cursor_is_fetched_while_a_pull_runs(rig: Rig) -> None:
    """The prompts of one task behind a backlog of consumed events, the inbox's lock held by a pull that runs: they
    come in their order, after the setting that may restrict them, and nothing else is read. The cursor stays, and the
    pull later passes all of them without a second check or hand-over."""

    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox, recorder = await begun(env)
            backlog = 60
            for seq in range(head + 1, head + 1 + backlog):
                world.add_event(wg, seq, prompt(spec, label=f"other{seq}"))
            at = head + 1 + backlog
            world.add_event(wg, at, mine(spec, "one"))
            world.add_event(wg, at + 1, seal(spec, "alice", "settings.workgroup", label="s3", body=SETTINGS))
            world.add_event(wg, at + 2, mine(spec, "two"))
            world.add_event(wg, at + 3, mine(spec, "later"))
            handled, sent = len(recorder.seen), env.hub.pulled_events
            async with inbox.lock:  # a pull that runs
                fetch = inbox.fetch(wg, ("prompt",), task=TASK, after=head, upto=at + 2, ahead=True)
                assert await asyncio.wait_for(fetch, 30) == 2
                assert [e.scope_seq for e in recorder.seen[handled:]] == [at + 1, at, at + 2]
                again = inbox.fetch(wg, ("prompt",), task=TASK, after=head, upto=at + 2, ahead=True)
                assert await asyncio.wait_for(again, 30) == 0
            assert env.hub.pulled_events - sent <= 8  # the setting and the task's prompts, twice: none of the backlog
            assert (await cursors(env))[wg] == head
            assert await inbox.pull_all() == backlog + 4
            assert [e.scope_seq for e in recorder.seen].count(at) == 1
            assert [e.scope_seq for e in recorder.seen].count(at + 1) == 1
            assert recorder.seen[-1].scope_seq == at + 3
            assert (await cursors(env))[wg] == at + 3
            assert await rejections(env) == []
            # handed over by the pull: nothing to ask any more
            asked = len(pulls(env))
            assert await inbox.fetch(wg, ("prompt",), task=TASK, after=head, upto=at + 2, ahead=True) == 0
            assert len(pulls(env)) == asked

    asyncio.run(body())


def test_a_fetch_by_ref_passes_what_the_pull_handed_over(rig: Rig) -> None:
    """Without a ceiling a fetch looks below the position the scope was begun at and above the cursor; an event between
    the two was handed over by the pull, also when this daemon does not remember it (a restart)."""

    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        wanted = uuid7()

        def named(label: str) -> dict[str, Any]:
            return seal(spec, "alice", "task.worklog", label=label, task=TASK, ref=wanted)

        world.events[wg][2] = (3, named("below"))
        async with rig.env(world) as env:
            recorder = Recorder(KINDS | {"task.worklog"})
            inbox = await ready(env, recorder)
            await inbox.pull_all()
            world.add_event(wg, head + 1, named("between"))
            await inbox.pull_all()
            inbox.seen.clear()
            world.add_event(wg, head + 2, named("above"))
            handled = len(recorder.seen)
            assert await inbox.fetch(wg, ("task.worklog",), ref=wanted, ahead=True) == 2
            assert [e.scope_seq for e in recorder.seen[handled:]] == [3, head + 2]

    asyncio.run(body())


def test_an_event_at_another_place_than_the_fetched_one_is_a_replay(rig: Rig) -> None:
    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox, recorder = await begun(env)
            sealed = mine(spec, "one")
            world.add_event(wg, head + 1, sealed)
            assert await inbox.fetch(wg, ("prompt",), task=TASK, after=head, upto=head + 1, ahead=True) == 1
            world.add_event(wg, head + 2, sealed)
            # an event a fetch refused is passed by the pull and audited once
            forged = {**mine(spec, "forged"), "sig": sealed["sig"]}
            world.add_event(wg, head + 3, forged)
            fetch = inbox.fetch(wg, ("prompt",), after=head + 2, upto=head + 3, limit=1, ahead=True)
            assert await fetch == 1
            handled = len(recorder.seen)
            assert await inbox.pull_all() == 3
            assert len(recorder.seen) == handled
            refused = [(f"{wg}:{head + 3}", "signature_invalid"), (f"{wg}:{head + 2}", "event_conflict")]
            assert await rejections(env) == refused

    asyncio.run(body())


def test_the_fetches_that_run_at_once_are_bounded_and_the_rest_waits(rig: Rig) -> None:
    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        async with rig.env(world) as env:
            recorder = Recorder(frozenset({"prompt"}))
            inbox = await ready(env, recorder)
            await inbox.pull_all()
            world.add_event(wg, head + 1, mine(spec, "one"))
            for _ in range(FETCHES):
                await inbox.fetching.acquire()
            fetch = asyncio.ensure_future(inbox.fetch(wg, ("prompt",), task=TASK, after=head, ahead=True))
            await asyncio.sleep(0.2)
            assert not fetch.done()
            inbox.fetching.release()
            assert await asyncio.wait_for(fetch, 30) == 1
            with pytest.raises(FetchFailed, match="scope_not_pulled"):
                await inbox.fetch(pid("a/wg/one"), ("prompt",), ahead=True)

    asyncio.run(body())


def test_a_result_the_pull_has_not_reached_is_asked_for_by_name(rig: Rig) -> None:
    async def body() -> None:
        world, spec, head = history(3)
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox, _recorder = await begun(env)
            foreign(world, wg, head + 1, 100)
            operation = uuid7()
            async with inbox.lock:
                await asyncio.wait_for(results.fetch_named(env.context, env.pool, wg, {operation: None}), 30)
            asked = f"/v1/device/pull?cursor={wg}:0&kinds=operation.result&limit=200&ref={operation}"
            assert pulls(env)[-1] == asked
            assert "result_fetch_failed" not in env.log()

    assert "settings.workgroup" in KINDS
    asyncio.run(body())
