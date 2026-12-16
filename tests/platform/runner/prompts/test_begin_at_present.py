"""U-RUN-prompts: a device that begins its workgroup scope at the present position (ADR-538 section 6a) loses nothing
made around its join - the prompt written before its first pull, a setting that limits rights, a withdrawal, and the
prompt written after it - and asks the hub for none of the scope's history.

The scene of `test_first_prompt_orders` (E2E-26): the real store, reconcile steps, inbox, session start and delivery
against the hub double, whose pull names the scope's present position (`World.heads`)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.inbox.pull import FetchFailed
from agent_runner.operations import settings
from agent_runner.prompts import deliver
from agent_runner.prompts.deliver import Deliverer, Routing

from ..reconcile.rig import Rig, pid, seal
from .kit import run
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


def test_a_prompt_fetch_that_fails_refuses_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Deliverer._fetch` says a fetch that fails (`route_fetch_failed`) and `_unverified` then refuses nothing for it,
    though the cursor passed its position; without a context there is no inbox to ask."""
    lines: list[str] = []
    refused: list[str] = []
    routing = Routing(task_id=TASK2, session_id="s1", scope_id=WG2, scope_seq=7, event_id="e1")

    class Down:
        async def fetch(self, *_args: Any, **_kwargs: Any) -> int:
            raise FetchFailed("unavailable")

    @contextlib.asynccontextmanager
    async def transaction() -> AsyncIterator[None]:
        yield None

    async def cursors(_conn: Any, scopes: list[str]) -> dict[str, int]:
        return dict.fromkeys(scopes, 9)

    async def reject(_conn: Any, _code: str, event_id: str, _session_id: str) -> None:
        refused.append(event_id)

    monkeypatch.setattr(deliver, "inbox_for", lambda _context: Down())
    monkeypatch.setattr(deliver, "load_cursors", cursors)
    fake = cast(Any, SimpleNamespace(env=SimpleNamespace(context=object(), transaction=transaction)))
    fake.line, fake.reject = lines.append, reject

    async def body() -> None:
        failed = await Deliverer._fetch(fake, [routing])
        assert failed == {"e1"}
        assert lines == [f"route_fetch_failed session_id=s1 event_id=e1 scope={WG2} seq=7 error=unavailable"]
        await Deliverer._unverified(fake, [routing], failed)
        assert refused == []
        fake.env.context = None
        assert await Deliverer._fetch(fake, [routing]) == set()

    asyncio.run(body())
