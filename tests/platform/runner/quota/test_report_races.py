"""U-RUN-quota (05-runner.md section 10.6a): a report about a login is stored for that login or not at all, one that
could not be stored is made again, and the wait after an own login of the platform is set once, when it ends. One rule
for every login of both programs, in the scenes of `test_passing_renewal_failures`."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.credentials import subscriptions
from agent_runner.login import unattended
from agent_runner.orgs.db import session
from agent_runner.quota import addresses, need, refusals
from agent_runner.quota.own_logins import RETRY_S
from agent_runner.quota.renewal import RETRY_S as PAUSE_S
from agent_runner.quota.subscription import POLL_S
from agent_runner.sync.runtime import SyncRuntime

from ..credentials.subscription_kit import KIND
from .test_addresses import AddressHub, state_of
from .test_login_refusals import DENIED, EDITED, OWN_LOGIN, login_ticks, own_login, own_logins, ticks
from .test_need import MAILBOX, settled
from .test_passing_renewal_failures import EVERY_LOGIN, NOW, USAGE_URL, Provider, Scene, login_of, run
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
            assert await subscriptions.stands(conn, owner, (scene.id, version, newest))
        await scene.tick(NOW + 1)
        assert provider.reads == ["access-0", "access-new"]

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_the_address_nobody_names_is_never_said_of_the_login_stored_again_before_the_reading(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The address round judges the login of a record nobody names, and before the readings of the same round the device
    caches another one with an address, under the same ID and version. It waits for the address round of its own."""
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
        if scene.record_kind == KIND:  # its readings carry the need; the second program's never do and wait for nothing
            assert (provider.reads, await scene.items()) == ([], [])
        await writer.tick(takes, [owner], NOW + 30)
        assert need.unnamed(context) == {owner: {}}
        await scene.tick(NOW + 30)
        assert provider.reads == ["access-new"]
        assert (await scene.causes(), (True, None) in await scene.items()) == ([], True)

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

    async def endless(_context: Any, _item: Any) -> str:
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
    await asyncio.sleep(0)
    [(_version, task)] = poller.logins.values()
    elapsed[0] += 500
    task.cancel()
    await asyncio.sleep(0)
    assert task.cancelled()
    return started + 500


@OWN_LOGIN
@pytest.mark.parametrize("lost", [0, 1, 2], ids=["kept", "first-write-lost", "two-writes-lost"])
def test_the_next_own_login_counts_from_the_end_of_a_cancelled_one(
    store_dsn: str, kind: str, owner: str, lost: int
) -> None:
    """The login is taken by a round only 100 s after its end or later, and the writes of it fail `lost` times."""

    async def body(scene: Scene, provider: Provider) -> None:
        poller, elapsed, writes, keeps = own_logins(scene), [0.0], [0], refusals.own_login_failed

        async def losing(*args: Any) -> None:
            writes[0] += 1
            if writes[0] <= lost:
                raise RuntimeError("the store is away")
            await keeps(*args)

        end = await cancelled(scene, provider, elapsed)
        retry_at = end + RETRY_S[unattended.LOGIN_FAILED]
        await settled(poller)
        elapsed[0] += 400
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(refusals, "own_login_failed", losing)
            for failing in range(lost + 1):
                with contextlib.suppress(RuntimeError):  # what the first program's poller lets through
                    await scene.tick(end + 100 + PAUSE_S * failing)
        assert writes[0] == lost + 1
        assert poller.failed[scene.id] == (1, unattended.LOGIN_FAILED, retry_at)
        assert (poller.logins, poller.broken) == ({}, {})
        [(kept,)] = await scene.env.rows("SELECT retry_at FROM runner.login_refusal WHERE failed_version = 1")
        assert kept.timestamp() == retry_at
        scene.start()
        again = own_login(scene, [unattended.RENEWED])
        await login_ticks(scene, retry_at - 61, 60)
        assert again == []
        await login_ticks(scene, retry_at)
        assert again == [scene.id]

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
        assert poller.failed[scene.id] == (1, unattended.LOGIN_FAILED, end + RETRY_S[unattended.LOGIN_FAILED])

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})
