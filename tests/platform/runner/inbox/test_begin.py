"""U-RUN-inbox begin: a device that gets a workgroup scope for the first time begins it at its present position and
loads no history (ADR-538 section 6a); what lies below the position is fetched only as something names it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import pytest

from agent_runner.inbox import pull
from agent_runner.inbox.dispatch import Consumer
from agent_runner.inbox.pull import BEGIN_KINDS, FetchFailed, Inbox, parse_heads
from agent_runner.operations import results
from agent_runner.queries import refetch
from agent_runner.reconcile import wire

from ..reconcile.rig import CERT_SEQ, DEVICE, Env, OrgSpec, Rig, World, pid, prompt, seal, standard_world, wrap_for
from .test_pull import Recorder, cursors, ready, rejections

KINDS = frozenset({"prompt", "settings.workgroup", "task.meta"})
BEGIN = f"&kinds={','.join(BEGIN_KINDS)}&heads=true"
"""What a begin asks the hub with; the pull names the kinds of the consumers."""
SETTINGS = {"repositories": ["example-org/example-repo"], "protected_branches": [], "pr_draft_default": True}


def history(length: int, label: str = "a") -> tuple[World, OrgSpec, int]:
    """A workgroup scope with `length` prompts in the current epoch between a setting and a task title, a newer setting
    and a last prompt at the present position; the org scope with a profile. Returns the world, the org and the
    scope's present position. `label` names the org: worlds of different labels share no scope in one store."""
    world = standard_world(label)
    world.heads = True
    spec = next(iter(world.orgs.values()))
    wg = spec.default_wg
    world.add_event(wg, 1, seal(spec, "alice", "settings.workgroup", label="s1", body={**SETTINGS, "repositories": []}))
    world.add_event(wg, 2, seal(spec, "alice", "task.meta", label="t1", task=pid("task/t1"), body={"title": "T"}))
    for seq in range(3, length + 3):
        world.add_event(wg, seq, prompt(spec, label=f"old{seq}"))
    world.add_event(wg, length + 3, seal(spec, "alice", "settings.workgroup", label="s2", body=SETTINGS))
    world.add_event(wg, length + 4, prompt(spec, label="last"))
    world.add_event(spec.org, 1, seal(spec, "alice", "org.profile", scope="org", label="o1", body={"name": "n"}))
    return world, spec, length + 4


async def begun(env: Env) -> tuple[Inbox, Recorder]:
    recorder = Recorder(KINDS)
    inbox = await ready(env, recorder)
    await inbox.pull_all()
    return inbox, recorder


def fail_begins(env: Env) -> Callable[[], None]:
    """The hub answers every begin with 503 until the returned function is called."""
    original = env.hub.route

    def unavailable(method: str, target: str, body: Any) -> Any:
        if BEGIN in target:
            return 503, {"error": "unavailable"}
        return original(method, target, body)

    env.hub.route = unavailable  # type: ignore[method-assign]

    def restore() -> None:
        env.hub.route = original  # type: ignore[method-assign]

    return restore


async def start_rows(env: Env) -> dict[str, int]:
    return {str(s): int(q) for s, q in await env.rows("SELECT scope_id::text, start_seq FROM runner.inbox_start")}


def test_a_new_device_begins_a_long_scope_at_its_present_position_without_its_history(rig: Rig) -> None:
    """The proof of ADR-538 section 6a: a scope with a long history in the current epoch; the device loads only the
    latest state kinds up to the present position, sets its cursor there, and the number of events it pulls does not
    grow with the length of the history."""

    async def pulled(length: int, label: str) -> int:
        world, spec, head = history(length, label)  # a world of its own: the store keeps the other's cursors
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox, recorder = await begun(env)
            assert [(e.scope_seq, e.kind) for e in recorder.seen] == [
                (1, "settings.workgroup"),
                (2, "task.meta"),
                (length + 3, "settings.workgroup"),
            ]  # no prompt of the history
            own = (wg, spec.org)  # the store keeps the scopes of the other world
            assert {s: q for s, q in (await cursors(env)).items() if s in own} == {wg: head, spec.org: 1}
            # the org scope is pulled from its start
            assert {s: q for s, q in (await start_rows(env)).items() if s in own} == {wg: head}
            assert wg in inbox.drained
            begin = [t for t in env.hub.targets("/v1/device/pull") if BEGIN in t]
            assert begin == [f"/v1/device/pull?cursor={wg}:0&kinds={','.join(BEGIN_KINDS)}&heads=true&limit=200"]
            assert f"runner.inbox begun scope={wg} at={head} state_events=3" in env.log()
            assert await rejections(env) == []
            # a new event after the position comes through the pull as before
            world.add_event(wg, head + 1, prompt(spec, label="new"))
            assert await inbox.pull_all() == 1
            assert recorder.seen[-1].scope_seq == head + 1
            return int(env.hub.pulled_events)

    async def body() -> None:
        # three state events and the new prompt - whatever the length of the history (the org scope's profile has no
        # consumer here and is not sent)
        assert await pulled(20, "a") == await pulled(600, "b") == 4

    asyncio.run(body())


