"""U-RUN-prompts: a device that begins its workgroup scope at the present position (ADR-538 section 6a) loses nothing
made around its join - the prompt written before its first pull, a setting that limits rights, a withdrawal, and the
prompt written after it - and asks the hub for none of the scope's history.

The scene of `test_first_prompt_orders` (E2E-26): the real store, reconcile steps, inbox, session start and delivery
against the hub double, whose pull names the scope's present position (`World.heads`)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.inbox.pull import inbox_for
from agent_runner.operations import settings
from agent_runner.prompts.deliver import Routing

from ..reconcile.rig import Rig, pid, seal
from .kit import run, setup
from .test_first_prompt_orders import TASK2, WG2, scene

HISTORY = 300
LIMITED = {"repositories": ["example-org/example-repo"], "protected_branches": [], "pr_draft_default": True}


def test_a_prompt_a_setting_and_a_withdrawal_made_around_the_join_reach_a_new_device(rig: Rig) -> None:
    async def body(env: Any) -> None:
        env.world.heads = True
        sc = await scene(env)
        spec = sc.spec
        # the workgroup's history before the device is assigned: a setting that limits the repositories, then the
        # prompts of many other tasks in the current epoch
        env.world.add_event(WG2, 1, seal(spec, "alice", "settings.workgroup", scope_id=WG2, label="s", body=LIMITED))
        for seq in range(2, HISTORY + 2):
            other = seal(spec, "alice", "prompt", scope_id=WG2, lh=sc.n, label=f"old{seq}", task=pid(f"task/o{seq}"))
            env.world.add_event(WG2, seq, other)
        # written before the device's first pull: the task's first prompt, and one its author withdraws after the join
        first = sc.prompt(HISTORY + 2, "first")
        withdrawn = sc.prompt(HISTORY + 3, "withdrawn")
        base = sc.state

        def state() -> dict[str, Any]:
            return {**base(), "prompt_queue": {"via_agent": [], "withdrawn": [withdrawn]}}

        env.hub.active_state = state
        sc.assign_with_wrap()
        await sc.reconcile()
        request = await sc.start()
        await sc.rounds()
        assert request["initial_prompt"]["prompt_id"] == first  # fetched as exactly that event
        assert await sc.pk.rows() == {first: "typed", withdrawn: "withdrawn"}  # delivered, not yet accepted
        # written after the begin: the pull brings it
        later = sc.prompt(HISTORY + 4, "later")
        await sc.journal("prompt_accepted", prompt_id=first)
        await sc.journal("idle")
        await sc.rounds()
        assert sc.delivered(request) == [first, later]
        assert withdrawn not in sc.pk.guest.sent()
        # the setting that limits rights is in force
        async with env.pool.connection() as conn:
            found = await settings.load(conn, env.sync.storage_key, WG2)
        assert found.repositories == frozenset({"example-org/example-repo"})
        # none of the history was asked for: the state kinds, the two named prompts and the later prompt
        pulled = [t for t in env.hub.targets("/v1/device/pull") if f"{WG2}:" in t]
        assert not [t for t in pulled if f"cursor={WG2}:0&limit" in t or f"cursor={WG2}:0&cursor" in t]
        assert env.hub.pulled_events < 20
        assert await env.rows("SELECT event_id::text FROM runner.prompt_event WHERE task_id <> %s", TASK2) == []

    run(rig, body)


def test_a_deliverer_without_a_daemon_context_fetches_nothing(rig: Rig) -> None:
    """A deliverer whose environment has no daemon context has no inbox to ask: a routed prompt the device has not
    pulled is not fetched and waits as before (`route_waiting`)."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        sid = await pk.add_session()
        pk.deliverer.env.context = None
        event_id = uuid7()
        await pk.route(sid, 5, event_id)
        said = "\n".join(pk.lines)
        assert f"route_waiting session_id={sid} event_id={event_id}" in said
        assert "route_fetch_failed" not in said
        assert not [t for t in env.hub.targets("/v1/device/pull") if "kinds=prompt&limit=1" in t]
        assert await pk.rows() == {}

    run(rig, body)


def test_a_prompt_fetch_never_waits_for_a_running_pull(rig: Rig) -> None:
    """While an inbox pull holds the inbox, a routed prompt below the position is fetched and routed at once."""

    async def body(env: Any) -> None:
        env.world.heads = True
        sc = await scene(env)
        spec = sc.spec
        for seq in range(1, 50):
            other = seal(spec, "alice", "prompt", scope_id=WG2, lh=sc.n, label=f"old{seq}", task=pid(f"task/o{seq}"))
            env.world.add_event(WG2, seq, other)
        first = sc.prompt(50, "first")
        routing = sc.routed.pop()  # routed only once the session runs
        sc.assign_with_wrap()
        await sc.reconcile()
        request = await sc.start()
        await sc.rounds()
        assert "initial_prompt" not in request
        inbox = inbox_for(env.context)
        assert inbox is not None
        async with inbox.lock:  # a pull that runs
            await asyncio.wait_for(sc.pk.deliverer.route([Routing(**routing)]), 30)
            assert (await sc.pk.rows())[first] == "pending"
        said = "\n".join(sc.pk.lines)
        assert "route_fetch_failed" not in said
        assert "route_waiting" not in said
        sc.routed.append(routing)
        await sc.rounds()
        assert sc.delivered(request) == [first]

    run(rig, body)


