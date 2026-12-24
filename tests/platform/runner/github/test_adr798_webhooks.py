"""U-RUN-github ADR-798 A1: GitHub's webhooks end waiting by polling.

Against the GitHub double and its deliveries (`agent_doubles.github.webhooks`), routed by the hub's own extraction
(`agent_hub.webhooks.deliveries`): an event ends exactly the kept answers it can change and wakes the waits for the
checks of its commit; while the webhooks of an owner are live the fresh windows are the slow fallback; a delivery
wakes a waiting `github.get_checks`, which answers `finished`; without deliveries the fallback still answers; a planned
restart ends a wait; the feed is read page by page from the hub, an organization's device stops asking; and the load
figure of ADR-798 A1: ten tasks waiting for CI for 20 minutes cost almost no REST requests with webhooks.
"""

from __future__ import annotations

import asyncio
import heapq
import io
import itertools
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, CommitStatus, Repo
from agent_hub.crypto import platformkey as hub_platformkey
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.webhooks import deliveries
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import events, merge, quota
from agent_runner.github.client import GitHubSettings
from agent_runner.host import Host
from agent_runner.metrics.textfile import _github
from agent_runner.operations import drain
from agent_runner.operations.extensions import OperationContext
from agent_runner.platformkey.sync import SCOPE as PLATFORM_SCOPE
from agent_runner.platformkey.sync import SCOPE_ID as PLATFORM_SCOPE_ID
from agent_runner.store.pool import open_pool
from agent_runner.sync.http import HubTransportError

from ..sync.conftest import Harness
from .conftest import REPO, TOKEN, GitHub, seed
from .test_client import Sleeps

PATH = f"/repos/{REPO}"
SECRET = b"\x07" * 32


@pytest.fixture
def harness(store_dsn: str) -> Harness:
    return Harness(store_dsn)


def item(event: str, payload: dict[str, Any], seq: int = 1) -> dict[str, Any]:
    """A delivery the double signed as the device has it once its sealed fields are open (`deliveries.extract`,
    `events.opened`)."""
    delivery = gh.deliver(event, payload, SECRET)
    assert deliveries.signature_valid(delivery.headers["X-Hub-Signature-256"], delivery.body, [SECRET]) == 0
    found = deliveries.extract(event, payload)
    out: dict[str, Any] = {"seq": seq, "event": found.event, "received_at": "2026-12-08T15:00:00.000Z"}
    for name in ("action", "repo", "head_sha", "number", "state"):
        if getattr(found, name) is not None:
            out[name] = getattr(found, name)
    return out


PLATFORM_KEY = hub_platformkey.derive_platform_key(b"\x05" * 32, 1)
ROUTED = ("head_sha", "number", "repo", "state")


def sealed(opened: dict[str, Any], epoch: int = 1) -> dict[str, Any]:
    """The feed item the hub serves of `opened` (`store.sealed_fields`, `store._item`): its routed fields sealed for
    the platform key of `epoch`."""
    fields: dict[str, object] = {name: opened.get(name) for name in ROUTED}
    public = b64u_decode(hub_platformkey.platform_kem_public(PLATFORM_KEY), 32)
    out = {name: value for name, value in opened.items() if name not in ROUTED}
    out["epoch"] = epoch
    out["sealed"] = hub_platformkey.seal_github_delivery(public, epoch=epoch, seq=opened["seq"], fields=fields)
    return out


async def hold_platform_key(env: Any) -> None:
    """The device holds the platform key of epoch 1 (`platformkey.sync`)."""
    await env.add_scope_key(PLATFORM_SCOPE_ID, 1, PLATFORM_KEY, scope=PLATFORM_SCOPE)


def hello(github: GitHub) -> Repo:
    found = github.double.world.repo("octo-org", "hello")
    assert found is not None
    return found


def head(github: GitHub, branch: str = "feature") -> str:
    return hello(github).refs[f"refs/heads/{branch}"]


# -- routing an event ------------------------------------------------------------------------------------------------