def test_a_named_event_below_the_position_is_fetched_exactly_and_once(rig: Rig) -> None:
    """A prompt routed to a session that was written before the begin is fetched as exactly that event, with the
    inbox's checks and consumers and without moving the cursor; a second fetch of it asks the hub but hands nothing on
    and refuses nothing (no replay refusal); a scope pulled from its start asks nothing."""

    async def body() -> None:
        world, spec, head = history(50)
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox, recorder = await begun(env)
            before = env.hub.pulled_events
            assert await inbox.fetch(wg, ("prompt",), after=9, upto=10, limit=1) == 1
            assert [(e.scope_seq, e.event_id) for e in recorder.seen[3:]] == [(10, pid("event/a/old10"))]
            assert env.hub.pulled_events == before + 1
            assert env.hub.targets("/v1/device/pull")[-1] == f"/v1/device/pull?cursor={wg}:9&kinds=prompt&limit=1"
            assert await inbox.fetch(wg, ("prompt",), after=9, upto=10, limit=1) == 0
            assert len(recorder.seen) == 4
            assert await rejections(env) == []
            assert await cursors(env) == {wg: head, spec.org: 1}
            # above the position the pull hands it over: nothing to fetch, no request
            requests = len(env.hub.targets("/v1/device/pull"))
            assert await inbox.fetch(wg, ("prompt",), after=head) == 0
            assert await inbox.fetch(spec.org, ("org.profile",)) == 0  # pulled from its start
            assert len(env.hub.targets("/v1/device/pull")) == requests

    asyncio.run(body())


def test_a_fetch_that_cannot_be_done_fails_loudly(rig: Rig) -> None:
    """If a needed read fails, the start that needed it fails: `FetchFailed`, never an empty answer."""

    async def body() -> None:
        world, spec, _head = history(5)
        async with rig.env(world) as env:
            inbox, _recorder = await begun(env)
            original = env.hub.route

            def down(method: str, target: str, body: Any) -> Any:
                if target.startswith("/v1/device/pull"):
                    return 503, {"error": "unavailable"}
                return original(method, target, body)

            env.hub.route = down  # type: ignore[method-assign]
            with pytest.raises(FetchFailed):
                await inbox.fetch(spec.default_wg, ("prompt",), after=3, upto=4, limit=1)

    asyncio.run(body())


def test_a_begin_that_fails_moves_nothing_and_is_tried_again(rig: Rig) -> None:
    """A begin whose first request the hub does not answer leaves the scope without cursor (it waits like a blocked
    scope, the other scopes are pulled); the next pull begins it - never from the start of its history."""

    async def body() -> None:
        world, spec, head = history(30)
        wg = spec.default_wg
        async with rig.env(world) as env:
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            original = env.hub.route
            failing = [True]

            def flaky(method: str, target: str, body: Any) -> Any:
                if failing[0] and BEGIN in target:
                    return 503, {"error": "unavailable"}
                return original(method, target, body)

            env.hub.route = flaky  # type: ignore[method-assign]
            await inbox.pull_all()
            assert await cursors(env) == {spec.org: 1}
            assert f"runner.inbox begin_failed scope={wg}" in env.log()
            assert recorder.seen == []
            failing[0] = False
            await inbox.pull_all()
            assert await cursors(env) == {wg: head, spec.org: 1}
            assert [e.kind for e in recorder.seen] == ["settings.workgroup", "task.meta", "settings.workgroup"]

    asyncio.run(body())