FOREIGN = 40_000


@pytest.mark.parametrize("way", ["hint", "device state"])
def test_a_prompt_never_waits_behind_the_events_of_other_sessions(rig: Rig, way: str) -> None:
    """2026-12-26: a device stood 38,000 events behind its workgroup, and a prompt reached its waiting session after 20
    minutes. Here tens of thousands of events of other sessions and the prompts of other tasks lie before the prompt,
    and a pull that never ends holds the inbox: the prompt reaches the session at once, after the earlier prompt of its
    task this device was never told of, and with the setting that limits its rights in force. The pull passes both later
    and nothing is delivered twice."""

    async def body(env: Any) -> None:
        env.world.heads = True
        sc = await scene(env)
        spec = sc.spec
        sc.assign_with_wrap()
        await sc.reconcile()
        request = await sc.start()
        await sc.rounds()
        inbox = inbox_for(env.context)
        assert inbox is not None
        begun = (await env.rows("SELECT scope_seq FROM runner.inbox_cursor WHERE scope_id = %s", WG2))[0][0]
        at = begun + 1
        events = env.world.events.setdefault(WG2, [])
        events.extend((seq, {"header": {"kind": "session.tool"}}) for seq in range(at, at + FOREIGN))
        at += FOREIGN
        for seq in range(at, at + 30):
            other = seal(spec, "alice", "prompt", scope_id=WG2, lh=sc.n, label=f"o{seq}", task=pid(f"task/o{seq}"))
            env.world.add_event(WG2, seq, other)
        at += 30
        env.world.add_event(WG2, at, seal(spec, "alice", "settings.workgroup", scope_id=WG2, label="s", body=LIMITED))
        first = sc.prompt(at + 1, "first")
        unnamed = sc.routed.pop()  # the hub's hint of it was lost
        second = sc.prompt(at + 2, "second")
        named = sc.routed.pop()
        sent = env.hub.pulled_events
        async with inbox.lock:  # a pull that never comes to its end
            if way == "hint":
                await asyncio.wait_for(sc.pk.deliverer.hinted(sc.sid, WG2, at + 2), 1.5)
            else:
                await asyncio.wait_for(sc.pk.deliverer.route([Routing(**named)]), 1.5)
            assert await sc.pk.rows() == {second: "pending"}
            # the earlier prompt is known here, so the later one never overtakes it (`HOLD_S`)
            stored = await env.rows("SELECT event_id::text FROM runner.prompt_event ORDER BY scope_seq")
            assert stored == [(first,), (second,)]
            await asyncio.wait_for(sc.pk.deliverer.route([Routing(**unnamed)]), 1.5)
            await sc.pk.deliverer.run_once()
            assert sc.pk.guest.sent() == [first]
            async with env.pool.connection() as conn:
                found = await settings.load(conn, env.sync.storage_key, WG2)
            assert found.repositories == frozenset({"example-org/example-repo"})
        assert env.hub.pulled_events - sent <= 6  # none of the events of other sessions
        await sc.journal("prompt_accepted", prompt_id=first)
        await sc.journal("idle")
        await inbox.pull_all()
        await sc.pk.deliverer.run_once()
        assert sc.delivered(request) == [first, second]
        cursor = await env.rows("SELECT scope_seq FROM runner.inbox_cursor WHERE scope_id = %s", WG2)
        assert cursor == [(at + 2,)]
        assert [a for a in await env.audits() if a["action"] == "runner.inbound_rejected"] == []

    run(rig, body)


def test_a_prompt_whose_fetch_fails_is_not_refused_and_comes_again(rig: Rig) -> None:
    """The hub does not answer the fetch of a routed prompt below the position: the routing is said
    (`route_fetch_failed`) and refuses nothing, though the cursor passed the prompt; the session starts without it, and
    a later round fetches and delivers it."""

    async def body(env: Any) -> None:
        env.world.heads = True
        sc = await scene(env)
        spec = sc.spec
        for seq in range(1, 50):
            other = seal(spec, "alice", "prompt", scope_id=WG2, lh=sc.n, label=f"old{seq}", task=pid(f"task/o{seq}"))
            env.world.add_event(WG2, seq, other)
        first = sc.prompt(50, "first")
        original = env.hub.route
        down = [True]

        def route(method: str, target: str, body: Any) -> Any:
            if down[0] and f"cursor={WG2}:" in target and "&kinds=prompt&" in target:
                return 503, {"error": "unavailable"}
            return original(method, target, body)

        env.hub.route = route
        sc.assign_with_wrap()
        await sc.reconcile()
        request = await sc.start()
        await sc.rounds()
        said = "\n".join(sc.pk.lines)
        assert "route_fetch_failed session_id=" in said
        assert f"event_id={first} scope={WG2} seq=50 error=" in said
        assert "initial_prompt" not in request
        assert "refused" not in (await sc.pk.rows()).values()
        down[0] = False
        await sc.rounds()
        assert sc.delivered(request) == [first]

    run(rig, body)
