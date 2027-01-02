"""U-RUN-quota (05-runner.md section 10.6a): a report about a login is stored for that login or not at all, one that
could not be stored is made again, and the wait after an own login of the platform is set once, when it ends. One rule
for every login of both programs, in the scenes of `test_passing_renewal_failures`."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.credentials import cache, subscriptions
from agent_runner.login import unattended
from agent_runner.orgs.db import session
from agent_runner.quota import addresses, need, refusals, unopened
from agent_runner.quota.own_logins import NEVER, RETRY_S
from agent_runner.quota.renewal import RETRY_S as PAUSE_S
from agent_runner.quota.subscription import POLL_S, SubscriptionPoller
from agent_runner.sync.runtime import SyncRuntime

from ..credentials.kit import ALICE, WALL
from ..credentials.subscription_kit import KIND, PROGRAM_KIND
from .test_addresses import AddressHub, state_of
from .test_login_refusals import DENIED, EDITED, OWN_LOGIN, login_ticks, own_login, own_logins, ticks
from .test_need import MAILBOX, settled
from .test_passing_renewal_failures import (
    EVERY_LOGIN,
    NOW,
    PRIMARY,
    USAGE_URL,
    Provider,
    Scene,
    login_of,
    refuse,
    reported,
    run,
)
from .test_program_quota import quota_items

WAITING = "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"


@EVERY_LOGIN
@pytest.mark.parametrize("version", [2, 1], ids=["next-version", "created-again"])
@pytest.mark.parametrize("answer", ["401", "windows"])
def test_no_login_takes_the_place_of_the_reported_one_before_the_report_is_stored(
    store_dsn: str, kind: str, owner: str, answer: str, version: int
) -> None:
    """The owner logs in again after the login was compared with the cache and before its item is in the outbox: the
    device caches the new login only after the transaction of the item, and reads it at the next tick - also one that
    was removed and stored again under the ID and the version of the reported one."""

    async def body(scene: Scene, provider: Provider) -> None:
        stores = SyncRuntime.enqueue
        caching: list[asyncio.Task[None]] = []
        early: list[bool] = []

        async def storing(sync: SyncRuntime, conn: Any, item_kind: str, item: Mapping[str, object]) -> int:
            if item_kind == "quota" and not caching:
                scene.store_login(login_of(kind, "new"), version)
                caching.append(asyncio.create_task(scene.notice()))
                while not caching[0].done() and not await scene.env.rows(WAITING):
                    await asyncio.sleep(0.01)
                early.append(caching[0].done())
            return await stores(sync, conn, item_kind, item)

        provider.refused = {"access-0"} if answer == "401" else set()
        provider.renewals.append(DENIED)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SyncRuntime, "enqueue", storing)
            await asyncio.wait_for(scene.tick(NOW), 30)
        assert early == [False]
        await asyncio.wait_for(caching[0], 30)
        first = (await quota_items(scene.env))[0]
        assert ("windows" in first, "need" in first) == (answer == "windows", answer == "401")
        async with session(scene.env.pool) as conn:
            newest = scene.hub.served[scene.id].record["sig"]
            assert await subscriptions.stands(conn, owner, (scene.id, version, newest), primary=scene.primary)
        await scene.tick(NOW + 1)
        assert provider.reads == ["access-0", "access-new"]

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_the_address_nobody_names_is_never_said_of_the_login_stored_again_before_the_reading(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The address round judges the login of a record nobody names, and before the readings of the same round the device
    caches another one with an address, under the same ID and version. It waits for the address round of its own, for
    either program."""
    takes = {"subscriptions": {"api": need.API, "outcomes": True, "addresses": True}}

    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(403)))

    async def body(scene: Scene, provider: Provider) -> None:
        context, routes = scene.env.context, AddressHub(scene.hub)
        provider.refused, scene.addresses = set(), True
        routes.due[scene.id] = []
        routes.owner_due.add(scene.id)
        writer = addresses.AddressWriter(context, usage_url=USAGE_URL, client=client)
        await scene.notice()
        await writer.tick(takes, [owner], NOW)
        assert need.unnamed(context) == {owner: {scene.id: state_of(scene.hub, scene.id)}}
        scene.store_login({**login_of(kind, "new"), "email": EDITED}, 1)
        await scene.notice()
        await scene.tick(NOW)
        assert await scene.causes() == []
        assert (provider.reads, await scene.items()) == ([], [])
        await writer.tick(takes, [owner], NOW + 30)
        assert need.unnamed(context) == {owner: {}}
        await scene.tick(NOW + 30)
        assert provider.reads == ["access-new"]
        assert (await scene.causes(), (True, None) in await scene.items()) == ([], True)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("silent", [False, True], ids=["hub-answers", "hub-silent"])