def test_a_hub_that_names_position_0_has_the_scope_pulled_from_its_start(rig: Rig) -> None:
    """The position is the hub's: at 0 the scope is pulled from its start as before, with no start row."""

    async def body() -> None:
        world, spec, head = history(3)
        world.heads = False
        async with rig.env(world) as env:
            _inbox, recorder = await begun(env)
            assert len(recorder.seen) == head
            assert await start_rows(env) == {}
            assert await cursors(env) == {spec.default_wg: head}
            assert f"runner.inbox begun scope={spec.default_wg} at=0 state_events=0" in env.log()

    asyncio.run(body())


def test_a_hub_that_names_no_positions_fails_the_begin_visibly(rig: Rig) -> None:
    """An answer without `heads` (an older hub) is no path of the device's own (rule E-76): the begin fails, said in
    the log, the scope keeps no cursor and takes no event, and the pull of the other scopes raises as well."""

    async def body() -> None:
        world, spec, _head = history(3)
        world.heads = None
        async with rig.env(world) as env:
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            with pytest.raises(wire.ResponseInvalid):
                await inbox.pull_all()
            assert recorder.seen == []
            assert await cursors(env) == {}
            assert await start_rows(env) == {}
            assert f"runner.inbox begin_failed scope={spec.default_wg}" in env.log()

    asyncio.run(body())


def test_heads_without_the_scope_are_out_of_contract() -> None:
    with pytest.raises(wire.ResponseInvalid):
        parse_heads({"events": [], "more": False, "heads": {}}, pid("a/wg/one"))
    with pytest.raises(wire.ResponseInvalid):
        parse_heads({"events": [], "more": False}, pid("a/wg/one"))
    assert parse_heads({"heads": {pid("a/wg/one"): 7}}, pid("a/wg/one")) == 7


def stray_and_repeat(env: Env, scope_id: str) -> None:
    """The hub double's pull answers carry an event of another scope and a repeat of the cursor's event first: both
    are left out."""
    original = env.hub.route

    def route(method: str, target: str, body: Any) -> Any:
        found: tuple[Any, ...] = tuple(original(method, target, body))
        status, answer, rest = found[0], found[1], found[2:]
        cursor = f"cursor={scope_id}:"
        own = [e for e in answer.get("events", []) if e["scope_id"] == scope_id] if status == 200 else []
        if target.startswith("/v1/device/pull") and cursor in target and own:
            first = own[0]
            added = [{**first, "scope_id": pid("a/wg/one")}]
            position = int(target.split(cursor)[1].split("&", maxsplit=1)[0])
            if position > 0:
                added.append({**first, "scope_seq": position})
            answer = {**answer, "events": [*added, *answer["events"]]}
        return (status, answer, *rest)

    env.hub.route = route  # type: ignore[method-assign]


def test_a_begin_reads_the_state_kinds_page_by_page(rig: Rig) -> None:
    """The begin follows `more` up to the position, one page after the other, and leaves out what was not asked."""

    async def body() -> None:
        world, spec, head = history(10)
        world.pull_page = 1
        wg = spec.default_wg
        async with rig.env(world) as env:
            stray_and_repeat(env, wg)
            _inbox, recorder = await begun(env)
            assert [(e.scope_seq, e.kind) for e in recorder.seen] == [
                (1, "settings.workgroup"),
                (2, "task.meta"),
                (13, "settings.workgroup"),
            ]
            assert len([t for t in env.hub.targets("/v1/device/pull") if BEGIN in t]) == 3
            assert (await cursors(env))[wg] == head
            assert await rejections(env) == []

    asyncio.run(body())


def titles(count: int) -> tuple[World, OrgSpec]:
    """A workgroup scope of `count` state events (task titles) at the positions 1 to `count`, one a page."""
    world = standard_world("a")
    world.heads, world.pull_page = True, 1
    spec = next(iter(world.orgs.values()))
    for seq in range(1, count + 1):
        world.add_event(spec.default_wg, seq, title(spec, seq))
    return world, spec


def title(spec: OrgSpec, seq: int) -> dict[str, Any]:
    return seal(spec, "alice", "task.meta", label=f"t{seq}", task=pid(f"task/t{seq}"), body={"title": f"T{seq}"})


async def begin_rows(env: Env) -> dict[str, int]:
    return {str(s): int(q) for s, q in await env.rows("SELECT scope_id::text, scope_seq FROM runner.inbox_begin")}