def test_an_event_ends_exactly_the_answers_it_can_change() -> None:
    cache, waiters = quota.ResponseCache(), events.Waiters()
    repo = gh.repository(Repo("octo-org", "hello", 1, 2, "Organization", False, "main", None, 0))
    sha, number = "c" * 40, 1
    scope = f"sha:{sha}"

    def gen(name: str | None) -> tuple[int, int]:
        return cache.touched(PATH, name)

    def run_item(action: str, run_status: str, conclusion: str | None) -> dict[str, Any]:
        run = {
            "id": 1,
            "name": "t",
            "head_sha": sha,
            "status": run_status,
            "conclusion": conclusion,
            "pull_requests": [{"number": number}],
        }
        return item("check_run", {"action": action, "check_run": run, **repo})

    waiting = waiters.add((PATH, sha))
    before = gen(scope)
    # a run that started or succeeded changes nothing of the commit's state: no answer ends, nobody wakes
    assert events.apply(cache, waiters, run_item("completed", "completed", "success")) == (False, False)
    assert events.apply(cache, waiters, run_item("in_progress", "in_progress", None)) == (False, False)
    assert gen(scope) == before
    assert not waiting.is_set()
    # a new run, a failed run: the commit's checks end, the wait wakes
    assert events.apply(cache, waiters, run_item("created", "queued", None)) == (True, False)
    assert gen(scope) != before
    assert waiting.is_set()
    for event, payload in (
        ("check_suite", {"action": "completed", "check_suite": {"head_sha": sha, "conclusion": "success"}, **repo}),
        ("workflow_run", {"action": "requested", "workflow_run": {"head_sha": sha, "status": "queued"}, **repo}),
        ("status", {"sha": sha, "state": "failure", **repo}),
    ):
        moved = gen(scope)
        events.apply(cache, waiters, item(event, payload))
        assert gen(scope) != moved
    failed = gen(scope)
    events.apply(cache, waiters, run_item("completed", "completed", "failure"))
    assert gen(scope) != failed
    # a pull request's events end nothing kept (a pull request is never fresh) and start the keeper's round;
    # a push ends the whole repository but its own answer
    other, own = gen("sha:" + "d" * 40), gen(quota.REPO_SCOPE)
    assert events.apply(
        cache, waiters, item("pull_request", {"action": "edited", "pull_request": {"number": number}, **repo})
    ) == (False, True)
    assert gen("sha:" + "d" * 40) == other
    assert events.apply(
        cache, waiters, item("issue_comment", {"action": "created", "issue": {"number": 9}, **repo})
    ) == (False, False)
    assert events.apply(cache, waiters, item("push", {"after": sha, **repo})) == (False, True)
    assert gen("sha:" + "d" * 40) != other
    assert gen(quota.REPO_SCOPE) == own  # a push changes none of the fields the repository's readers take
    # an event about the repository's settings ends exactly its own answer
    pushed = gen("sha:" + "d" * 40)
    settings = {"event": "repository", "action": "edited", "repo": REPO}  # the hub's feed brings none today
    assert events.apply(cache, waiters, settings) == (False, False)
    assert (gen(quota.REPO_SCOPE) != own, gen("sha:" + "d" * 40)) == (True, pushed)
    # what names no repository or commit is left alone
    assert events.apply(cache, waiters, {"event": "ping"}) == (False, False)
    assert events.apply(cache, waiters, {"event": "status", "repo": "octo-org/hello"}) == (False, False)
    waiters.release((PATH, sha), waiting)
    waiters.release((PATH, sha), waiting)
    assert waiters.waiting == {}


def test_fresh_windows_grow_only_while_the_owner_s_webhooks_are_live() -> None:
    checks, pull = f"{PATH}/commits/{'a' * 40}/check-runs", f"{PATH}/pulls/7"
    assert quota.fresh_for("GET", PATH, "other") == quota.FRESH_REPO_S
    assert quota.fresh_for("GET", checks, "other") == quota.FRESH_CHECKS_S
    for path in (PATH, checks):
        assert quota.fresh_for("GET", path, "other", live=True) == quota.FRESH_LIVE_S
    # Review 1: a pull request's mergeable_state changes with every check of its head - never fresh, live or not
    assert quota.fresh_for("GET", pull, "other") == 0.0
    assert quota.fresh_for("GET", pull, "other", live=True) == 0.0
    assert quota.fresh_for("GET", checks, "github.merge", live=True) == 0.0
    assert (quota.scope_of(checks), quota.scope_of(pull), quota.scope_of(PATH)) == (
        f"sha:{'a' * 40}",
        None,
        quota.REPO_SCOPE,
    )
    cache = quota.ResponseCache()
    assert not cache.is_live(PATH, 100.0)
    assert not cache.is_live(None, 100.0)
    assert not cache.is_live("/user", 100.0)
    cache.set_live(["octo-org"], 200.0)
    assert cache.is_live(PATH, 100.0)
    assert not cache.is_live(PATH, 200.0)
    assert not cache.is_live("/repos/x/y", 100.0)


def test_the_counted_scopes_are_bounded_and_a_dropped_one_stays_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "EVENT_KEYS", 2)
    cache = quota.ResponseCache()
    cache.touch(PATH, "sha:1")
    kept = cache.touched(PATH, "sha:1")
    cache.touch(PATH, "sha:2")
    cache.touch(PATH, "sha:3")  # sha:1 goes first; its repository counts an event for it
    assert len(cache.events) == 2
    assert cache.touched(PATH, "sha:1") != kept
    assert cache.touched(None, "sha:1") == (0, 0)


# -- the client with live webhooks against the double -----------------------------------------------------------------


def settings_of(github: GitHub) -> GitHubSettings:
    return GitHubSettings(
        api_url=github.url, web_url=github.url, client_id=None, wall=github.clock, sleep=Sleeps(github)
    )


def test_live_checks_are_asked_again_only_after_an_event_or_the_fallback_time(github: GitHub) -> None:
    sha = head(github)

    async def body() -> None:
        settings = settings_of(github)
        settings.cache.set_live(["octo-org"], github.clock() + 10_000)
        target = f"{PATH}/commits/{sha}/check-runs"

        async def read() -> None:
            async with settings.client(TOKEN, "account:101") as client:
                await client.request("GET", target)

        await read()
        github.clock.now += quota.FRESH_CHECKS_S * 5  # far beyond ADR-798's minute: still fresh while live
        await read()
        assert github.paths().count(f"GET {target}") == 1
        settings.cache.touch(PATH, f"sha:{sha}")  # an event of the commit's checks
        await read()
        assert github.paths().count(f"GET {target}") == 2
        github.clock.now += quota.FRESH_LIVE_S  # no event for the whole window: the slow fallback asks
        await read()
        assert github.paths().count(f"GET {target}") == 3
        assert settings.meter.fallbacks == {"GET /repos/{r}/commits/*/check-runs": 1}
        sample = settings.sample()
        assert sample.fallbacks == (("GET /repos/{r}/commits/*/check-runs", 1),)

    asyncio.run(body())


