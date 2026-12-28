"""U-RUN-quota (05-runner.md section 10.6a): a report about a login is stored for that login or not at all, one that
could not be stored is made again, and the wait after an own login of the platform is set once, when it ends. One rule
for every login of both programs, in the scenes of `test_passing_renewal_failures`."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from typing import Any

import pytest

from agent_runner.credentials import subscriptions
from agent_runner.login import unattended
from agent_runner.orgs.db import session
from agent_runner.quota import refusals
from agent_runner.quota.further import RETRY_S
from agent_runner.quota.subscription import POLL_S
from agent_runner.sync.runtime import SyncRuntime

from ..credentials.subscription_kit import KIND
from .test_login_refusals import DENIED, OWN_LOGIN, login_ticks, own_login, ticks
from .test_need import MAILBOX, settled
from .test_passing_renewal_failures import EVERY_LOGIN, NOW, Provider, Scene, login_of, run
from .test_program_quota import quota_items

WAITING = "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"


@EVERY_LOGIN
@pytest.mark.parametrize("answer", ["401", "windows"])
def test_no_login_takes_the_place_of_the_reported_one_before_the_report_is_stored(
    store_dsn: str, kind: str, owner: str, answer: str
) -> None:
    """The owner logs in again after the login was compared with the cache and before its item is in the outbox: the
    device caches the new login only after the transaction of the item, and reads it at the next tick."""

    async def body(scene: Scene, provider: Provider) -> None:
        stores = SyncRuntime.enqueue
        caching: list[asyncio.Task[None]] = []
        early: list[bool] = []

        async def storing(sync: SyncRuntime, conn: Any, item_kind: str, item: Mapping[str, object]) -> int:
            if item_kind == "quota" and not caching:
                scene.store_login(login_of(kind, "new"), 2)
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
            assert await subscriptions.stands(conn, owner, scene.id, 2)
        await scene.tick(NOW + 1)
        assert provider.reads == ["access-0", "access-new"]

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


END = NOW + 30 + 500
"""The end of the own login `cancelled` cancels."""
RETRY_AT = END + RETRY_S[unattended.LOGIN_FAILED]


async def cancelled(scene: Scene, provider: Provider, elapsed: list[float]) -> None:
    """An own login that started at `NOW + 30` and is cancelled at `END`; no round took it yet."""

    async def endless(_context: Any, _item: Any) -> str:
        await asyncio.Event().wait()
        return unattended.RENEWED

    provider.broken = DENIED
    scene.further.login, scene.further.clock = endless, lambda: elapsed[0]
    await scene.tick(NOW)
    await scene.tick(NOW + 30)  # starts the login
    [(_version, task)] = scene.further.logins.values()
    elapsed[0] = 500
    task.cancel()
    await asyncio.sleep(0)
    assert task.cancelled()


@OWN_LOGIN
@pytest.mark.parametrize("lost", [0, 1, 2], ids=["kept", "first-write-lost", "two-writes-lost"])
def test_the_next_own_login_counts_from_the_end_of_a_cancelled_one(store_dsn: str, owner: str, lost: int) -> None:
    """The login is taken by a round only 200 s after its end or later, and the writes of it fail `lost` times."""

    async def body(scene: Scene, provider: Provider) -> None:
        elapsed, writes, keeps = [0.0], [0], refusals.own_login_failed

        async def losing(*args: Any) -> None:
            writes[0] += 1
            if writes[0] <= lost:
                raise RuntimeError("the store is away")
            await keeps(*args)

        await cancelled(scene, provider, elapsed)
        await settled(scene.further)
        elapsed[0] = 900
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(refusals, "own_login_failed", losing)
            for failing in range(lost):
                with pytest.raises(RuntimeError):
                    await scene.tick(END + 200 + 30 * failing)
            await scene.tick(END + 300)
        assert writes[0] == lost + 1
        assert scene.further.failed[scene.id] == (1, unattended.LOGIN_FAILED, RETRY_AT)
        assert (scene.further.logins, scene.further.broken) == ({}, {})
        [(kept,)] = await scene.env.rows("SELECT retry_at FROM runner.login_refusal WHERE failed_version = 1")
        assert kept.timestamp() == RETRY_AT
        scene.start()
        again = own_login(scene, [unattended.RENEWED])
        await login_ticks(scene, RETRY_AT - 61, 60)
        assert again == []
        await login_ticks(scene, RETRY_AT)
        assert again == [scene.id]

    run(store_dsn, KIND, owner, body, login={**login_of(KIND, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
def test_a_round_in_the_moment_an_own_login_is_cancelled_leaves_it_to_the_next_one(store_dsn: str, owner: str) -> None:
    """The task is cancelled and its end not yet noted: the round takes nothing, the next one the noted end."""

    async def body(scene: Scene, provider: Provider) -> None:
        await scene.notice()
        async with session(scene.env.pool) as conn:
            [item] = await subscriptions.cached_of(conn, owner)
        await cancelled(scene, provider, [0.0])
        await scene.further.harvest(item, END)
        assert (list(scene.further.logins), scene.further.failed) == ([scene.id], {})
        await settled(scene.further)
        await scene.tick(END + 300)
        assert scene.further.failed[scene.id] == (1, unattended.LOGIN_FAILED, RETRY_AT)

    run(store_dsn, KIND, owner, body, login={**login_of(KIND, "0"), "mailbox": MAILBOX})