def asked(env: Env, scope_id: str) -> list[int]:
    """The positions the begin of the scope asked the hub from."""
    found = [t for t in env.hub.targets("/v1/device/pull") if BEGIN in t and f"cursor={scope_id}:" in t]
    return [int(t.split(f"cursor={scope_id}:")[1].split("&", maxsplit=1)[0]) for t in found]


def test_a_begin_longer_than_one_pull_goes_on_with_the_next_one(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A scope of more pages than `MAX_ROUNDS`, several times over: each pull goes on behind the last event handled and
    wakes the next one at once; that is no failure. Until the begin ends the scope has no cursor, is never pulled from 0
    and is not drained, while the other scopes are pulled. A prompt that comes meanwhile lies below the position the
    begin ends at, a state event that comes meanwhile is taken; every state event is handed over once."""

    async def body() -> None:
        world, spec = titles(7)
        wg = spec.default_wg
        world.add_event(spec.org, 1, seal(spec, "alice", "org.profile", scope="org", label="o1", body={"name": "n"}))
        async with rig.env(world) as env:
            monkeypatch.setattr(pull, "MAX_ROUNDS", 3)
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            for handled, position in ((3, 3), (3, 6)):  # the org scope's profile has no consumer: only its cursor moves
                inbox.trigger.clear()
                assert await inbox.pull_all() == handled
                assert inbox.trigger.is_set()
                assert await begin_rows(env) == {wg: position}
                assert await cursors(env) == {spec.org: 1}
                assert await start_rows(env) == {}
                assert wg not in inbox.drained
                assert (inbox.failing, inbox.next_wait) == (False, pull.PERIOD_S)
            world.add_event(wg, 8, prompt(spec, label="meanwhile"))
            world.add_event(wg, 9, title(spec, 9))
            inbox.trigger.clear()
            await inbox.pull_all()
            assert not inbox.trigger.is_set()
            assert [e.scope_seq for e in recorder.seen if e.scope_id == wg] == [1, 2, 3, 4, 5, 6, 7, 9]
            assert await cursors(env) == {wg: 9, spec.org: 1}
            assert await start_rows(env) == {wg: 9}
            assert await begin_rows(env) == {}
            assert asked(env, wg) == [0, 1, 2, 3, 4, 5, 6, 7]  # no page twice
            assert "begin_failed" not in env.log()
            assert f"runner.inbox begin_goes_on scope={wg} seq=3 head=7 state_events=3" in env.log()
            world.add_event(wg, 10, prompt(spec, label="after"))
            assert await inbox.pull_all() == 1  # what follows comes through the pull, once
            assert recorder.seen[-1].scope_seq == 10

    asyncio.run(body())


@pytest.mark.parametrize("cause", ["hub", "consumer", "cancelled"])
def test_an_interrupted_begin_goes_on_where_it_stopped_also_after_a_restart(rig: Rig, cause: str) -> None:
    """The hub fails, a consumer fails or a caller's time limit cuts the pull off in the middle of a begin: what was
    handled is kept with its events, and an inbox that remembers nothing (a restarted daemon) goes on behind it. The
    event that failed is handed over again, no other one twice, and none is lost."""

    async def body() -> None:
        world, spec = titles(6)
        wg = spec.default_wg
        async with rig.env(world) as env:
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            original, handle = env.hub.route, recorder.handle

            def route(method: str, target: str, body: Any) -> Any:
                if f"cursor={wg}:3&" in target:
                    if cause == "hub":
                        return 503, {"error": "unavailable"}
                    pulling.cancel()
                return original(method, target, body)

            async def failing(context: Any, conn: Any, event: Any) -> None:
                await handle(context, conn, event)
                if event.scope_seq == 4:
                    recorder.seen.pop()
                    raise RuntimeError("consumer down")

            if cause == "consumer":
                inbox.consumers = [Consumer("test.failing", KINDS, failing)]
            else:
                env.hub.route = route  # type: ignore[method-assign]
            pulling = asyncio.ensure_future(inbox.pull_all())
            if cause == "cancelled":
                with pytest.raises(asyncio.CancelledError):
                    await pulling
            else:
                await pulling
                assert f"runner.inbox begin_failed scope={wg}" in env.log()
            assert [e.scope_seq for e in recorder.seen] == [1, 2, 3]
            assert await begin_rows(env) == {wg: 3}
            assert wg not in await cursors(env)
            env.hub.route = original  # type: ignore[method-assign]
            before = len(asked(env, wg))
            restarted = Inbox(env.context, [recorder.consumer])
            await restarted.pull_all()
            assert asked(env, wg)[before:] == [3, 4, 5]
            assert [e.scope_seq for e in recorder.seen] == [1, 2, 3, 4, 5, 6]
            assert (await cursors(env))[wg] == 6
            assert await begin_rows(env) == {}
            assert await rejections(env) == []

    asyncio.run(body())


def test_a_begin_passes_an_event_it_handled_or_refused_and_keeps_its_position(rig: Rig) -> None:
    """A state event stored twice, and one whose signature is wrong: the begin passes both, keeps the position behind
    them and audits the refused one once."""

    async def body() -> None:
        world, spec = titles(3)
        wg = spec.default_wg
        first, second, third = (sealed for _seq, sealed in world.events[wg])
        world.events[wg] = [(1, first), (2, {**second, "sig": third["sig"]}), (3, first)]
        world.add_event(wg, 4, third)
        async with rig.env(world) as env:
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            original = env.hub.route

            def route(method: str, target: str, body: Any) -> Any:
                if f"cursor={wg}:3&" in target:
                    return 503, {"error": "unavailable"}
                return original(method, target, body)

            env.hub.route = route  # type: ignore[method-assign]
            await inbox.pull_all()
            assert await begin_rows(env) == {wg: 3}
            env.hub.route = original  # type: ignore[method-assign]
            await inbox.pull_all()
            assert [e.scope_seq for e in recorder.seen] == [1, 4]
            assert await rejections(env) == [(f"{wg}:2", "signature_invalid")]
            assert (await cursors(env))[wg] == 4

    asyncio.run(body())


def test_more_without_a_new_event_is_no_end(rig: Rig) -> None:
    """An answer with `more` that brings no new event of the scope is out of contract: the begin fails and moves
    nothing (the state events below the position are never skipped), and a fetch raises `FetchFailed`."""

    async def body() -> None:
        world, spec, head = history(5)
        wg = spec.default_wg
        async with rig.env(world) as env:
            original = env.hub.route
            stalled = [True]

            def route(method: str, target: str, body: Any) -> Any:
                if stalled[0] and target.startswith(f"/v1/device/pull?cursor={wg}:"):
                    heads = {"heads": {wg: head}} if "heads=true" in target else {}
                    return 200, {"events": [], "more": True, **heads}
                return original(method, target, body)

            env.hub.route = route  # type: ignore[method-assign]
            inbox, recorder = await begun(env)
            assert recorder.seen == []
            assert await cursors(env) == {spec.org: 1}
            assert await start_rows(env) == {}
            assert f"runner.inbox begin_failed scope={wg} error=BeginUnfinished" in env.log()
            stalled[0] = False
            await inbox.pull_all()
            assert await cursors(env) == {wg: head, spec.org: 1}
            stalled[0] = True
            with pytest.raises(FetchFailed, match="no_progress"):
                await inbox.fetch(wg, ("prompt",), after=3, upto=4, limit=1)

    asyncio.run(body())


def test_a_refused_event_fetched_again_is_audited_once(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """An event below the position that fails its checks is refused and audited by the first fetch that names it; a
    later fetch of it hands nothing on and audits nothing again. The memory of refused positions is bounded like the
    memory of handled events (`MAX_SEEN`)."""

    async def body() -> None:
        world, spec, _head = history(5)
        wg = spec.default_wg
        donor = next(sealed for seq, sealed in world.events[wg] if seq == 3)
        for forged_seq in (4, 5):
            forged = next(i for i, (seq, _sealed) in enumerate(world.events[wg]) if seq == forged_seq)
            world.events[wg][forged] = (forged_seq, {**world.events[wg][forged][1], "sig": donor["sig"]})
        async with rig.env(world) as env:
            inbox, recorder = await begun(env)
            assert await inbox.fetch(wg, ("prompt",), after=3, upto=4, limit=1) == 1
            assert await inbox.fetch(wg, ("prompt",), after=3, upto=4, limit=1) == 0
            assert await rejections(env) == [(f"{wg}:4", "signature_invalid")]
            assert [e.scope_seq for e in recorder.seen if e.kind == "prompt"] == []
            monkeypatch.setattr(pull, "MAX_SEEN", 1)
            assert await inbox.fetch(wg, ("prompt",), after=4, upto=5, limit=1) == 1  # the memory starts over
            assert inbox.refused == {f"{wg}:5"}

    asyncio.run(body())


def test_a_fetch_follows_its_pages_up_to_the_ceiling(rig: Rig) -> None:
    """A fetch over several pages, with an answer that holds what was not asked and an event beyond the ceiling."""

    async def body() -> None:
        world, spec, _head = history(20)
        world.pull_page = 2
        wg = spec.default_wg
        async with rig.env(world) as env:
            inbox, recorder = await begun(env)
            stray_and_repeat(env, wg)
            assert await inbox.fetch(wg, ("prompt",), after=3, upto=8) == 5
            assert [e.scope_seq for e in recorder.seen[3:]] == [4, 5, 6, 7, 8]
            assert await rejections(env) == []

    asyncio.run(body())


def test_a_fetch_that_cannot_finish_or_find_its_scope_fails(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """No runtime, a scope the book does not pull and a key that waits each raise `FetchFailed`: never a part or nothing
    for the named events. The rounds of a pull (`MAX_ROUNDS`) bound no fetch."""

    async def body() -> None:
        world, spec, _head = history(20)
        wg = spec.default_wg
        spec.log.add("rotate", "alice", scope="wg", scope_id=wg, epoch=2)
        world.add_event(wg, 1000, prompt(spec, label="new epoch", epoch=2))  # the head: the begin stops before it
        async with rig.env(world) as env:
            inbox, _recorder = await begun(env)
            world.add_event(wg, 1001, prompt(spec, label="after"))
            with pytest.raises(FetchFailed, match="key_or_log_waiting"):
                await inbox.fetch(wg, ("prompt",), after=999, upto=1000, limit=1)
            async with env.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.inbox_start (scope_id, start_seq) VALUES (%s, 9)", (pid("a/wg/one"),)
                )
            with pytest.raises(FetchFailed, match="scope_not_pulled"):
                await inbox.fetch(pid("a/wg/one"), ("prompt",))
            world.pull_page = 1
            monkeypatch.setattr(pull, "MAX_ROUNDS", 1)
            assert await inbox.fetch(wg, ("prompt",), after=3, upto=8) == 5  # five pages
            monkeypatch.setattr(pull, "runtime", lambda _context: None)
            with pytest.raises(FetchFailed, match="no_runtime"):
                await inbox.fetch(wg, ("prompt",), after=3, upto=8)

    asyncio.run(body())


def test_a_result_or_a_chat_below_the_position_is_asked_for_by_name(rig: Rig) -> None:
    """`operations.results.fetch_named` says a result it cannot fetch and adds nothing (the readers fail closed);
    `queries.refetch.marked` widens a read of a kind the begin did not load to the start of the begun scope."""

    async def body() -> None:
        world, spec, head = history(5)
        wg = spec.default_wg
        async with rig.env(world) as env:
            await begun(env)
            original = env.hub.route

            def down(method: str, target: str, body: Any) -> Any:
                if target.startswith("/v1/device/pull"):
                    return 503, {"error": "unavailable"}
                return original(method, target, body)

            env.hub.route = down  # type: ignore[method-assign]
            operation = pid("operation/o1")
            await results.fetch_named(env.context, env.pool, wg, {operation: None})
            assert f"runner.operations result_fetch_failed operation_id={operation} error=" in env.log()
            task = pid("task/t1")
            async with env.pool.connection() as conn:
                assert await refetch.marked(conn, wg, task, ("prompt",)) == refetch.Mark(0, head)
                assert await refetch.marked(conn, wg, task, ("task.meta",)) is None  # a begin kind: loaded
                await conn.execute(
                    "INSERT INTO runner.read_refetch (scope_id, task_tag, from_seq, upto_seq, title_seq)"
                    " VALUES (%s, %s, 3, %s, 2)",
                    (wg, refetch.tag(task), head + 5),
                )
                assert await refetch.marked(conn, wg, task, ("prompt",)) == refetch.Mark(0, head + 5, 2, None)

    asyncio.run(body())


def test_a_workgroup_given_during_a_pull_is_begun_by_the_next_pull(rig: Rig) -> None:
    """A workgroup scope the device gets while a pull runs (an org event at a newer `lh` makes the pull's log refresh
    verify its `device_assign`) is left out of that pull's rounds and begun by the next pull at its present position:
    never pulled from 0. That next pull starts at once (ADR-1191: no hint of another kind starts it), and the scope is
    not counted as covered by the pull that met it (`Inbox.pulled`)."""

    async def body() -> None:
        world, spec, _head = history(3)
        world.pull_page = 1
        one = pid("a/wg/one")
        async with rig.env(world) as env:
            recorder = Recorder(KINDS | {"org.profile"})
            inbox = await ready(env, recorder)
            spec.log.add("device_assign", "alice", device=pid(DEVICE), wg=one, platform_seq=CERT_SEQ)
            world.wraps.append(wrap_for("alice", "wg", one, 1))
            lh = len(spec.log.entries) - 1
            for seq in range(2, 6):
                profile = seal(spec, "alice", "org.profile", scope="org", label=f"o{seq}", lh=lh, body={"name": "n"})
                world.add_event(spec.org, seq, profile)
            for seq in range(1, 41):
                world.add_event(one, seq, prompt(spec, label=f"one{seq}", scope_id=one))
            inbox.trigger.clear()
            await inbox.pull_all()
            assert one in env.context.org_book.pull_scopes()
            assert inbox.trigger.is_set()  # the loop starts the next pull at once
            assert one not in inbox.pulled
            assert spec.default_wg in inbox.pulled
            assert one not in await cursors(env)
            assert not [e for e in recorder.seen if e.scope_id == one]
            assert one not in inbox.drained
            await inbox.pull_all()
            assert (await cursors(env))[one] == 40
            assert (await start_rows(env))[one] == 40
            assert not [e for e in recorder.seen if e.scope_id == one]  # none of its history
            assert [
                t for t in env.hub.targets("/v1/device/pull") if f"cursor={one}:0&kinds=" in t and "heads=true" in t
            ]

    asyncio.run(body())


def test_a_workgroup_the_verified_logs_add_wakes_the_inbox_and_is_begun(rig: Rig) -> None:
    """ADR-1191: a reconcile run whose verified logs give the device a workgroup its newest pull did not cover (a new
    `device_assign`) wakes the inbox (`pull.scopes_added`), and the pull that follows begins it at its present position;
    a run that adds nothing wakes nothing."""

    async def body() -> None:
        world, spec, _head = history(3)
        one = pid("a/wg/one")
        async with rig.env(world) as env:
            inbox, _recorder = await begun(env)
            assert one not in env.context.org_book.pull_scopes()
            spec.log.add("device_assign", "alice", device=pid(DEVICE), wg=one, platform_seq=CERT_SEQ)
            # no wrap for it: the begin reads no state event of it, and no stored key may be what wakes the inbox
            for seq in range(1, 4):
                world.add_event(one, seq, prompt(spec, label=f"one{seq}", scope_id=one))
            inbox.trigger.clear()
            run = await env.context.reconcile_engine.run_once()
            assert run is not None
            assert run.halted is None
            assert one in env.context.org_book.pull_scopes()
            assert inbox.trigger.is_set()  # the loop starts the pull at once
            await inbox.pull_all()
            assert (await cursors(env))[one] == 3
            assert (await start_rows(env))[one] == 3
            assert one in inbox.pulled
            inbox.trigger.clear()
            await env.context.reconcile_engine.run_once()
            assert not inbox.trigger.is_set()

    asyncio.run(body())


def test_a_begin_held_for_its_key_starts_no_retry_series_and_a_stored_key_wakes_it(rig: Rig) -> None:
    """ADR-1191: a begin that meets a state event of an epoch whose key the device is entitled to but does not hold
    waits like a held scope of the pull (`_Held`): no `begin_failed`, no retry series (`Inbox.failing`), the loop's wait
    stays `PERIOD_S`; a `begin_failed` said before ends with its line; the reconcile run that stores the key wakes the
    inbox, and the next pull begins the scope."""

    async def body() -> None:
        world = standard_world("a")
        world.heads = True
        spec = next(iter(world.orgs.values()))
        wg = spec.default_wg
        spec.log.add("rotate", "alice", scope="wg", scope_id=wg, epoch=2)
        world.add_event(wg, 1, seal(spec, "alice", "settings.workgroup", label="s2", epoch=2, body=SETTINGS))
        async with rig.env(world) as env:
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            restore = fail_begins(env)
            await inbox.pull_all()  # the begin fails first: `begin_failed`, the retry series starts
            assert env.log().count(f"runner.inbox begin_failed scope={wg}") == 1
            assert inbox.retry.failures == 1
            restore()
            await inbox.pull_all()
            assert wg not in await cursors(env)  # nothing moved
            assert f"runner.inbox key_waiting scope={wg} seq=1 epoch=2" in env.log()
            assert env.log().count(f"runner.inbox begin_failed scope={wg}") == 1  # held is no failure
            assert f"runner.inbox begin_failed_ended scope={wg} repeated=0" in env.log()
            assert not inbox.failing
            assert (inbox.next_wait, inbox.retry.failures) == (pull.PERIOD_S, 0)
            world.wraps.append(wrap_for("alice", "wg", wg, 2))
            inbox.trigger.clear()
            await env.context.reconcile_engine.run_once()
            assert inbox.trigger.is_set()  # `pull.keys_stored`
            await inbox.pull_all()
            assert (await cursors(env))[wg] == 1
            assert [e.kind for e in recorder.seen] == ["settings.workgroup"]

    asyncio.run(body())


def test_a_begin_that_stops_its_org_starts_no_retry_series_and_the_org_acting_again_wakes_it(rig: Rig) -> None:
    """ADR-1191: a begin whose state event names a log head the hub rolls back stops the org (`_Stopped`) and waits like
    a stopped org of the pull: no `begin_failed`, no retry series (`Inbox.failing`), the loop's wait stays `PERIOD_S`;
    a `begin_failed` said before ends with its line; once the org acts again, a reconcile run's `scopes_added` wakes
    the inbox and the next pull begins the scope."""

    async def body() -> None:
        world = standard_world("a")
        world.heads = True
        spec = next(iter(world.orgs.values()))
        wg = spec.default_wg
        world.add_event(wg, 1, seal(spec, "alice", "settings.workgroup", label="ahead", lh=9, body=SETTINGS))
        async with rig.env(world) as env:
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            restore = fail_begins(env)
            await inbox.pull_all()  # the begin fails first: `begin_failed`, the retry series starts
            assert env.log().count(f"runner.inbox begin_failed scope={wg}") == 1
            assert inbox.retry.failures == 1
            restore()
            world.served[spec.org] = spec.log.entries[:2]
            await inbox.pull_all()
            book = env.context.org_book
            assert book.stopped == {spec.org: "log_rollback"}
            assert wg not in await cursors(env)  # nothing moved
            assert env.log().count(f"runner.inbox begin_failed scope={wg}") == 1  # stopped is no failure
            assert f"runner.inbox begin_failed_ended scope={wg} repeated=0" in env.log()
            assert not inbox.failing
            assert (inbox.next_wait, inbox.retry.failures) == (pull.PERIOD_S, 0)
            assert wg not in inbox.pulled
            # the org acts again, its log served whole and its setting at the verified head
            del world.served[spec.org]
            world.events[wg] = []
            world.add_event(wg, 1, seal(spec, "alice", "settings.workgroup", label="s1", body=SETTINGS))
            book.stopped.clear()
            inbox.trigger.clear()
            pull.scopes_added(env.context, book)
            assert inbox.trigger.is_set()
            await inbox.pull_all()
            assert (await cursors(env))[wg] == 1
            assert [e.kind for e in recorder.seen] == ["settings.workgroup"]

    asyncio.run(body())


def test_a_device_in_operation_keeps_its_cursors(rig: Rig) -> None:
    """A scope with a cursor (every scope of a device in operation) is never begun again."""

    async def body() -> None:
        world, spec, head = history(10)
        wg = spec.default_wg
        async with rig.env(world) as env:
            async with env.pool.connection() as conn:
                await conn.execute("INSERT INTO runner.inbox_cursor (scope_id, scope_seq) VALUES (%s, 5)", (wg,))
            _inbox, recorder = await begun(env)
            assert [e.scope_seq for e in recorder.seen] == list(range(6, head + 1))
            assert not [t for t in env.hub.targets("/v1/device/pull") if BEGIN in t]
            assert await start_rows(env) == {}

    asyncio.run(body())