# -- the feed from the hub ---------------------------------------------------------------------------------------------


DELIVERED = "2026-12-08T15:00:00.000Z"


def feed_answer(
    items: list[dict[str, Any]], following: int, *, more: bool = False, delivered: bool = True, epoch: int | None = 1
) -> dict[str, Any]:
    hook: dict[str, Any] = {"owner": "octo-org", **({"delivered_at": DELIVERED} if delivered else {})}
    named = {} if epoch is None else {"epoch": epoch}
    return {"events": items, "next": following, "more": more, **named, "hooks": [hook]}


def test_a_hook_github_never_delivered_to_makes_nobody_live(harness: Harness, github: GitHub) -> None:
    """Review 1: a hook not yet set up at GitHub, or set up with a wrong secret, must not stretch the fresh windows."""

    async def body() -> None:
        async with harness.env() as env:
            settings = settings_of(github)
            env.context.github_settings = settings  # type: ignore[attr-defined]
            env.hub.scripted += [(200, feed_answer([], 0, delivered=False), {})]
            assert await events.pull(env.context) == 0
            assert not settings.cache.is_live(PATH, settings.wall())
            assert events.fallback_s(env.context, REPO) == quota.FRESH_CHECKS_S
            # Review 1: the hook form of a hub before the sealing (`last_delivery_at`) makes nobody live either
            await hold_platform_key(env)
            before = {
                **feed_answer([], 0, delivered=False),
                "hooks": [{"owner": "octo-org", "last_delivery_at": DELIVERED}],
            }
            env.hub.scripted += [(200, before, {})]
            assert await events.pull(env.context) == 0
            assert not settings.cache.is_live(PATH, settings.wall())

    asyncio.run(body())