def test_a_new_login_is_judged_and_measured_in_one_round(
    store_dsn: str, kind: str, owner: str, *, silent: bool
) -> None:
    """The wait for the address round costs a new login no time, also while the hub gives no list of the addresses."""
    takes = {"subscriptions": {"api": need.API, "outcomes": True, "addresses": True}}

    async def body(scene: Scene, provider: Provider) -> None:
        context, routes = scene.env.context, AddressHub(scene.hub)
        provider.refused, scene.addresses = set(), True
        routes.due[scene.id] = []
        writer = addresses.AddressWriter(context, usage_url=USAGE_URL)
        await scene.notice()
        await writer.tick(takes, [owner], NOW)
        await scene.tick(NOW)
        assert provider.reads == ["access-0"]
        scene.store_login(login_of(kind, "new"), 2)
        await scene.notice()
        if silent:
            routes.listing = lambda _owner: (503, {"error": "unavailable"})  # type: ignore[assignment, method-assign]
        await writer.tick(takes, [owner], NOW + 5)
        await scene.tick(NOW + 5)
        assert provider.reads == ["access-0", "access-new"]

    run(store_dsn, kind, owner, body)


def test_a_replacement_that_does_not_open_never_inherits_the_failures_of_the_login_before_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's cache changes after the round chose the login and before it is opened: another one of the same
    version, sealed for a key this device does not hold. The former one had failed for long enough to be reported."""
    begins = SubscriptionPoller._begin

    async def body(scene: Scene, provider: Provider) -> None:
        context = scene.env.context
        failing = unopened._failing(context)
        provider.refused, scene.claims = set(), True
        failing[scene.id] = unopened.Failing(state_of(scene.hub, scene.id), NOW - unopened.AFTER_S)

        async def begin(poller: SubscriptionPoller, polled: str) -> subscriptions.Subscription | None:
            if scene.hub.served[scene.id].record["header"]["epoch"] == 1:
                scene.store_login(login_of(PRIMARY, "new"), 1, epoch=2)
                await scene.notice()
            return await begins(poller, polled)

        monkeypatch.setattr(SubscriptionPoller, "_begin", begin)
        await scene.tick(NOW)
        assert (provider.reads, await reported(scene)) == ([], [])
        assert failing == {scene.id: unopened.Failing(state_of(scene.hub, scene.id), NOW)}
        await scene.tick(NOW + POLL_S)
        assert [(item["subscription_id"], item["unopened"]) for item in await reported(scene)] == [(scene.id, 1)]

    run(store_dsn, PRIMARY, ALICE, body)


@EVERY_LOGIN
@pytest.mark.parametrize("why", ["refused", "closed"])
def test_a_failure_that_ended_before_its_report_is_stored_is_not_sent(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, owner: str, why: str
) -> None:
    """The report is due, and before it is stored this device reads another login of the record."""
    stores = session

    async def body(scene: Scene, _provider: Provider) -> None:
        context, desired = scene.env.context, {"subscriptions": {"api": scene.api, "renewal_claims": True}}
        scene.store_login(login_of(kind, "1"), 2, epoch=1 if why == "refused" else 2)
        if why == "refused":
            refuse(scene, "signature_invalid")
        with contextlib.suppress(cache.RecordRefused):
            await scene.notice()
        login = (scene.id, *state_of(scene.hub, scene.id))
        failing = unopened._failing(context)
        failing[scene.id] = unopened.Failing(login[1:], NOW - unopened.AFTER_S)

        @contextlib.asynccontextmanager
        async def meanwhile(pool: Any) -> AsyncIterator[Any]:
            scene.store_login(login_of(kind, "new"), 3)
            await scene.notice()
            async with stores(pool) as conn:
                yield conn

        monkeypatch.setattr(unopened, "store_session", meanwhile)
        if why == "refused":
            await unopened.refused(context, desired, {owner}, NOW)
        else:
            await unopened.failed(context, desired, owner=owner, login=login, primary=scene.primary, now=NOW)
        assert (await reported(scene), failing, cache.refused(context)) == ([], {}, {})
        assert scene.hub.served[scene.id].record["header"]["version"] == 3  # the report was due

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize("version", [3, 2, 1], ids=["next-version", "same-version", "lower-version"])
@pytest.mark.parametrize("primary", [True, False], ids=["owner-read", "id-read"])
def test_a_copy_that_is_behind_lets_no_report_about_the_former_login_through(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, version: int, primary: bool
) -> None:
    """A primary record is cached under its owner and by its ID. Only the owner's copy is replaced right before the
    report is stored: the other one still holds the login that failed, whichever of the two was read."""
    stores = session

    async def body(scene: Scene, _provider: Provider) -> None:
        context, desired = scene.env.context, {"subscriptions": {"api": scene.api, "renewal_claims": True}}
        scene.store_login(login_of(PRIMARY, "1"), 2, epoch=2)
        await scene.notice()
        await subscriptions.fetch(context, scene.id)
        login = (scene.id, *state_of(scene.hub, scene.id))
        failing = unopened._failing(context)

        async def report() -> list[Any]:
            failing[scene.id] = unopened.Failing(login[1:], NOW - unopened.AFTER_S)
            await unopened.failed(context, desired, owner=ALICE, login=login, primary=primary, now=NOW)
            return await reported(scene)

        @contextlib.asynccontextmanager
        async def meanwhile(pool: Any) -> AsyncIterator[Any]:
            new = login_of(PRIMARY, "new")
            scene.hub.add(new, owner=ALICE, primary=True, version=version, record_id=scene.id, ts=WALL + 1)
            await scene.notice()
            async with stores(pool) as conn:
                yield conn

        with monkeypatch.context() as patch:
            patch.setattr(unopened, "store_session", meanwhile)
            assert (await report(), failing) == ([], {})
        async with session(scene.env.pool) as conn:
            copy = await subscriptions.cached(conn, scene.id)
            assert copy is not None
            assert copy.login == login  # the copy by ID alone would have let it through
        await subscriptions.fetch(context, scene.id)
        login = (scene.id, *state_of(scene.hub, scene.id))
        assert [item["unopened"] for item in await report()] == [version]  # both hold it: the report was due

    run(store_dsn, PRIMARY, ALICE, body)


@pytest.mark.parametrize("version", [3, 2, 1], ids=["next-version", "same-version", "lower-version"])
@pytest.mark.parametrize("left", [False, True], ids=["held", "left"])
def test_a_reading_of_the_owners_copy_is_dropped_once_the_copy_by_id_is_newer(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, version: int, left: bool
) -> None:
    """The first program caches its primary record twice. Right before the reading is stored only the copy by ID gets
    the login that replaced the measured one, and it may have left that cache again: the hub would count the reading
    for that one, so it is not sent."""
    stores = SubscriptionPoller.enqueue

    async def body(scene: Scene, provider: Provider) -> None:
        context, provider.refused = scene.env.context, set()
        scene.store_login(login_of(PRIMARY, "0"), 2)
        await scene.notice()

        async def enqueue(poller: SubscriptionPoller, item: dict[str, Any], read: int | None = None) -> bool:
            new = login_of(PRIMARY, "new")
            scene.hub.add(new, owner=ALICE, primary=True, version=version, record_id=scene.id, ts=WALL + 1)
            await subscriptions.fetch(context, scene.id)
            if left:
                assert await subscriptions.purge(context, scene.id)
            return await stores(poller, item, read)

        with monkeypatch.context() as patch:
            patch.setattr(SubscriptionPoller, "enqueue", enqueue)
            await scene.tick(NOW)
        assert (provider.reads, await scene.items()) == (["access-0"], [])
        assert f"item_dropped owner={ALICE}" in scene.env.log()
        async with session(scene.env.pool) as conn:
            own = await cache.cached(conn, ALICE, KIND)
        assert own is not None
        assert own[0] == 2  # the owner's copy alone would have let it through
        await scene.notice()
        await scene.tick(NOW + 1)
        assert (provider.reads, await scene.items()) == (["access-0", "access-new"], [(True, None)])

    run(store_dsn, PRIMARY, ALICE, body)


@EVERY_LOGIN
@pytest.mark.parametrize("at", [-10.0, 0.0], ids=["clock-behind", "same-millisecond"])
def test_a_login_stored_again_after_a_seen_removal_is_measured_whatever_clock_signed_it(
    store_dsn: str, kind: str, owner: str, at: float
) -> None:
    """The device read the removal of version 2. Then the owner stores the record again, on a device whose clock is
    behind: the login is valid, so its reading is sent and not dropped until its next version."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        scene.store_login(login_of(kind, "0"), 2)
        await scene.notice()
        del scene.hub.served[scene.id]
        scene.env.hub.records.pop((owner, scene.record_kind), None)
        await scene.notice()
        again: dict[str, Any] = {"owner": owner, "kind": scene.record_kind, "primary": scene.primary}
        scene.hub.add(login_of(kind, "new"), version=1, record_id=scene.id, ts=WALL + at, **again)
        await scene.notice()
        await scene.tick(NOW)
        assert provider.reads == ["access-new"]
        # the second program's renewer says once by an item of its own that a record needs nothing
        nothing = [(False, None)] if scene.record_kind == PROGRAM_KIND else []
        assert await scene.items() == [(True, None), *nothing]

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("why", ["refused", "signed-out"])
def test_a_need_whose_report_could_not_be_stored_is_reported_again(
    store_dsn: str, kind: str, owner: str, why: str
) -> None:
    """The need stays the same: it is reported with the next try, and once it is stored not again."""
    login = login_of(kind, "0")
    if why == "signed-out":
        del login["token"], login["refresh_token"]
        login["relogin"] = "renewal_refused"

    async def body(scene: Scene, provider: Provider) -> None:
        stores, lost = SyncRuntime.enqueue, [0]

        async def losing(sync: SyncRuntime, conn: Any, item_kind: str, item: Mapping[str, object]) -> int:
            if item_kind == "quota" and not lost[0]:
                lost[0] += 1
                raise RuntimeError("the store is away")
            return await stores(sync, conn, item_kind, item)

        provider.renewals.append(DENIED)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SyncRuntime, "enqueue", losing)
            with contextlib.suppress(RuntimeError):  # the task `quota` logs it and goes on with the next round
                await scene.tick(NOW)
        assert lost == [1]
        await ticks(scene, NOW + 30, int(POLL_S) + 300, 30)
        assert await scene.causes() == ["renewal_failed"]
        assert provider.asked == (1 if why == "refused" else 0)

    run(store_dsn, kind, owner, body, login=login)


