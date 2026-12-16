"""U-RUN-inbox begin: a device that gets a workgroup scope for the first time begins it at its present position and
loads no history (ADR-538 section 6a); what lies below the position is fetched only as something names it."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.inbox.pull import BEGIN_KINDS, FetchFailed, Inbox

from ..reconcile.rig import Env, OrgSpec, Rig, World, pid, prompt, seal, standard_world
from .test_pull import Recorder, cursors, ready, rejections

KINDS = frozenset({"prompt", "settings.workgroup", "task.meta"})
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
            begin = [t for t in env.hub.targets("/v1/device/pull") if "heads=true" in t]
            assert begin == [
                f"/v1/device/pull?cursor={wg}:0&kinds={','.join(sorted(BEGIN_KINDS))}&heads=true&limit=200"
            ]
            assert f"runner.inbox begun scope={wg} at={head} state_events=3" in env.log()
            assert await rejections(env) == []
            # a new event after the position comes through the pull as before
            world.add_event(wg, head + 1, prompt(spec, label="new"))
            assert await inbox.pull_all() == 1
            assert recorder.seen[-1].scope_seq == head + 1
            return int(env.hub.pulled_events)

    async def body() -> None:
        # three state events, the org scope's profile and the new prompt - whatever the length of the history
        assert await pulled(20, "a") == await pulled(600, "b") == 5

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
    """A begin the hub does not answer leaves the scope without cursor (it waits like a blocked scope, the other scopes
    are pulled); the next pull begins it - never from the start of its history."""

    async def body() -> None:
        world, spec, head = history(30)
        wg = spec.default_wg
        async with rig.env(world) as env:
            recorder = Recorder(KINDS)
            inbox = await ready(env, recorder)
            original = env.hub.route
            failing = [True]

            def flaky(method: str, target: str, body: Any) -> Any:
                if failing[0] and "heads=true" in target:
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
            assert await cursors(env) == {spec.default_wg: head, spec.org: 1}
            assert f"runner.inbox begun scope={spec.default_wg} at=0 state_events=0" in env.log()

    asyncio.run(body())


def test_a_hub_that_names_no_positions_fails_the_begin_visibly(rig: Rig) -> None:
    """An answer without `heads` (an older hub) is no path of the device's own (rule E-76): the begin fails, said in
    the log, the scope keeps no cursor and takes no event, and the other scopes are pulled."""

    async def body() -> None:
        world, spec, _head = history(3)
        world.heads = None
        async with rig.env(world) as env:
            _inbox, recorder = await begun(env)
            assert recorder.seen == []
            assert await cursors(env) == {spec.org: 1}
            assert await start_rows(env) == {}
            assert f"runner.inbox begin_failed scope={spec.default_wg}" in env.log()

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
            assert not [t for t in env.hub.targets("/v1/device/pull") if "heads=true" in t]
            assert await start_rows(env) == {}

    asyncio.run(body())