def test_the_feed_stops_at_its_page_limit_skips_what_is_no_event_and_survives_a_lost_hub(
    harness: Harness, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body() -> None:
        async with harness.env() as env:
            env.context.github_settings = settings_of(github)  # type: ignore[attr-defined]
            await hold_platform_key(env)
            monkeypatch.setattr(events, "MAX_PAGES", 2)
            env.hub.scripted += [(200, feed_answer([], 1), {})]
            assert await events.pull(env.context) == 0
            push = sealed({"seq": 2, "event": "push", "repo": REPO, "received_at": DELIVERED})
            env.hub.scripted += [
                (200, {**feed_answer([push], 2, more=True), "events": ["not an event", push]}, {}),
                (200, feed_answer([], 2, more=True), {}),
            ]
            assert await events.pull(env.context) == 1  # two pages, then the next pull goes on
            assert len(env.hub.requests) == 3

            async def unreachable(*_args: Any) -> dict[str, object]:
                raise HubTransportError("down")

            monkeypatch.setattr(env.sync.client, "request", unreachable)
            assert await events.pull(env.context) == 0
            assert "pull_failed" in env.context.log.getvalue()

    asyncio.run(body())


def test_the_feed_task_logs_a_crash_and_goes_on(
    harness: Harness, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body() -> None:
        async with harness.env() as env:
            calls: list[int] = []

            async def crashing(_context: Any) -> int:
                calls.append(1)
                if len(calls) == 2:
                    env.context.stopping.set()
                raise RuntimeError("boom")

            monkeypatch.setattr(events, "pull", crashing)
            await asyncio.wait_for(events.run(env.context), 5)
            assert len(calls) == 2
            assert env.context.log.getvalue().count("pull_crashed error=RuntimeError") == 2

    asyncio.run(body())


def test_a_wait_leaves_the_other_waits_of_its_commit() -> None:
    waiters = events.Waiters()
    first, second = waiters.add((PATH, "a" * 40)), waiters.add((PATH, "a" * 40))
    waiters.release((PATH, "a" * 40), first)
    assert waiters.waiting == {(PATH, "a" * 40): {second}}


def test_the_feed_is_read_page_by_page_and_marks_the_owner_live(harness: Harness, github: GitHub) -> None:
    async def body() -> None:
        async with harness.env() as env:
            settings = settings_of(github)
            env.context.github_settings = settings  # type: ignore[attr-defined]
            await hold_platform_key(env)
            sha = head(github)
            suite = item("check_suite", gh.check_suite(hello(github), sha, "completed", 0, conclusion="success"), 5)
            push = {"seq": 6, "event": "push", "repo": REPO, "received_at": suite["received_at"]}
            env.hub.scripted += [
                (200, feed_answer([], 4), {}),
                (200, feed_answer([sealed(suite)], 5, more=True), {}),
                (200, feed_answer([sealed(push)], 6), {}),
            ]
            assert await events.pull(env.context) == 0  # the first read starts at the current end
            assert settings.cache.is_live(PATH, settings.wall())
            waiting = events.feed_for(env.context).waiters.add((PATH, sha))
            assert await events.pull(env.context) == 2
            assert waiting.is_set()
            assert events.feed_for(env.context).keeper.is_set()
            targets = [request.target for request in env.hub.requests]
            assert targets == [events.TARGET, f"{events.TARGET}?after=4", f"{events.TARGET}?after=5"]
            assert settings.meter.webhooks == {"events": 2}
            # a broken answer, an unreachable hub and an organization's device end the pull
            env.hub.scripted += [
                (200, {"events": "x"}, {}),
                (503, {"error": "unavailable"}, {}),
                (403, {"error": "forbidden"}, {}),
            ]
            for _ in range(3):
                assert await events.pull(env.context) == 0
            assert await events.pull(env.context) == 0  # refused: no request for an hour
            assert len(env.hub.requests) == 6
            log = env.context.log.getvalue()
            assert "pull_invalid" in log
            assert "pull_refused status=503" in log
            assert "pull_refused status=403" in log

    asyncio.run(body())


def test_the_routed_fields_open_only_with_the_platform_key(
    harness: Harness, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Option A of ADR-798 A1: the hub keeps no repository, commit or pull request in the clear; the device opens them
    with the platform key it holds. What does not open here changes nothing and is logged."""

    async def body() -> None:
        async with harness.env() as env:
            settings = settings_of(github)
            env.context.github_settings = settings  # type: ignore[attr-defined]
            feed = events.feed_for(env.context)
            sha = head(github)
            status = {"seq": 3, "event": "status", "repo": REPO, "head_sha": sha, "state": "success"}
            env.hub.scripted += [(200, feed_answer([], 2), {})]
            assert await events.pull(env.context) == 0
            waiting = feed.waiters.add((PATH, sha))
            # the device holds no platform key yet: the event does not open
            env.hub.scripted += [(200, feed_answer([sealed({**status, "received_at": DELIVERED})], 3), {})]
            assert await events.pull(env.context) == 0
            assert not waiting.is_set()
            assert "open_failed seq=3" in env.context.log.getvalue()
            await hold_platform_key(env)
            moved = {**sealed({**status, "seq": 4, "received_at": DELIVERED}), "seq": 5}  # another row's ciphertext
            odd = {"seq": 6, "event": "status", "epoch": 1, "sealed": 7, "received_at": DELIVERED}
            other_epoch = sealed({**status, "seq": 7, "received_at": DELIVERED}, epoch=2)
            ping = {"seq": 8, "event": "ping", "received_at": DELIVERED}  # nothing sealed: routed as it is
            right = sealed({**status, "seq": 9, "received_at": DELIVERED})
            env.hub.scripted += [(200, feed_answer([moved, odd, other_epoch, ping, right], 9), {})]
            assert await events.pull(env.context) == 1  # the ping names no repository: routed, not counted
            assert waiting.is_set()
            log = env.context.log.getvalue()
            assert all(f"open_failed seq={seq}" in log for seq in (5, 6, 7))
            assert set(feed.keys) == {1}
            # a held key is kept: the next event opens without the store
            monkeypatch.setattr(events, "load_scope_key", None)
            env.hub.scripted += [(200, feed_answer([sealed({**status, "seq": 10, "received_at": DELIVERED})], 10), {})]
            assert await events.pull(env.context) == 1
            # a row of the store that does not open, and a context without a store, give no key
            fresh = events.Feed()

            async def refused(*_args: Any) -> bytes:
                raise CryptoError("decrypt_failed")

            monkeypatch.setattr(events, "load_scope_key", refused)
            assert await events.platform_key(env.context, env.sync.storage_key, fresh, 1) is None
            assert await events.platform_key(object(), env.sync.storage_key, fresh, 1) is None
            assert fresh.keys == {}

    asyncio.run(body())


def test_the_owner_is_live_only_while_this_device_opens_what_comes(harness: Harness, github: GitHub) -> None:
    """Review 2: deliveries that arrive but route nothing here must not stretch the fresh windows to the slow
    fallback - no epoch certified on the hub, an epoch this device does not hold, an event of the answer that does not
    open."""

    async def body() -> None:
        async with harness.env() as env:
            settings = settings_of(github)
            env.context.github_settings = settings  # type: ignore[attr-defined]
            await hold_platform_key(env)
            sha = head(github)
            status = {"seq": 2, "event": "status", "repo": REPO, "head_sha": sha, "state": "success"}
            env.hub.scripted += [(200, feed_answer([], 1, epoch=None), {})]
            assert await events.pull(env.context) == 0

            def not_live() -> bool:
                return (
                    not settings.cache.is_live(PATH, settings.wall())
                    and events.fallback_s(env.context, REPO) == quota.FRESH_CHECKS_S
                )

            # no epoch certified: the hub keeps nothing routed
            unsealed = {"seq": 2, "event": "status", "received_at": DELIVERED}
            env.hub.scripted += [(200, feed_answer([unsealed], 2, epoch=None), {})]
            assert await events.pull(env.context) == 0  # nothing named: not counted as applied
            assert not_live()
            # the hub seals for an epoch this device does not hold (yet)
            newer = sealed({**status, "seq": 3, "received_at": DELIVERED}, epoch=2)
            env.hub.scripted += [(200, feed_answer([], 2, epoch=2), {}), (200, feed_answer([newer], 3, epoch=2), {})]
            assert await events.pull(env.context) == 0
            assert await events.pull(env.context) == 0
            assert not_live()
            # the epoch is held, but an event of the answer does not open
            moved = {**sealed({**status, "seq": 3, "received_at": DELIVERED}), "seq": 4}
            env.hub.scripted += [(200, feed_answer([moved], 4), {})]
            assert await events.pull(env.context) == 0
            assert not_live()
            # the epoch is held and everything opens: live
            right = sealed({**status, "seq": 5, "received_at": DELIVERED})
            env.hub.scripted += [(200, feed_answer([right], 5), {})]
            assert await events.pull(env.context) == 1
            assert settings.cache.is_live(PATH, settings.wall())
            assert events.fallback_s(env.context, REPO) == quota.FRESH_LIVE_S
            assert await events.opens(env.context, env.sync.storage_key, events.feed_for(env.context), True) is False

    asyncio.run(body())


def test_without_an_enrolment_there_is_no_feed(harness: Harness, github: GitHub) -> None:
    async def body() -> None:
        async with harness.env(enrolled=False) as env:
            env.context.github_settings = settings_of(github)  # type: ignore[attr-defined]
            assert await events.pull(env.context) == 0

    asyncio.run(body())


def test_the_feed_task_pulls_on_a_hint_and_the_keeper_rounds_follow_events(harness: Harness, github: GitHub) -> None:
    async def body() -> None:
        async with harness.env() as env:
            env.context.github_settings = settings_of(github)  # type: ignore[attr-defined]
            env.hub.scripted += [(200, feed_answer([], 0), {})] * 3
            task = asyncio.ensure_future(events.run(env.context))
            while len(env.hub.requests) < 1:
                await asyncio.sleep(0.01)
            await events.hint(env.context, {"type": "github_events"})
            while len(env.hub.requests) < 2:
                await asyncio.sleep(0.01)
            env.context.stopping.set()
            await events.hint(env.context, {"type": "github_events"})
            await asyncio.wait_for(task, 5)
            # the keeper's pause: its whole tick without an event, KEEPER_MIN_S once an event asked for a round
            env.clock.sleeps.clear()
            await events.keeper_pause(env.context, 60.0)
            assert env.clock.sleeps == [60.0]
            env.clock.sleeps.clear()
            events.feed_for(env.context).keeper.set()
            await events.keeper_pause(env.context, 60.0)
            assert env.clock.sleeps == [events.KEEPER_MIN_S]
            assert not events.feed_for(env.context).keeper.is_set()
            env.clock.sleeps.clear()
            events.feed_for(env.context).keeper.set()
            await events.keeper_pause(env.context, 5.0)
            assert env.clock.sleeps == [5.0]

    asyncio.run(body())


# -- waiting for checks ------------------------------------------------------------------------------------------------


@dataclass
class Virtual:
    """A virtual clock for many waits at once: `sleep` registers a timer; `advance` moves the clock to the next timer
    or scripted action once every task is blocked on a timer, so the double's clock is the daemon's clock."""

    clock: Any
    timers: list[tuple[float, int, asyncio.Future[None]]] = field(default_factory=list)
    counter: Iterator[int] = field(default_factory=itertools.count)

    async def sleep(self, seconds: float) -> None:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self.timers, (self.clock.now + seconds, next(self.counter), future))
        try:
            await future
        finally:
            future.cancel()  # a sleep cut short (the event came first) is no timer any more

    def live(self) -> list[tuple[float, int, asyncio.Future[None]]]:
        return [timer for timer in self.timers if not timer[2].done()]

    async def settle(self, tasks: list[asyncio.Task[Any]]) -> None:
        """Until every task that runs is blocked on a timer of this clock."""
        for _ in range(20_000):
            running = [task for task in tasks if not task.done()]
            if len(self.live()) >= len(running):
                return
            await asyncio.sleep(0.001)
        raise AssertionError("tasks did not settle")

    async def drive(
        self, tasks: list[asyncio.Task[Any]], actions: list[tuple[float, Callable[[], None]]], until: float
    ) -> None:
        pending = sorted(actions, key=lambda action: action[0])
        while any(not task.done() for task in tasks) and self.clock.now <= until:
            await self.settle(tasks)
            live = self.live()
            due = min([timer[0] for timer in live] + [action[0] for action in pending[:1]] + [until + 1])
            self.clock.now = max(self.clock.now, due)
            acted = False
            while pending and pending[0][0] <= self.clock.now:
                pending.pop(0)[1]()
                acted = True
            for _ in range(50 if acted else 0):  # a task an action woke ends its old sleep before the clock moves on
                await asyncio.sleep(0)
            for timer in live:
                if timer[0] <= self.clock.now and not timer[2].done():
                    timer[2].set_result(None)
            self.timers = [timer for timer in self.timers if not timer[2].done()]
            await asyncio.sleep(0)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@dataclass
class Daemon:
    """What `merge.get_checks` and `github.events` need of the daemon context."""

    pool: Any
    host: Host
    github_settings: GitHubSettings
    log: io.StringIO = field(default_factory=io.StringIO)
    stopping: asyncio.Event = field(default_factory=asyncio.Event)
    identity: Any = None


def ctx(daemon: Daemon, sha: str, wait: int) -> OperationContext:
    params = {"repo": REPO, "ref": sha, "wait_seconds": wait}
    return OperationContext(daemon, None, None, params, {}, 1, None)  # type: ignore[arg-type]


async def wait_checks(daemon: Daemon, session: str, sha: str, wait: int) -> dict[str, Any]:
    token = quota.CALLER.set(("github.get_checks", session))
    try:
        async with daemon.github_settings.client(TOKEN, "account:101") as client:
            return await merge.get_checks(ctx(daemon, sha, wait), client)
    finally:
        quota.CALLER.reset(token)


def counted(settings: GitHubSettings) -> int:
    return sum(value for (_kind, _endpoint, outcome), value in settings.meter.calls.items() if outcome == "counted")


async def daemon_of(store_dsn: str, github: GitHub, virtual: Virtual, *, live: bool) -> Daemon:
    settings = settings_of(github)
    settings.sleep = virtual.sleep
    if live:
        settings.cache.set_live(["octo-org"], github.clock() + 100_000)
    pool = await open_pool(store_dsn, max_size=4)
    return Daemon(pool, Host(env={}, clock=github.clock, sleep=virtual.sleep), settings)


def test_a_delivery_wakes_the_waiting_get_checks(store_dsn: str, github: GitHub) -> None:
    sha, repo = head(github), hello(github)
    repo.check_runs.append(CheckRun(1, "test", sha, "in_progress", None))

    async def body() -> None:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=True)
        try:
            task = asyncio.ensure_future(wait_checks(daemon, "s1", sha, 1800))

            def finish() -> None:
                repo.check_runs[0] = CheckRun(1, "test", sha, "completed", "success")
                payload = gh.check_suite(repo, sha, "completed", int(github.clock()), conclusion="success")
                feed = events.feed_for(daemon)
                events.apply(daemon.github_settings.cache, feed.waiters, item("check_suite", payload))

            await virtual.drive([task], [(github.clock() + 300, finish)], github.clock() + 1800)
            found = task.result()
            assert (found["state"], found["wait_ended"], found["waited_seconds"]) == ("success", "finished", 300)
            assert daemon.github_settings.meter.webhooks == {"woken_event": 1}
            # the first read and the one after the event (an unchanged status answers a free 304)
            assert counted(daemon.github_settings) <= 4
        finally:
            await daemon.pool.close()

    asyncio.run(body())


def test_without_deliveries_the_fallback_still_answers(store_dsn: str, github: GitHub) -> None:
    sha, repo = head(github), hello(github)
    repo.check_runs.append(CheckRun(1, "test", sha, "in_progress", None))

    async def body() -> None:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=True)
        try:
            task = asyncio.ensure_future(wait_checks(daemon, "s1", sha, 1800))

            def finish() -> None:  # CI finishes, but GitHub's delivery never comes
                repo.check_runs[0] = CheckRun(1, "test", sha, "completed", "failure")

            await virtual.drive([task], [(github.clock() + 100, finish)], github.clock() + 1800)
            found = task.result()
            assert (found["state"], found["wait_ended"]) == ("failure", "finished")
            assert found["waited_seconds"] == quota.FRESH_LIVE_S  # the slow fallback poll found it
            assert daemon.github_settings.meter.webhooks == {"woken_poll": 1}
        finally:
            await daemon.pool.close()

    asyncio.run(body())


def test_a_wait_right_after_the_push_waits_for_the_first_check(store_dsn: str, github: GitHub) -> None:
    """Review 1: right after a push GitHub has not created a suite yet (`none`); the wait goes on until the checks come
    and finish - or, without any check after the fallback time, answers `no_checks`."""
    sha, repo = head(github), hello(github)

    async def body() -> None:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=True)
        start = github.clock()
        try:
            task = asyncio.ensure_future(wait_checks(daemon, "s1", sha, 1800))
            feed = events.feed_for(daemon)

            def created() -> None:
                repo.check_runs.append(CheckRun(1, "test", sha, "queued", None))
                payload = gh.check_run(repo, repo.check_runs[-1], "created", int(github.clock()))
                events.apply(daemon.github_settings.cache, feed.waiters, item("check_run", payload))

            def finish() -> None:
                repo.check_runs[-1] = CheckRun(1, "test", sha, "completed", "success")
                payload = gh.check_suite(repo, sha, "completed", int(github.clock()), conclusion="success")
                events.apply(daemon.github_settings.cache, feed.waiters, item("check_suite", payload))

            await virtual.drive([task], [(start + 20, created), (start + 200, finish)], start + 1800)
            found = task.result()
            assert (found["state"], found["wait_ended"], found["waited_seconds"]) == ("success", "finished", 200)
            assert daemon.github_settings.meter.webhooks == {"woken_event": 2}
            # a commit that runs no CI: no check after the fallback time
            other = head(github, "topic")
            alone = asyncio.ensure_future(wait_checks(daemon, "s2", other, 1800))
            begun = github.clock()
            await virtual.drive([alone], [], begun + 1800)
            found = alone.result()
            assert (found["state"], found["wait_ended"]) == ("none", "no_checks")
            assert found["waited_seconds"] == quota.FRESH_LIVE_S
        finally:
            await daemon.pool.close()

    asyncio.run(body())


def test_a_wait_on_a_branch_follows_its_head(store_dsn: str, github: GitHub) -> None:
    """Review 1: the branch moves while the wait runs; the read after the fallback names the new head, and an event of
    that head - not of the old one - ends the wait."""
    old, new, repo = head(github), head(github, "main"), hello(github)
    repo.check_runs.append(CheckRun(1, "test", old, "in_progress", None))

    async def body() -> None:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=True)
        start = github.clock()
        try:
            task = asyncio.ensure_future(wait_checks(daemon, "s1", "feature", 1800))

            def move() -> None:
                repo.refs["refs/heads/feature"] = new
                repo.check_runs.append(CheckRun(2, "test", new, "in_progress", None))

            def finish() -> None:
                repo.check_runs[-1] = CheckRun(2, "test", new, "completed", "success")
                payload = gh.check_suite(repo, new, "completed", int(github.clock()), conclusion="success")
                events.apply(
                    daemon.github_settings.cache, events.feed_for(daemon).waiters, item("check_suite", payload)
                )

            actions = [(start + 50, move), (start + quota.FRESH_LIVE_S + 100, finish)]
            await virtual.drive([task], actions, start + 1800)
            found = task.result()
            assert (found["sha"], found["state"], found["wait_ended"]) == (new, "success", "finished")
            assert found["waited_seconds"] == quota.FRESH_LIVE_S + 100  # told by the event, not a poll later
            assert daemon.github_settings.meter.webhooks == {"woken_poll": 1, "woken_event": 1}
        finally:
            await daemon.pool.close()

    asyncio.run(body())


def test_an_event_during_the_read_is_not_missed(store_dsn: str, github: GitHub) -> None:
    """An event of the repository's checks that came while the last read ran (for a commit it named only after it)
    ends the next wait at once; later, only an event of this commit does."""

    async def body() -> None:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=True)
        try:
            sha, other = "c" * 40, "d" * 40
            before = events.generation(daemon, REPO)
            waiters = events.feed_for(daemon).waiters
            payload = {"sha": sha, "state": "pending", **gh.repository(hello(github))}
            events.apply(daemon.github_settings.cache, waiters, item("status", payload))
            since = events.Since(before, events.sha_generation(daemon, REPO, sha))
            assert await events.wait(daemon, REPO, sha, 10, since)
            later = events.Since(None, events.sha_generation(daemon, REPO, sha))
            payload = {"sha": other, "state": "pending", **gh.repository(hello(github))}
            events.apply(daemon.github_settings.cache, waiters, item("status", payload))
            task = asyncio.ensure_future(events.wait(daemon, REPO, sha, 10, later))
            await virtual.drive([task], [], github.clock() + 20)
            assert task.result() is False  # another commit's event does not end this wait
        finally:
            await daemon.pool.close()

    asyncio.run(body())


def test_a_wait_runs_out_and_a_finished_or_unwaited_read_answers_at_once(store_dsn: str, github: GitHub) -> None:
    sha, repo = head(github), hello(github)
    repo.check_runs.append(CheckRun(1, "test", sha, "in_progress", None))

    async def body() -> None:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=False)
        try:
            task = asyncio.ensure_future(wait_checks(daemon, "s1", sha, 150))
            await virtual.drive([task], [], github.clock() + 1000)
            found = task.result()
            assert (found["state"], found["wait_ended"], found["waited_seconds"]) == ("pending", "timed_out", 150)
            # not live: the fallback is ADR-798's minute
            assert daemon.github_settings.meter.webhooks == {"woken_poll": 2}
            plain = await wait_checks(daemon, "s1", sha, 0)
            assert "wait_ended" not in plain
            assert plain["state"] == "pending"
            repo.check_runs[0] = CheckRun(1, "test", sha, "completed", "success")
            github.clock.now += quota.FRESH_CHECKS_S
            done = await wait_checks(daemon, "s1", sha, 600)
            assert (done["state"], done["wait_ended"], done["waited_seconds"]) == ("success", "finished", 0)
        finally:
            await daemon.pool.close()

    asyncio.run(body())


def test_a_planned_restart_ends_a_wait(store_dsn: str, github: GitHub) -> None:
    sha, repo = head(github), hello(github)
    repo.check_runs.append(CheckRun(1, "test", sha, "in_progress", None))

    async def body() -> None:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=True)
        try:
            task = asyncio.ensure_future(wait_checks(daemon, "s1", sha, 1800))

            def begin() -> None:
                with psycopg.connect(store_dsn, autocommit=True) as conn:
                    drain.begin(conn, datetime.now(UTC))

            await virtual.drive([task], [(github.clock() + 45, begin)], github.clock() + 1800)
            found = task.result()
            assert (found["state"], found["wait_ended"]) == ("pending", "restart")
            assert found["waited_seconds"] <= 2 * events.DRAIN_CHECK_S
        finally:
            await daemon.pool.close()

    asyncio.run(body())


# -- the load figure of ADR-798 A1 -------------------------------------------------------------------------------------

TASKS = 10
MINUTES = 20
POLL_S = 20.0
JOBS = 60


def ci_world() -> dict[str, Any]:
    world = seed()
    world["repositories"][0]["branches"] += [
        {"name": f"task-{n}", "from": "main", "commits": [{"files": {f"t{n}.md": f"{n}\n"}}]} for n in range(TASKS)
    ]
    return world


def ci_script(
    github: GitHub, daemon: Daemon, *, deliver: bool
) -> tuple[list[str], list[tuple[float, Callable[[], None]]]]:
    """Every task's head gets `JOBS` jobs; one job of each head finishes every `POLL_S` (with its `check_run`
    delivery), the last one ends CI with the `check_suite` and `workflow_run` deliveries. With `deliver` False GitHub's
    deliveries never come."""
    repo = hello(github)
    heads = [head(github, f"task-{n}") for n in range(TASKS)]
    start = github.clock()
    seq = itertools.count(1)
    for n, sha in enumerate(heads):
        for job in range(JOBS):
            repo.check_runs.append(CheckRun(1000 * n + job, f"job-{job}", sha, "queued", None))

    def apply(event: str, payload: dict[str, Any]) -> None:
        if deliver:
            events.apply(daemon.github_settings.cache, events.feed_for(daemon).waiters, item(event, payload, next(seq)))

    def step(job: int) -> Callable[[], None]:
        def run() -> None:
            at = int(github.clock())
            for n, sha in enumerate(heads):
                index = next(i for i, run in enumerate(repo.check_runs) if run.id == 1000 * n + job)
                repo.check_runs[index] = CheckRun(1000 * n + job, f"job-{job}", sha, "completed", "success")
                apply("check_run", gh.check_run(repo, repo.check_runs[index], "completed", at))
                if job == JOBS - 1:
                    apply("check_suite", gh.check_suite(repo, sha, "completed", at, conclusion="success"))
                    apply("workflow_run", gh.workflow_run(repo, sha, "completed", at, conclusion="success"))

        return run

    def created() -> None:
        at = int(github.clock())
        for run in [run for run in repo.check_runs if run.status == "queued"]:
            apply("check_run", gh.check_run(repo, run, "created", at))
        repo.statuses.append(CommitStatus(1, heads[0], "other", "success"))  # another app's status on one head
        apply("status", gh.status(repo, repo.statuses[0], at))

    actions = [(start + 1, created)] + [(start + POLL_S * (job + 1), step(job)) for job in range(JOBS)]
    return heads, actions


def waiting_burst(
    store_dsn: str, github: GitHub, *, live: bool, deliver: bool
) -> tuple[int, list[dict[str, Any]], dict[str, int]]:
    async def body() -> tuple[int, list[dict[str, Any]], dict[str, int]]:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=live)
        try:
            heads, actions = ci_script(github, daemon, deliver=deliver)
            tasks = [asyncio.ensure_future(wait_checks(daemon, f"s{n}", sha, 1800)) for n, sha in enumerate(heads)]
            await virtual.drive(tasks, actions, github.clock() + MINUTES * 60 + quota.FRESH_LIVE_S)
            return (
                counted(daemon.github_settings),
                [task.result() for task in tasks],
                dict(daemon.github_settings.meter.webhooks),
            )
        finally:
            await daemon.pool.close()

    return asyncio.run(body())


def polling_burst(store_dsn: str, github: GitHub) -> int:
    """ADR-798's state: every session asks `github.get_checks` every `POLL_S` until the checks finished."""

    async def body() -> int:
        virtual = Virtual(github.clock)
        daemon = await daemon_of(store_dsn, github, virtual, live=False)
        try:
            heads, actions = ci_script(github, daemon, deliver=False)

            async def poll(n: int, sha: str) -> None:
                while (await wait_checks(daemon, f"s{n}", sha, 0))["state"] == "pending":
                    await virtual.sleep(POLL_S)

            tasks = [asyncio.ensure_future(poll(n, sha)) for n, sha in enumerate(heads)]
            await virtual.drive(tasks, actions, github.clock() + MINUTES * 60 + quota.FRESH_LIVE_S)
            return counted(daemon.github_settings)
        finally:
            await daemon.pool.close()

    return asyncio.run(body())


@pytest.fixture
def ci_github(start_github: Callable[..., GitHub]) -> Callable[[], GitHub]:
    return lambda: start_github(world=ci_world())


def test_ten_tasks_waiting_for_ci_cost_almost_no_requests_with_webhooks(
    store_dsn: str, ci_github: Callable[[], GitHub]
) -> None:
    before = polling_burst(store_dsn, ci_github())
    hooked, answers, meter = waiting_burst(store_dsn, ci_github(), live=True, deliver=True)
    assert all((found["state"], found["wait_ended"]) == ("success", "finished") for found in answers)
    assert all(found["waited_seconds"] == POLL_S * JOBS for found in answers)  # told at once, not a poll later
    # the first read of each head, the read after the jobs were created and the one after CI ended
    # - a fixed number per head, whatever CI takes; polling grows with every minute CI runs
    assert hooked <= TASKS * 2 * 3
    assert before >= 4 * hooked
    missed, late, missed_meter = waiting_burst(store_dsn, ci_github(), live=True, deliver=False)
    assert all((found["state"], found["wait_ended"]) == ("success", "finished") for found in late)
    assert all(found["waited_seconds"] <= POLL_S * JOBS + quota.FRESH_LIVE_S for found in late)
    assert missed <= TASKS * 2 * 3
    assert missed_meter.get("woken_event", 0) == 0
    print(
        f"ADR-798 A1 load figure: {TASKS} tasks waiting {MINUTES} min for CI of {JOBS} jobs -"
        f" polling every {POLL_S:.0f} s (ADR-798): {before} requests; waiting with webhooks: {hooked};"
        f" waiting, no delivery came: {missed}; wakes {meter}"
    )


def test_the_textfile_shows_fallbacks_and_webhook_counts() -> None:
    meter = quota.Meter()
    meter.fallback("GET /repos/{r}/pulls/*")
    meter.webhook("events", 3)
    found = quota.sample(meter, {})
    metrics = {metric.name: metric for metric in _github(_snapshot(found))}
    assert "agent_runner_github_fallback_reads_total" in metrics
    assert "agent_runner_github_webhook_total" in metrics


def _snapshot(found: quota.Sample) -> Any:
    @dataclass
    class Snap:
        github: quota.Sample

    return Snap(found)