async def cancelled(scene: Scene, provider: Provider, elapsed: list[float]) -> float:
    """An own login that is cancelled 500 s after its start, the time of which is returned; no round took it yet."""

    runs = asyncio.Event()

    async def endless(_context: Any, _item: Any) -> str:
        runs.set()
        await asyncio.Event().wait()
        return unattended.RENEWED

    poller, started = own_logins(scene), NOW
    provider.broken = DENIED
    poller.login, poller.clock = endless, lambda: elapsed[0]
    for at in (NOW, NOW + 30):
        # the second program's round starts it with the refusal, the first program's a round later
        if not poller.logins:
            started = at
            await scene.tick(at)
    await asyncio.wait_for(runs.wait(), 10)
    [(_version, task)] = poller.logins.values()
    elapsed[0] += 500
    task.cancel()
    await asyncio.sleep(0)
    assert task.cancelled()
    return started + 500


@OWN_LOGIN
@pytest.mark.parametrize("lost", [0, 1, 2], ids=["kept", "first-write-lost", "two-writes-lost"])
def test_no_own_login_follows_a_cancelled_one(store_dsn: str, kind: str, owner: str, lost: int) -> None:
    """Nobody knows whether it met a check for humans. The login is taken by a round only 100 s after its end or later,
    and the writes of it fail `lost` times."""

    async def body(scene: Scene, provider: Provider) -> None:
        poller, elapsed, writes, keeps = own_logins(scene), [0.0], [0], refusals.own_login_failed

        async def losing(*args: Any) -> None:
            writes[0] += 1
            if writes[0] <= lost:
                raise RuntimeError("the store is away")
            await keeps(*args)

        end = await cancelled(scene, provider, elapsed)
        await settled(poller)
        elapsed[0] += 400
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(refusals, "own_login_failed", losing)
            for failing in range(lost + 1):
                with contextlib.suppress(RuntimeError):  # what the first program's poller lets through
                    await scene.tick(end + 100 + PAUSE_S * failing)
        assert writes[0] == lost + 1
        assert poller.failed[scene.id] == (1, unattended.LOGIN_FAILED, NEVER)
        assert (poller.logins, poller.broken) == ({}, {})
        [(at, retry_at)] = await scene.env.rows(
            "SELECT failed_at, retry_at FROM runner.login_refusal WHERE failed_version = 1"
        )
        assert (at.timestamp(), retry_at.timestamp()) == (end, NEVER)
        scene.start()
        again = own_login(scene, [unattended.RENEWED])
        for after in (*RETRY_S, 7 * 86_400):
            await login_ticks(scene, end + after + 60, 60)
        assert again == []

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
def test_a_round_in_the_moment_an_own_login_is_cancelled_leaves_it_to_the_next_one(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The task is cancelled and its end not yet noted: the round takes nothing, the next one the noted end."""

    async def body(scene: Scene, provider: Provider) -> None:
        poller = own_logins(scene)
        end = await cancelled(scene, provider, [0.0])
        assert not await poller.ended(SimpleNamespace(id=scene.id), end)
        assert (list(poller.logins), poller.failed) == ([scene.id], {})
        await settled(poller)
        await scene.tick(end + 100)
        assert poller.failed[scene.id] == (1, unattended.LOGIN_FAILED, NEVER)

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})
