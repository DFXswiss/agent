"""U-RUN-credentials (KOR-69): Claude subscription records fetched by ID and listed per owner, verified like every
record of the owner, cached without rollback, purged on `404` or when the list no longer names them, written by a
login of this device (keeping name, note and use) and re-sealed under the newest epoch (ADR-090 sections 1 and 2,
03-api.md section 6.1)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.credentials import addresses, cache, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.credentials.hints import HANDLERS as HINTS
from agent_runner.credentials.reconcile import STEPS
from agent_runner.crypto.ids import uuid7
from agent_runner.orgs import audit
from agent_runner.quota.reader import QuotaOptions
from agent_runner.sessions import service as session_service
from agent_runner.sync.http import HubRefusal, HubTransportError

from .identity_kit import ORG_A
from .kit import ALICE, BOB, WALL, Env, Stored, ck, kit_env, make_record, ms, opened_addresses, seal_request
from .subscription_kit import EVERY_KIND, KIND, PROGRAM_KIND, Served, SubscriptionHub, subscription_body

Body = Callable[[Env, SubscriptionHub], Awaitable[None]]


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await body(env, SubscriptionHub(env.hub).install())

    asyncio.run(main())


def _login_request(env: Env, user: str = "alice") -> str:
    return env.hub.add_request(seal_request("claude.login", {"mode": "manual"}, user=user))


def test_a_record_is_verified_cached_opened_and_purged(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record_id = hub.add(subscription_body(name="Team"), owner=ALICE)
        found = await subscriptions.fetch(env.context, record_id)
        assert found is not None
        assert (found.id, found.owner, found.primary, found.version, found.epoch) == (record_id, ALICE, False, 1, 1)
        async with subscriptions.opened(env.context, found) as opened:
            assert opened["name"] == "Team"
            kept = opened
        assert kept == {}
        async with env.pool.connection() as conn:
            assert await subscriptions.cached(conn, record_id) == found
            assert await subscriptions.cached_of(conn, ALICE) == [found]
        del hub.served[record_id]
        assert await subscriptions.fetch(env.context, record_id) is None
        async with env.pool.connection() as conn:
            assert await subscriptions.cached(conn, record_id) is None
        assert await subscriptions.purge(env.context, record_id) is False
        assert f"runner.subscriptions purged id={record_id}" in env.log()
        hub.refusals[record_id] = (403, {"error": "forbidden"})
        with pytest.raises(HubRefusal):
            await subscriptions.fetch(env.context, record_id)

    run(store_dsn, body)


def test_a_refused_record_is_not_cached_and_audited(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        # the header names another record
        other = hub.add(subscription_body(), owner=ALICE)
        record_id = "01930099-0000-7000-8000-000000000099"
        hub.served[record_id] = hub.served[other]
        with pytest.raises(RecordRefused, match="header_invalid"):
            await subscriptions.fetch(env.context, record_id)
        # the answer names no owner or no primary mark
        for answer in ({"owner_id": "x", "primary": False}, {"owner_id": ALICE, "primary": "no"}):
            hub.refusals[other] = (200, {**answer, "record": hub.served[other].record})
            with pytest.raises(RecordRefused, match="header_invalid"):
                await subscriptions.fetch(env.context, other)
        del hub.refusals[other]
        # a rollback below the cached version
        newer = hub.add(subscription_body(), owner=ALICE, version=2, record_id=other)
        assert (await subscriptions.fetch(env.context, newer)) is not None
        hub.add(subscription_body(), owner=ALICE, version=1, record_id=other)
        with pytest.raises(RecordRefused, match="version_conflict"):
            await subscriptions.fetch(env.context, other)
        assert f"record_refused id={other} code=version_conflict" in env.log()
        assert [item["action"] for item in await env.audits()].count("runner.inbound_rejected") == 4

    run(store_dsn, body)


def test_the_list_fetches_new_versions_and_purges_gone_records(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        first = hub.add(subscription_body(), owner=ALICE)
        second = hub.add(subscription_body(), owner=ALICE)
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        async with env.pool.connection() as conn:
            assert sorted(item.id for item in await subscriptions.cached_of(conn, ALICE)) == sorted([first, second])
        hub.asked.clear()
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        assert hub.asked == []  # nothing newer
        del hub.served[first]
        hub.add(subscription_body(), owner=ALICE, version=2, record_id=second)
        hub.refusals[second] = (403, {"error": "forbidden"})
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        assert f"fetch_failed id={second} error=HubRefusal code=forbidden" in env.log()
        async with env.pool.connection() as conn:
            assert [item.id for item in await subscriptions.cached_of(conn, ALICE)] == [second]
        del hub.refusals[second]
        # a list naming another owner is unusable; a refused list and a transport error purge nothing
        hub.raw_lists[ALICE] = {"subscriptions": [{"id": second, "owner_id": BOB, "version": 1}]}
        assert await subscriptions.sync_owner(env.context, ALICE) is False
        del hub.raw_lists[ALICE]
        hub.list_refusals[ALICE] = (404, {"error": "not_found"})
        assert await subscriptions.sync_owner(env.context, ALICE) is False
        assert f"list_failed owner={ALICE} error=HubRefusal" in env.log()
        async with env.pool.connection() as conn:
            assert [item.id for item in await subscriptions.cached_of(conn, ALICE)] == [second]

    run(store_dsn, body)


@pytest.mark.parametrize("signatures", [True, False], ids=["signed", "older-hub"])
def test_a_primary_record_stored_again_at_the_same_version_is_fetched_by_its_id_too(
    store_dsn: str, signatures: bool
) -> None:
    """The signature in the list tells that the copy by the ID is outdated. The list of an older hub names none: there
    the login read as the owner's primary one tells it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        hub.signatures = signatures
        await env.add_ck()
        record = hub.add(subscription_body(), owner=ALICE, primary=True)
        await cache.fetch(env.context, ALICE, KIND)
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        hub.add(subscription_body("double-subscription-token-2"), owner=ALICE, primary=True, record_id=record)
        hub.asked.clear()
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        assert hub.asked == ([record] if signatures else [])
        await cache.fetch(env.context, ALICE, KIND)
        for _ in range(2):
            assert await subscriptions.sync_owner(env.context, ALICE) is True
            assert hub.asked == [record]
        async with env.pool.connection() as conn:
            found = await subscriptions.cached(conn, record)
        assert found is not None
        assert found.record == hub.served[record].record

    run(store_dsn, body)


@pytest.mark.parametrize("later", [True, False])
def test_a_primary_record_stored_again_at_a_lower_version_is_fetched_by_its_id_too(store_dsn: str, later: bool) -> None:
    """The device read once that the primary record is gone, then the new one; the copy by its ID is the former login,
    and its version does not refuse the new one when that one was signed `later`. Without that proof the copy by ID
    stays: the lower version may be a former one."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = hub.add(subscription_body(), owner=ALICE, primary=True, version=3)
        await cache.fetch(env.context, ALICE, KIND)
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        del env.hub.records[(ALICE, KIND)]
        assert await cache.fetch(env.context, ALICE, KIND) is None
        former, ts = hub.served[record].record, WALL + 1 if later else WALL
        hub.add(subscription_body("double-subscription-token-2"), owner=ALICE, primary=True, record_id=record, ts=ts)
        await cache.fetch(env.context, ALICE, KIND)
        hub.asked.clear()
        for rounds in (1, 2):
            assert await subscriptions.sync_owner(env.context, ALICE) is True
            assert hub.asked == [record] * (1 if later else rounds)  # a refused one is asked for with every list
        async with env.pool.connection() as conn:
            found = await subscriptions.cached(conn, record)
        assert found is not None
        assert (found.version, found.record) == ((1, hub.served[record].record) if later else (3, former))
        assert (f"record_refused id={record} code=version_conflict" in env.log()) is not later

    run(store_dsn, body)


@pytest.mark.parametrize(("former", "present"), [(1, 1), (3, 1), (1, 2)])
@pytest.mark.parametrize("behind", ["owner", "id"])
def test_one_list_brings_both_copies_of_a_primary_record_to_the_login_the_hub_holds(
    store_dsn: str, former: int, present: int, behind: str
) -> None:
    """The device read the new login under one of the record's two keys only, and no other notice of the change comes;
    `behind` names the copy that is still the former login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = hub.add(subscription_body(), owner=ALICE, primary=True, version=former)
        await cache.fetch(env.context, ALICE, KIND)
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        login = subscription_body("double-subscription-token-2")
        hub.add(login, owner=ALICE, primary=True, version=present, record_id=record, ts=WALL + 1)
        if behind == "id":
            await cache.fetch(env.context, ALICE, KIND)
        else:
            await subscriptions.fetch(env.context, record)
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        wanted = subscriptions.state_of(present, hub.served[record].record)
        async with env.pool.connection() as conn:
            found = await subscriptions.cached(conn, record)
            assert found is not None
            assert found.state == wanted
            assert await cache.login_of(conn, ALICE, KIND) == (record, *wanted)
        before = len(env.hub.requests)
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        assert len(env.hub.requests) == before + 1  # the list alone: nothing is read again and again

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("owner", [ALICE, ORG_A])
def test_only_a_record_signed_later_takes_the_place_of_a_higher_version(store_dsn: str, owner: str, kind: str) -> None:
    """A record removed and stored again while the device was away begins at version 1 again. A former version, which a
    hub that was set back lists too, was signed earlier and never replaces the cached login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck(owner=owner)
        record = hub.add(subscription_body(), owner=owner, kind=kind, version=3)
        former = hub.served[record].record
        assert await subscriptions.sync_owner(env.context, owner, kind) is True
        for ts in (WALL - 1, WALL, WALL + 1):
            other = subscription_body("double-subscription-token-2")
            hub.add(other, owner=owner, kind=kind, record_id=record, ts=ts)
            hub.asked.clear()
            assert await subscriptions.held_at_hub(env.context, owner, record, kind) == subscriptions.STORED
            assert hub.asked == []  # a proof reads no record that may be refused each time
            assert await subscriptions.sync_owner(env.context, owner, kind) is True
            async with env.pool.connection() as conn:
                found = await subscriptions.cached(conn, record, kind)
            assert found is not None
            assert found.record == (hub.served[record].record if ts > WALL else former)
        assert env.log().count(f"record_refused id={record} code=version_conflict") == 2
        assert f"record_stored_again id={record} version=1" in env.log()

    run(store_dsn, body)


def _offer(hub: SubscriptionHub, record: str, kind: str, version: int, *, at: float, primary: bool) -> None:
    """The hub holds `version` of the record, signed `at` seconds after the first login."""
    body = subscription_body(f"double-subscription-token-{version}")
    hub.add(body, owner=ALICE, kind=kind, primary=primary, version=version, record_id=record, ts=WALL + at)


async def _read(env: Env, record: str, kind: str, *, primary: bool) -> int | None:
    """Read the record under its owner (`primary`) or by its ID; the version this device caches there then."""
    code = None
    try:
        await (cache.fetch(env.context, ALICE, kind) if primary else subscriptions.fetch(env.context, record, kind))
    except RecordRefused as refused:
        code = refused.code
    assert code in {None, "version_conflict"}
    async with env.pool.connection() as conn:
        if primary:
            own = await cache.cached(conn, ALICE, kind)
            return None if own is None else own[0]
        copy = await subscriptions.cached(conn, record, kind)
        return None if copy is None else copy.version


async def _stands(env: Env, login: subscriptions.Login, *, primary: bool) -> bool:
    async with env.pool.connection() as conn, conn.transaction():
        return await subscriptions.stands(conn, ALICE, login, primary=primary)


async def _held_twice(env: Env, hub: SubscriptionHub, record: str, kind: str) -> subscriptions.Login:
    """The login the hub holds, which both caches hold then, also of the second program: a further record on its way to
    the primary one."""
    assert await _read(env, record, kind, primary=True) is not None
    hub.served[record].primary = False
    assert await _read(env, record, kind, primary=False) is not None
    login = hub.served[record].record
    return record, int(login["header"]["version"]), login["sig"]


EITHER_CACHE = pytest.mark.parametrize("primary", [True, False], ids=["owner", "id"])


@EVERY_KIND
@EITHER_CACHE
def test_no_version_of_an_ended_generation_is_taken_again(store_dsn: str, kind: str, primary: bool) -> None:
    """The record was removed and stored again: from version 5 to 1. The former version 4 was signed before that login,
    so it is a rollback, although its number is higher - also after later versions, after the next reset and when only
    the store knows of the reset."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()

        async def then(version: int, at: float) -> int | None:
            _offer(hub, record, kind, version, at=at, primary=primary)
            return await _read(env, record, kind, primary=primary)

        assert [await then(5, 0), await then(1, 10)] == [5, 1]
        assert await then(4, -10) == 1
        assert await then(2, 20) == 2
        assert [await then(4, -10), await then(2, -20)] == [2, 2]
        assert await then(1, 30) == 1  # the second reset moves the start on
        assert [await then(2, 20), await then(4, -10)] == [1, 1]
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
            await conn.execute("DELETE FROM runner.subscription_cache")
        assert await then(4, -10) is None
        assert await then(2, 40) == 2

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("before", [[(1, 0.0)], [(5, 0.0), (1, 10.0)]], ids=["first", "second"])
@pytest.mark.parametrize("seen", [True, False], ids=["removal-seen", "removal-missed"])
def test_a_reset_to_the_version_held_begins_a_generation_as_well(
    store_dsn: str, kind: str, primary: bool, before: list[tuple[int, float]], seen: bool
) -> None:
    """The record was removed and stored again while version 1 was held. No version signed before that login is taken,
    neither one of the same version nor a higher one, and the removal need not have been read."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()

        async def then(version: int, at: float) -> tuple[int | None, bool]:
            """The version held after the hub offered this one, and whether it was refused."""
            refused = env.log().count("code=version_conflict")
            _offer(hub, record, kind, version, at=at, primary=primary)
            held = await _read(env, record, kind, primary=primary)
            return held, env.log().count("code=version_conflict") > refused

        for version, at in before:
            assert await then(version, at) == (version, False)
        if seen:
            del hub.served[record]
            env.hub.records.pop((ALICE, kind), None)
            assert await _read(env, record, kind, primary=primary) is None
        assert await then(1, 30) == (1, False)
        assert [await then(1, before[-1][1]), await then(4, 20)] == [(1, True), (1, True)]
        assert await then(2, 40) == (2, False)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_the_clocks_of_a_record_never_stored_again_are_not_compared(store_dsn: str, kind: str, primary: bool) -> None:
    """The next version was signed by a device whose clock is behind, also after a `404` that was none for good."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 5, at=0, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 5
        del hub.served[record]
        env.hub.records.pop((ALICE, kind), None)
        assert await _read(env, record, kind, primary=primary) is None
        for version, at in ((5, 0.0), (6, -10.0), (7, -20.0)):
            _offer(hub, record, kind, version, at=at, primary=primary)
            assert await _read(env, record, kind, primary=primary) == version
            assert await _stands(env, (record, version, hub.served[record].record["sig"]), primary=primary)
        assert await env.rows("SELECT 1 FROM runner.subscription_generation WHERE began IS NOT NULL") == []

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("asked", [True, False], ids=["owner-asked", "id-asked"])
def test_an_earlier_login_of_the_same_version_is_refused_without_a_known_reset(
    store_dsn: str, kind: str, primary: bool, asked: bool
) -> None:
    """The device sees the record for the first time after it was stored again, so it knows of no generation. The former
    version 1 is refused in either cache all the same, and the next write passes, also one a slower clock signed."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 1, at=10, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 1
        present = (record, 1, hub.served[record].record["sig"])
        _offer(hub, record, kind, 1, at=0, primary=asked)
        assert await _read(env, record, kind, primary=asked) == (1 if asked == primary else None)
        assert "code=version_conflict" in env.log()
        assert await _stands(env, present, primary=primary)
        _offer(hub, record, kind, 2, at=-10, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 2
        assert await env.rows("SELECT 1 FROM runner.subscription_generation WHERE began IS NOT NULL") == []

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_refused_login_begins_no_generation(store_dsn: str, kind: str, primary: bool) -> None:
    """The other cache is behind at version 5, and version 1 was signed after that one but before version 6, which this
    cache holds. It is refused there and leaves no start behind: the next version, signed by a slower clock, passes."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        for version, at, read in ((5, 0.0, not primary), (6, 20.0, primary)):
            _offer(hub, record, kind, version, at=at, primary=read)
            assert await _read(env, record, kind, primary=read) == version
        _offer(hub, record, kind, 1, at=10, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 6
        assert "code=version_conflict" in env.log()
        assert await env.rows("SELECT 1 FROM runner.subscription_generation WHERE began IS NOT NULL") == []
        _offer(hub, record, kind, 7, at=5, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 7

    run(store_dsn, body)


def test_an_earlier_login_answered_uncached_is_refused_as_well(store_dsn: str) -> None:
    """The primary record of the second program, asked for by its ID: the owner's copy is the later one."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, PROGRAM_KIND, 1, at=10, primary=True)
        assert await _read(env, record, PROGRAM_KIND, primary=True) == 1
        _offer(hub, record, PROGRAM_KIND, 1, at=0, primary=True)
        with pytest.raises(RecordRefused, match="version_conflict") as refused:
            await subscriptions.fetch(env.context, record, PROGRAM_KIND)
        assert refused.value.primary_of == ALICE

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("at", [-10.0, 0.0], ids=["clock-behind", "same-millisecond"])
def test_a_login_served_after_a_seen_removal_stands_whatever_clock_signed_it(
    store_dsn: str, kind: str, primary: bool, at: float
) -> None:
    """The device held none of the record any more, so what the hub serves then is the present login, and every report
    about it is stored, although its author's clock is behind the one of the login that left."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 5, at=0, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 5
        del hub.served[record]
        env.hub.records.pop((ALICE, kind), None)
        assert await _read(env, record, kind, primary=primary) is None
        for _read_again in range(2):
            _offer(hub, record, kind, 1, at=at, primary=primary)
            assert await _read(env, record, kind, primary=primary) == 1
            assert await _stands(env, (record, 1, hub.served[record].record["sig"]), primary=primary)

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("first", [True, False], ids=["owner-first", "id-first"])
def test_of_two_logins_signed_at_the_same_time_the_higher_version_is_kept_in_mind(
    store_dsn: str, kind: str, first: bool
) -> None:
    """The two caches hold versions 5 and 6 of one record, signed in the same millisecond, and both leave."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        for version, primary in ((5, True), (6, False)):
            _offer(hub, record, kind, version, at=0, primary=primary)
            assert await _read(env, record, kind, primary=primary) == version
        for primary in (first, not first):
            if primary:
                assert await cache.purge(env.context, ALICE, kind)
            else:
                assert await subscriptions.purge(env.context, record, kind)
        found = await env.rows("SELECT gone_version, gone_ts FROM runner.subscription_generation")
        assert found == [(6, ms(WALL))]

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_removal_the_device_saw_begins_a_generation_as_well(store_dsn: str, kind: str, primary: bool) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 5, at=0, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 5
        del hub.served[record]
        env.hub.records.pop((ALICE, kind), None)
        assert await _read(env, record, kind, primary=primary) is None
        for version, at in ((1, 10.0), (4, -10.0)):
            _offer(hub, record, kind, version, at=at, primary=primary)
            assert await _read(env, record, kind, primary=primary) == 1

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_write_of_this_device_keeps_the_start_of_the_generation(store_dsn: str, kind: str, primary: bool) -> None:
    """Its clock is behind the one that signed the login stored again: it signs no time before that one, so its own
    write is of the present generation, and the former version is refused after it too."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        record = uuid7()
        for version, at in ((5, 0.0), (1, 10.0)):
            _offer(hub, record, kind, version, at=at, primary=primary)
            assert await _read(env, record, kind, primary=primary) == version
        held = hub.served[record].record
        login = subscription_body("double-subscription-token-own")
        sealed = await cache.seal(env.context, ALICE, kind, record, version=1, body=login)
        assert sealed["header"]["ts"] == held["header"]["ts"]
        if primary:
            stored = await cache.put_renewal(env.context, ALICE, kind, sealed, 1, sig=held["sig"])
        else:
            stored = await subscriptions.put_sealed(env.context, ALICE, record, 1, sealed, sig=held["sig"], kind=kind)
        assert stored == 2
        _offer(hub, record, kind, 4, at=-10, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 2
        _offer(hub, record, kind, 3, at=20, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 3

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_write_over_a_login_a_faster_clock_signed_begins_no_generation(
    store_dsn: str, kind: str, primary: bool
) -> None:
    """The record was never stored again. This device signs its version no earlier than the one it replaces, so an
    answer that still names the replaced one is an older version and no login stored again."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        record = uuid7()
        _offer(hub, record, kind, 5, at=60, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 5
        held = hub.served[record].record
        login = subscription_body("double-subscription-token-own")
        sealed = await cache.seal(env.context, ALICE, kind, record, version=5, body=login)
        assert sealed["header"]["ts"] == held["header"]["ts"]
        if primary:
            stored = await cache.put_renewal(env.context, ALICE, kind, sealed, 5, sig=held["sig"])
        else:
            stored = await subscriptions.put_sealed(env.context, ALICE, record, 5, sealed, sig=held["sig"], kind=kind)
        assert stored == 6
        _offer(hub, record, kind, 5, at=60, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 6
        assert await env.rows("SELECT 1 FROM runner.subscription_generation WHERE began IS NOT NULL") == []

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("version", [6, 5, 1], ids=["next-version", "same-version", "lower-version"])
def test_a_login_never_stands_again_once_the_newer_one_left_its_cache(
    store_dsn: str, kind: str, primary: bool, version: int
) -> None:
    """Both caches hold the login, and only the other one than `primary` takes the login that replaces it. That one is
    removed there again: the copy that stayed behind is still a former login, whichever copy was read."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()

        async def stand() -> set[bool]:
            return {await _stands(env, former, primary=read) for read in (True, False)}

        async def leaves() -> bool:
            if primary:
                return await subscriptions.purge(env.context, record, kind)
            return await cache.purge(env.context, ALICE, kind)

        _offer(hub, record, kind, 5, at=0, primary=True)
        former = await _held_twice(env, hub, record, kind)
        assert await stand() == {True}
        assert await leaves()
        assert await stand() == {True}  # what left is the same login
        _offer(hub, record, kind, version, at=10, primary=True)
        hub.served[record].primary = not primary
        assert await _read(env, record, kind, primary=not primary) == version
        assert await stand() == {False}
        assert await leaves()
        assert await stand() == {False}

    run(store_dsn, body)


WAITING = "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"


@EVERY_KIND
@EITHER_CACHE
def test_no_login_enters_an_empty_cache_while_a_report_is_stored(store_dsn: str, kind: str, primary: bool) -> None:
    """Only one cache holds the login a report is about. The next one reaches the other cache, which has no row to lock,
    after the transaction that compared the login and stores its report."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 5, at=0, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 5
        login = (record, 5, hub.served[record].record["sig"])
        _offer(hub, record, kind, 6, at=10, primary=not primary)
        async with env.pool.connection() as conn, conn.transaction():
            assert await subscriptions.stands(conn, ALICE, login, primary=primary)
            caching = asyncio.create_task(_read(env, record, kind, primary=not primary))
            while not caching.done() and not await env.rows(WAITING):
                await asyncio.sleep(0.01)
            early = caching.done()
        assert await asyncio.wait_for(caching, 30) == 6
        assert not early
        assert not await _stands(env, login, primary=primary)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("at", [0.0, 60.0], ids=["same-time", "clock-ahead"])
def test_a_write_knows_the_time_of_a_login_that_left_the_cache(
    store_dsn: str, kind: str, primary: bool, at: float
) -> None:
    """The next version is signed no earlier than it. One of the same version or a lower one, version 1 of the deleted
    record for example, takes its place and is signed after it, also when both clocks name the same millisecond."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, login = uuid7(), subscription_body("double-subscription-token-own")
        _offer(hub, record, kind, 5, at=at, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 5
        del hub.served[record]
        env.hub.records.pop((ALICE, kind), None)
        assert await _read(env, record, kind, primary=primary) is None
        for version, signed in ((5, ms(WALL + at)), (0, ms(WALL + at + 0.001)), (4, ms(WALL + at + 0.001))):
            sealed = await cache.seal(env.context, ALICE, kind, record, version=version, body=login)
            assert (sealed["header"]["version"], sealed["header"]["ts"]) == (version + 1, signed)

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("first", [True, False], ids=["owner-first", "id-first"])
def test_a_write_knows_the_later_login_of_the_other_cache(store_dsn: str, kind: str, first: bool) -> None:
    """The primary record of the first program is kept in both, one of the second only while its use changes; only one
    of them holds the login signed last."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, login = uuid7(), subscription_body("double-subscription-token-own")
        for version, at, primary in ((5, 0.0, first), (6, 60.0, not first)):
            _offer(hub, record, kind, version, at=at, primary=primary or kind == KIND)
            assert await _read(env, record, kind, primary=primary) == version
        for version, signed in ((6, ms(WALL + 60)), (5, ms(WALL + 60.001))):  # over version 5: in place of version 6
            sealed = await cache.seal(env.context, ALICE, kind, record, version=version, body=login)
            assert sealed["header"]["ts"] == signed

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_no_renewal_signs_a_release_anew_the_other_copy_saw_withdrawn(store_dsn: str, kind: str, primary: bool) -> None:
    """The hub serves version 4 with the release version 6 withdrew, and only the other cache knows version 6. The
    renewed version 5 has no release, begins no generation, and version 6 is taken again when the hub returns to it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        released = subscription_body(use={"pool": True, "orgs": [ORG_A, ALICE]})
        withdrawn = subscription_body(use={"pool": False, "orgs": [ALICE]})
        record = uuid7()

        async def then(login: dict[str, Any], version: int, at: float, *, own: bool) -> int | None:
            hub.add(login, owner=ALICE, kind=kind, primary=own, version=version, record_id=record, ts=WALL + at)
            return await _read(env, record, kind, primary=own)

        assert await then(released, 3, 0, own=primary) == 3
        assert await then(withdrawn, 6, 10, own=not primary) == 6
        assert await then(released, 4, 5, own=primary) == 4
        sig = hub.served[record].record["sig"]
        sealed = await cache.seal(env.context, ALICE, kind, record, version=4, body=released)
        if primary:
            stored = await cache.put_renewal(env.context, ALICE, kind, sealed, 4, sig=sig)
        else:
            stored = await subscriptions.put_sealed(env.context, ALICE, record, 4, sealed, sig=sig, kind=kind)
        assert stored == 5
        assert hub.opened(record) == withdrawn
        assert await _stands(env, (record, 5, sealed["sig"]), primary=primary)
        assert await then(withdrawn, 6, 10, own=primary) == 6
        assert await env.rows("SELECT 1 FROM runner.subscription_generation WHERE began IS NOT NULL") == []

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_no_write_goes_beyond_a_withdrawal_signed_before_a_login_the_other_cache_holds(
    store_dsn: str, kind: str, primary: bool
) -> None:
    """One cache holds version 5 with the release, the other version 6, which withdrew it and was signed earlier by a
    clock that is behind. The hub is back at version 4: the write over it has no release."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        record = uuid7()
        base = await _take_login(env, hub, record, kind, RELEASED, at=(4, 0, primary))
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 10, primary))
        await _take_login(env, hub, record, kind, WITHDRAWN, at=(6, 5, not primary))
        sealed = await cache.seal(env.context, ALICE, kind, record, version=4, body=RELEASED, over=str(base["sig"]))
        assert (await cache.open_record(env.context, ALICE, kind, sealed))["use"] == WITHDRAWN["use"]
        hub.served[record], env.hub.records[(ALICE, kind)] = Served(ALICE, primary, base), base
        assert await _write_over(env, hub, record, kind, RELEASED, primary=primary) == 5
        assert hub.opened(record)["use"] == WITHDRAWN["use"]

    run(store_dsn, body)


async def _write_over(
    env: Env, hub: SubscriptionHub, record: str, kind: str, body: dict[str, Any], *, primary: bool
) -> int:
    """This device seals `body` over the login the hub holds and stores it, under the owner or by the record's ID."""
    held = hub.served[record].record
    version = int(held["header"]["version"])
    sealed = await cache.seal(env.context, ALICE, kind, record, version=version, body=body, over=held["sig"])
    if primary:
        stored = await cache.put_renewal(env.context, ALICE, kind, sealed, version, sig=held["sig"])
    else:
        stored = await subscriptions.put_sealed(env.context, ALICE, record, version, sealed, sig=held["sig"], kind=kind)
    assert stored is not None
    return stored


async def _held(env: Env, record: str, kind: str, *, primary: bool) -> int | None:
    """The version one of the two caches holds, without a read of the hub."""
    async with env.pool.connection() as conn:
        if primary:
            own = await cache.cached(conn, ALICE, kind)
            return None if own is None else own[0]
        copy = await subscriptions.cached(conn, record, kind)
        return None if copy is None else copy.version


@EVERY_KIND
@EITHER_CACHE
def test_a_login_that_arrives_while_a_write_runs_stays(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, primary: bool
) -> None:
    """Another device stores version 6 right after this device's write of version 5, with a clock that is behind. The
    other cache reads it before the write is answered: the write takes the place of what this device knew before it, and
    the owner is read again. Until then the written login serves nobody, since the later one may withdraw a release."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        record, send, written = uuid7(), cache.send_expecting, list[dict[str, Any]]()
        _offer(hub, record, kind, 4, at=0, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 4

        async def answered_late(*args: Any, **options: Any) -> Any:
            answer = await send(*args, **options)
            written.append(args[1]["record"])
            _offer(hub, record, kind, 6, at=-10, primary=not primary)
            assert await _read(env, record, kind, primary=not primary) == 6
            return answer

        monkeypatch.setattr(cache, "send_expecting", answered_late)
        login = subscription_body("double-subscription-token-own")
        assert await _write_over(env, hub, record, kind, login, primary=primary) == 5
        held = [await _held(env, record, kind, primary=read) for read in (primary, not primary)]
        assert held == [5, 6]
        assert ALICE in cache.unread(env.context)
        present = hub.served[record].record
        async with env.pool.connection() as conn:
            assert await cache.superseded(conn, written[-1])
            assert not await cache.superseded(conn, present)
        env.hub.records[(ALICE, kind)] = present
        hub.served[record] = Served(ALICE, primary, present)
        env.hub.get_refusals.append((503, {"error": "unavailable"}))
        hub.refusals[record] = 503, {"error": "unavailable"}
        with pytest.raises((CredentialUnavailable, HubRefusal)):
            await _serving(env, record, kind, primary=primary)
        env.hub.get_refusals.clear()
        hub.refusals.clear()
        assert await _serving(env, record, kind, primary=primary) == present

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_write_over_a_former_version_keeps_the_withdrawal_in_mind(store_dsn: str, kind: str, primary: bool) -> None:
    """Version 7 withdrew the release, the hub is back at version 4 and this device writes version 5 over it. Version 6,
    from before the withdrawal, is a former login when the hub serves it then, and version 7 is not. The next write over
    the own one is free to release again: whoever writes it saw what was withdrawn."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        released = subscription_body(use={"pool": True, "orgs": [ORG_A, ALICE]})
        withdrawn = subscription_body(use={"pool": False, "orgs": [ALICE]})
        record = uuid7()

        async def then(login: dict[str, Any], version: int, at: float, *, own: bool) -> bool:
            """The hub serves the login and this device takes it; whether it knows a newer one."""
            hub.add(login, owner=ALICE, kind=kind, primary=own, version=version, record_id=record, ts=WALL + at)
            assert await _read(env, record, kind, primary=own) == version
            async with env.pool.connection() as conn:
                return await cache.superseded(conn, hub.served[record].record)

        assert not await then(released, 3, 0, own=primary)
        assert not await then(withdrawn, 7, 10, own=not primary)
        assert await then(released, 4, 5, own=primary)
        assert await _write_over(env, hub, record, kind, released, primary=primary) == 5
        assert hub.opened(record) == withdrawn
        assert await _held(env, record, kind, primary=not primary) is None
        over = hub.served[record].record["sig"]
        again = await cache.seal(env.context, ALICE, kind, record, version=5, body=released, over=over)
        assert await cache.open_record(env.context, ALICE, kind, again) == released
        assert await then(released, 6, 8, own=primary)
        assert not await then(withdrawn, 7, 10, own=primary)

    run(store_dsn, body)


async def _serving(env: Env, record: str, kind: str, *, primary: bool) -> dict[str, Any]:
    """The sealed record a session would be served by: the owner's one or the one by the ID."""
    if primary:
        async with cache.opened_copy(env.context, ALICE, kind) as (found, _body):
            return found
    copy = await subscriptions.present(env.context, record, kind)
    assert copy is not None
    return dict(copy.record)


RELEASED = subscription_body(use={"pool": True, "orgs": [ORG_A, ALICE]})
WITHDRAWN = subscription_body(use={"pool": False, "orgs": [ALICE]})


async def _take_login(
    env: Env, hub: SubscriptionHub, record: str, kind: str, login: dict[str, Any], *, at: tuple[int, float, bool]
) -> dict[str, Any]:
    """The hub serves `login` at `(version, time, primary)` and this device reads it; the sealed record."""
    version, time, own = at
    hub.add(login, owner=ALICE, kind=kind, primary=own, version=version, record_id=record, ts=WALL + time)
    assert await _read(env, record, kind, primary=own) == version
    return hub.served[record].record


@EVERY_KIND
@EITHER_CACHE
def test_only_the_very_login_written_over_lifts_a_withdrawal(store_dsn: str, kind: str, primary: bool) -> None:
    """Version 7 withdrew the release, the hub went back to version 4, and this device wrote version 5 over it. A
    renewal that still waits was made of another version 5, from before the withdrawal: it signs no release anew, and
    one of the written version 5 may."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        record = uuid7()
        waiting = await _take_login(env, hub, record, kind, RELEASED, at=(5, 5, primary))
        await _take_login(env, hub, record, kind, WITHDRAWN, at=(7, 10, not primary))
        await (cache.purge(env.context, ALICE, kind) if primary else subscriptions.purge(env.context, record, kind))
        await _take_login(env, hub, record, kind, RELEASED, at=(4, 4, primary))
        assert await _write_over(env, hub, record, kind, RELEASED, primary=primary) == 5
        written = hub.served[record].record
        for over, use in ((waiting, WITHDRAWN["use"]), (written, RELEASED["use"])):
            sealed = await cache.seal(env.context, ALICE, kind, record, version=5, body=RELEASED, over=str(over["sig"]))
            assert (await cache.open_record(env.context, ALICE, kind, sealed))["use"] == use

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("learned", ["withdrawal", "reset"])
@pytest.mark.parametrize("when", ["sealed", "lost-answer"])
def test_a_write_sealed_before_a_withdrawal_or_a_reset_is_not_sent(
    store_dsn: str, *, kind: str, primary: bool, learned: str, when: str
) -> None:
    """The write was sealed with the release of version 4. Before it is sent, or before it is sent once more after a
    lost answer, the other cache reads the withdrawal, signed by a clock that is behind, or the record stored again.
    The hub is back at version 4 then and would take the write: it gets none, and one sealed anew has no release."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        record = uuid7()
        base = await _take_login(env, hub, record, kind, RELEASED, at=(4, -20, primary))
        sig = str(base["sig"])
        sealed = await cache.seal(env.context, ALICE, kind, record, version=4, body=RELEASED, over=sig)

        async def meanwhile(_seconds: float = 0) -> None:
            version = 7 if learned == "withdrawal" else 1
            await _take_login(env, hub, record, kind, WITHDRAWN, at=(version, -10, not primary))
            hub.served[record] = Served(ALICE, primary, base)
            env.hub.records[(ALICE, kind)] = base

        async def written(record_sealed: dict[str, Any]) -> int | None:
            if primary:
                return await cache.put_renewal(env.context, ALICE, kind, record_sealed, 4, sig=sig, words=base)
            return await subscriptions.put_sealed(
                env.context, ALICE, record, 4, record_sealed, sig=sig, kind=kind, words=base
            )

        if when == "sealed":
            await meanwhile()
            assert await written(sealed) is None
        else:
            sent: list[dict[str, Any]] = []

            async def lost(request: dict[str, Any]) -> dict[str, Any]:
                sent.append(request)
                raise HubTransportError("hub_unreachable")

            send = cache.checked(env.context, lost, sealed, sig, base)
            with pytest.raises(cache._Overtaken):
                await cache._transient(env.context, lambda: send({}), (0.0,), meanwhile, "write")
            assert len(sent) == 1
        assert hub.served[record].record == base
        if learned == "withdrawal":
            again = await cache.seal(env.context, ALICE, kind, record, version=4, body=RELEASED, over=sig)
            assert await written(again) == 5
            assert hub.opened(record)["use"] == WITHDRAWN["use"]

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_login_withdrawn_while_it_is_opened_serves_nobody(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, primary: bool
) -> None:
    """Another read brings the withdrawal, signed by a clock that is behind, to the other cache while the key of the
    held login is loaded: the opened login is given to nobody."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, load = uuid7(), cache._key
        await _take_login(env, hub, record, kind, RELEASED, at=(4, 0, primary))

        async def loaded(*args: Any) -> bytes:
            monkeypatch.setattr(cache, "_key", load)
            await _take_login(env, hub, record, kind, WITHDRAWN, at=(5, -10, not primary))
            return await load(*args)

        async with env.pool.connection() as conn:
            copy = None if primary else await subscriptions.cached(conn, record, kind)
        monkeypatch.setattr(cache, "_key", loaded)
        opening: Any = cache.opened_copy(env.context, ALICE, kind)
        if copy is not None:
            opening = subscriptions.opened(env.context, copy, serving=True)
        with pytest.raises(CredentialUnavailable, match="invalid"):
            async with opening:
                pytest.fail("a withdrawn login was opened")

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("stalled", ["owner", "id", "id-of-primary"])
@pytest.mark.parametrize("known", [False, True], ids=["new", "held"])
def test_an_answer_that_comes_late_replaces_no_login_learnt_meanwhile(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, stalled: str, known: bool
) -> None:
    """A read gets version 4, which this device may hold already, and stalls. The other way of reading brings version 5,
    which withdrew the release and was signed by a clock that is behind. The late answer looks like a record stored
    again: it is refused, begins no generation, and version 5 stays the present login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, client = uuid7(), cache._sync(env.context).client
        request, own = client.request, stalled == "owner"
        if known:
            await _take_login(env, hub, record, kind, RELEASED, at=(4, 0, own))
        hub.add(RELEASED, owner=ALICE, kind=kind, primary=stalled != "id", version=4, record_id=record, ts=WALL)

        async def late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            await _take_login(env, hub, record, kind, WITHDRAWN, at=(5, -10, not own))
            return answer

        monkeypatch.setattr(client, "request", late)
        with pytest.raises(RecordRefused, match="version_conflict"):
            await (cache.fetch(env.context, ALICE, kind) if own else subscriptions.fetch(env.context, record, kind))
        present = hub.served[record].record
        assert ALICE in cache.unread(env.context)
        assert (record, kind) in cache.owed(env.context)
        async with env.pool.connection() as conn:
            assert not await cache.superseded(conn, present)
        assert await _held(env, record, kind, primary=not own) == 5
        assert await _read(env, record, kind, primary=not own) == 5

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("answer", ["none", "unreachable", "another", "former", "unverified"])
def test_a_record_that_is_gone_by_its_id_is_gone_under_its_owner(store_dsn: str, kind: str, answer: str) -> None:
    """The owner deleted the record, and the read by its ID says so first. The copy under the owner goes as well, also
    when the owner cannot be read or the answer does not verify, whatever ID it names; only a hub that still answers
    the record for the owner keeps it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, True))
        if answer == "former":
            hub.add(RELEASED, owner=ALICE, kind=kind, primary=True, version=4, record_id=record, ts=WALL - 10)
        elif answer == "another":
            hub.add(WITHDRAWN, owner=ALICE, kind=kind, primary=True)
        elif answer == "unverified":
            foreign = hub.served[hub.add(WITHDRAWN, owner=ALICE, kind=kind)].record
            env.hub.records[(ALICE, kind)] = {**hub.served[record].record, "sig": foreign["sig"]}
        else:
            del env.hub.records[(ALICE, kind)]
        if answer == "unreachable":
            env.hub.get_refusals.append((503, {"error": "unavailable"}))
        del hub.served[record]
        assert await subscriptions.fetch(env.context, record, kind) is None
        async with env.pool.connection() as conn:
            login = await cache.login_of(conn, ALICE, kind)
        assert (login is not None, login is not None and login[0] == record) == {
            "none": (False, False),
            "unreachable": (False, False),
            "another": (True, False),
            "former": (True, True),
            "unverified": (False, False),
        }[answer]
        assert (ALICE in cache.unread(env.context)) is (answer in {"unreachable", "unverified"})

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("named", [False, True], ids=["by-kind", "kind-unknown"])
def test_a_read_that_began_before_the_deletion_brings_no_record_back(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, named: bool
) -> None:
    """The read of the owner gets the login and stalls. Meanwhile the owner deletes the record, and the read by its ID
    says so: the late answer enters no cache, and the owner is read with the next reconcile."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, client = uuid7(), cache._sync(env.context).client
        request = client.request
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, False))
        hub.add(RELEASED, owner=ALICE, kind=kind, primary=True, version=5, record_id=record, ts=WALL)

        async def late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            del hub.served[record], env.hub.records[(ALICE, kind)]
            if named:
                assert await subscriptions.fetch_named(env.context, record) is None
            else:
                assert await subscriptions.fetch(env.context, record, kind) is None
            return answer

        monkeypatch.setattr(client, "request", late)
        with pytest.raises(RecordRefused, match="version_conflict"):
            await cache.fetch(env.context, ALICE, kind)
        assert ALICE in cache.unread(env.context)
        for primary in (True, False):
            assert await _held(env, record, kind, primary=primary) is None

    run(store_dsn, body)


@EVERY_KIND
def test_a_read_that_began_before_the_list_named_the_deletion_brings_no_record_back(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The same when the owner's list is what tells the deletion: the list names another record and this one no more."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, other, client = uuid7(), uuid7(), cache._sync(env.context).client
        request = client.request
        for one in (record, other):
            await _take_login(env, hub, one, kind, RELEASED, at=(5, 0, False))

        async def late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            del hub.served[record]
            assert await subscriptions.sync_owner(env.context, ALICE, kind)
            assert await _held(env, record, kind, primary=False) is None
            return answer

        monkeypatch.setattr(client, "request", late)
        with pytest.raises(RecordRefused, match="version_conflict"):
            await subscriptions.fetch(env.context, record, kind)
        assert await _held(env, record, kind, primary=False) is None
        assert await _held(env, other, kind, primary=False) == 5

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("others", [False, True], ids=["empty-list", "another-record"])
@pytest.mark.parametrize("still", [False, True], ids=["gone", "still-answered"])
def test_a_record_the_owners_list_no_longer_names_is_gone_under_its_owner_too(
    store_dsn: str, *, kind: str, others: bool, still: bool
) -> None:
    """Both copies of the login go with one list. Only a hub that still answers this record for the owner keeps the one
    under the owner."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, hub.state_api = uuid7(), 9
        for primary in (True, False):
            await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, primary))
        if others:
            hub.add(RELEASED, owner=ALICE, kind=kind)
        del hub.served[record]
        if not still:
            del env.hub.records[(ALICE, kind)]
        assert await subscriptions.sync_owner(env.context, ALICE, kind) is True
        assert await _held(env, record, kind, primary=False) is None
        assert await _held(env, record, kind, primary=True) == (5 if still else None)

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("held", [False, True], ids=["new", "held"])
@pytest.mark.parametrize("stored", [False, True], ids=["read-under-way", "being-stored"])
@pytest.mark.parametrize(
    ("way", "primary"),
    [("owner", True), ("id", True), ("id", False), ("kind-unknown", True), ("kind-unknown", False)],
    ids=["owner", "id-primary", "id-further", "kind-unknown-primary", "kind-unknown-further"],
)
def test_a_read_that_began_before_a_list_without_the_record_stores_nothing(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool, stored: bool, held: bool, way: str
) -> None:
    """The list comes while the answer is on its way, or right when the transaction that stores it ends, unseen by
    whoever looked for copies. Whether this device `held` the login before or not, nothing stays; the sessions that hold
    it hear of it, by the listeners of a purge or, for a copy by ID of the first program, by the pool. The owner's read
    answers the primary record alone, so it has no case of a further one."""
    under = way == "owner" or (primary and kind != KIND)  # where the record is cached

    async def fetched(env: Env, record: str) -> None:
        if way == "owner":
            await cache.fetch(env.context, ALICE, kind)
        elif way == "id":
            await subscriptions.fetch(env.context, record, kind)
        else:
            await subscriptions.fetch_named(env.context, record)

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        client, taken = cache._sync(env.context).client, cache.taken
        request = client.request
        record, hub.state_api = hub.add(RELEASED, owner=ALICE, kind=kind, primary=primary), 9
        purged: list[tuple[str, str, str | None]] = []
        syncs: list[asyncio.Task[bool]] = []

        async def told(owner: str, of: str, gone: str | None) -> None:
            purged.append((owner, of, gone))

        cache.subscribe(env.context, told)
        if held:
            await fetched(env, record)
            assert await _held(env, record, kind, primary=under) == 1

        async def late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            hub.served.clear()
            env.hub.records.pop((ALICE, kind), None)
            if held and under:  # the list waits for the read under way before it asks for the owner again
                syncs.append(asyncio.create_task(subscriptions.sync_owner(env.context, ALICE, kind)))
                while not cache._lists(env.context):
                    await asyncio.sleep(0)
            else:
                assert await subscriptions.sync_owner(env.context, ALICE, kind) is True
            return answer

        async def ending(*args: Any) -> bool:
            done = await taken(*args)
            cache.listed(env.context, ALICE, kind, [])
            return done

        if stored:
            monkeypatch.setattr(cache, "taken", ending)
        else:
            monkeypatch.setattr(client, "request", late)
        with pytest.raises(RecordRefused, match="version_conflict"):
            await fetched(env, record)
        await asyncio.gather(*syncs)
        assert ALICE in cache.unread(env.context)
        for own in (True, False):
            assert await _held(env, record, kind, primary=own) is None
        assert (record in [gone for *_, gone in purged]) is ((held or stored) and (under or kind != KIND))

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("deleted", [False, True], ids=["not-read", "deleted"])
def test_a_login_stored_while_the_owners_list_is_on_its_way_stays(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool, deleted: bool
) -> None:
    """The list was made before the login, so it does not name it. The record is read again at once: it stays when that
    read fails and goes when it is `deleted`."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        hub.state_api, record = 9, uuid7()
        hub.add(RELEASED, owner=ALICE, kind=kind)
        client = cache._sync(env.context).client
        request = client.request

        async def late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            await _take_login(env, hub, record, kind, RELEASED, at=(1, 0, primary))
            if deleted:
                del hub.served[record]
                env.hub.records.pop((ALICE, kind), None)
            elif primary:
                env.hub.get_refusals.append((503, {"error": "unavailable"}))
            else:
                hub.refusals[record] = (503, {"error": "unavailable"})
            return answer

        monkeypatch.setattr(client, "request", late)
        await subscriptions.sync_owner(env.context, ALICE, kind)
        assert await _held(env, record, kind, primary=primary) == (None if deleted else 1)
        assert (ALICE in cache.unread(env.context)) is not deleted

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("answer", [503, 403, None], ids=["unavailable", "refused", "cancelled"])
def test_what_a_list_proves_gone_leaves_before_a_maybe_newer_copy_is_read(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool, answer: int | None
) -> None:
    """One login is deleted, and another one comes while the list is on its way. The list names neither. The deleted one
    is out of either cache before the other one is read, however that read ends, and the other one is asked again."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        hub.state_api = 9
        newer, deleted = sorted((uuid7(), uuid7()))  # the records are taken in the order of their IDs
        hub.add(RELEASED, owner=ALICE, kind=kind)
        await _take_login(env, hub, deleted, kind, RELEASED, at=(5, 0, primary))
        del hub.served[deleted]
        env.hub.records.pop((ALICE, kind), None)
        client = cache._sync(env.context).client
        request = client.request
        found: list[int | None] = []

        async def reading(method: str, target: str, *args: Any, **options: Any) -> Any:
            if newer in target:
                found.append(await _held(env, deleted, kind, primary=primary))
                if answer is None:
                    raise asyncio.CancelledError
            return await request(method, target, *args, **options)

        async def late(*args: Any, **options: Any) -> Any:
            listed = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            await _take_login(env, hub, newer, kind, RELEASED, at=(1, 0, False))
            if answer is not None:
                hub.refusals[newer] = (answer, {"error": "unavailable" if answer == 503 else "forbidden"})
            cache.unread(env.context).clear()
            monkeypatch.setattr(client, "request", reading)
            return listed

        monkeypatch.setattr(client, "request", late)
        ends: Any = pytest.raises(asyncio.CancelledError) if answer is None else contextlib.nullcontext()
        with ends:
            await subscriptions.sync_owner(env.context, ALICE, kind)
        assert found == [None]
        assert await _held(env, newer, kind, primary=False) == 1
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("way", ["list", "id", "kind-unknown"])
def test_a_cancelled_read_of_the_owner_leaves_no_login_that_is_proven_gone(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, way: str
) -> None:
    """The deletion is proven, by the list or a `404`, and the read of the owner that follows is cancelled, twice: both
    copies are gone and the listeners were called before the cancellation arrives, and the owner is read again."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        hub.state_api, record = 9, uuid7()
        hub.add(RELEASED, owner=ALICE, kind=kind)
        for primary in (True, False):
            await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, primary))
        del hub.served[record]
        client = cache._sync(env.context).client
        request, waits = client.request, asyncio.Event()
        purged: list[tuple[str, str, str | None]] = []

        async def told(owner: str, of: str, gone: str | None) -> None:
            await asyncio.sleep(0)
            purged.append((owner, of, gone))

        async def reading(method: str, target: str, *args: Any, **options: Any) -> Any:
            if "/credentials/" in target:
                waits.set()
                await asyncio.Event().wait()
            return await request(method, target, *args, **options)

        cache.subscribe(env.context, told)
        cache.unread(env.context).clear()
        monkeypatch.setattr(client, "request", reading)
        work: Any = {
            "list": lambda: subscriptions.sync_owner(env.context, ALICE, kind),
            "id": lambda: subscriptions.fetch(env.context, record, kind),
            "kind-unknown": lambda: subscriptions.fetch_named(env.context, record),
        }[way]
        task = asyncio.create_task(work())
        await waits.wait()
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        with pytest.raises(asyncio.CancelledError):
            await task
        for primary in (True, False):
            assert await _held(env, record, kind, primary=primary) is None
        assert (ALICE, kind, record) in purged
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("way", ["owner", "slot", "purge"])
def test_a_cancelled_deletion_still_reaches_the_sessions(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, way: str
) -> None:
    """The `404` of the owner's record, or a purge, is cancelled while the record is being deleted."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, note, waits = uuid7(), cache.note_gone, asyncio.Event()
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, True))
        del env.hub.records[(ALICE, kind)]
        purged: list[str | None] = []

        async def told(_owner: str, _of: str, gone: str | None) -> None:
            assert not cache._fetch_lock(env.context, ALICE, kind).locked()
            purged.append(gone)

        async def noted(*args: Any) -> None:
            waits.set()
            await asyncio.sleep(0)
            await note(*args)

        cache.subscribe(env.context, told)
        monkeypatch.setattr(cache, "note_gone", noted)
        work: Any = {
            "owner": lambda: cache.fetch(env.context, ALICE, kind),
            "slot": lambda: cache.current_record(env.context, ALICE, kind),
            "purge": lambda: cache.purge(env.context, ALICE, kind),
        }[way]
        task = asyncio.create_task(work())
        await waits.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await _held(env, record, kind, primary=True) is None
        assert purged == [record]

    run(store_dsn, body)


@EVERY_KIND
def test_a_login_that_came_under_the_owner_keeps_no_old_copy_by_the_id(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """While the list without the record is on its way, a read of the owner brings a later login of it. The copy by the
    ID is still the one from before the list: it leaves before anything is asked again, also when no read is answered.
    The one under the owner is maybe newer than the list and stays until an answer removes it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        hub.state_api, record = 9, uuid7()
        hub.add(RELEASED, owner=ALICE, kind=kind)
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, False))
        del hub.served[record]
        client = cache._sync(env.context).client
        request = client.request
        found: list[int | None] = []

        async def reading(method: str, target: str, *args: Any, **options: Any) -> Any:
            if record in target or "/credentials/" in target:
                found.append(await _held(env, record, kind, primary=False))
                raise HubTransportError("hub_unreachable")
            return await request(method, target, *args, **options)

        async def late(*args: Any, **options: Any) -> Any:
            listed = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            await _take_login(env, hub, record, kind, RELEASED, at=(6, 10, True))
            assert await _held(env, record, kind, primary=False) == 5
            cache.unread(env.context).clear()
            monkeypatch.setattr(client, "request", reading)
            return listed

        monkeypatch.setattr(client, "request", late)
        await subscriptions.sync_owner(env.context, ALICE, kind)
        assert found
        assert set(found) == {None}
        assert await _held(env, record, kind, primary=False) is None
        assert await _held(env, record, kind, primary=True) == 6
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_an_older_list_that_arrives_late_hides_no_deletion(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, primary: bool
) -> None:
    """Two lists come while a first read of the record is under way: the one without it, then an older one that still
    names it. The answer of the read may be from before the deletion and enters no cache."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, other = hub.add(RELEASED, owner=ALICE, kind=kind, primary=primary), uuid7()
        client = cache._sync(env.context).client
        request = client.request

        async def late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            cache.listed(env.context, ALICE, kind, [other])
            cache.listed(env.context, ALICE, kind, [other, record])
            return answer

        monkeypatch.setattr(client, "request", late)
        with pytest.raises(RecordRefused, match="version_conflict"):
            await (cache.fetch(env.context, ALICE, kind) if primary else subscriptions.fetch(env.context, record, kind))
        for own in (True, False):
            assert await _held(env, record, kind, primary=own) is None
        monkeypatch.setattr(client, "request", request)
        assert await _read(env, record, kind, primary=primary) == 1  # a read that began after both lists counts

    run(store_dsn, body)


def test_the_lists_of_an_owner_keep_what_each_left_out_and_never_grow_beyond_the_last_one() -> None:
    found = cache.Lists()
    for order in range(1, 200):  # a record is added and another one deleted with every list
        found.add(order * 10, frozenset(str(number) for number in range(order, order + 5)))
        assert len(found.named) <= 6
    ids = [str(number) for number in range(195, 205)]
    left = {at: [one for one in ids if found.leaves_out(one, cache.Asked(at, 0.0))] for at in (1965, 1985, 1990)}
    before = ["195", "196", "197", "198"]
    assert left == {1965: [*before, "202", "203", "204"], 1985: [*before, "204"], 1990: []}
    found.add(1987, frozenset({"199"}))  # proven later than the list after it came
    assert found.leaves_out("200", cache.Asked(1986, 0.0))
    assert not found.leaves_out("200", cache.Asked(1988, 0.0))
    assert not found.leaves_out("199", cache.Asked(1986, 0.0))


@EVERY_KIND
@pytest.mark.parametrize("way", ["owner", "id"])
@pytest.mark.parametrize("serves", [False, True], ids=["kind-off", "kind-served"])
def test_an_empty_list_that_proves_nothing_yet_purges_no_login(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, way: str, serves: bool
) -> None:
    """An empty list nobody proved yet comes right when a read stores the login, unseen by whoever judged the
    list. The read asks whether the hub serves the kind: only then the login leaves again."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        taken, record = cache.taken, uuid7()
        hub.add(RELEASED, owner=ALICE, kind=kind, primary=way == "owner", record_id=record)
        hub.state_api = 9 if serves else 6

        async def ending(*args: Any) -> bool:
            done = await taken(*args)
            cache.listed(env.context, ALICE, kind, [], proven=False)
            return done

        monkeypatch.setattr(cache, "taken", ending)
        reading: Any = (
            cache.fetch(env.context, ALICE, kind) if way == "owner" else subscriptions.fetch(env.context, record, kind)
        )
        if serves:
            with pytest.raises(RecordRefused, match="version_conflict"):
                await reading
        else:
            assert await reading is not None
        assert await _held(env, record, kind, primary=way == "owner") == (None if serves else 1)
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_an_empty_list_that_proves_nothing_keeps_the_copy_a_read_would_replace(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, primary: bool
) -> None:
    """The hub stops serving the second program, whose list is empty then; the first one's names the record."""
    first = kind == KIND

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, hub.state_api = uuid7(), 9
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, primary))
        client = cache._sync(env.context).client
        request = client.request

        async def late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            hub.programs = False
            assert await subscriptions.sync_owner(env.context, ALICE, kind) is first
            return answer

        monkeypatch.setattr(client, "request", late)
        assert await _read(env, record, kind, primary=primary) == 5
        assert (ALICE in cache.unread(env.context)) is not first

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("proven", [False, True], ids=["unproven", "proven"])
def test_a_read_cancelled_while_it_asks_for_the_proof_keeps_no_deleted_login(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool, proven: bool
) -> None:
    """An empty list comes while the login is stored, and the read asks for its proof. The reader of the list gets that
    proof first, or found no copy and asked for none, and the waiting read is cancelled: the login leaves in both cases,
    and one the hub still holds comes back with the next read."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        taken, record, order = cache.taken, hub.add(RELEASED, owner=ALICE, kind=kind, primary=primary), list[int]()

        async def ending(*args: Any) -> bool:
            done = await taken(*args)
            order.append(cache.listed(env.context, ALICE, kind, [], proven=False))
            return done

        async def asking(*_: Any) -> bool:
            assert await _held(env, record, kind, primary=primary) == 1
            if proven:
                cache.proved(env.context, ALICE, kind, order[0])
            raise asyncio.CancelledError

        async def read() -> None:
            await (cache.fetch(env.context, ALICE, kind) if primary else subscriptions.fetch(env.context, record, kind))

        with monkeypatch.context() as patched:
            patched.setattr(cache, "taken", ending)
            patched.setattr(subscriptions, "_served", asking)
            with pytest.raises(asyncio.CancelledError):
                await read()
        assert await _held(env, record, kind, primary=primary) is None
        assert ALICE in cache.unread(env.context)
        await read()
        assert await _held(env, record, kind, primary=primary) == 1

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_an_empty_list_purges_no_login_it_did_not_find(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, primary: bool
) -> None:
    """The owner's list is empty, for the second program from a hub that does not say whether it serves the kind, and
    this device holds nothing. A login whose storing began before the list was asked for is there right after that look:
    it stays, because only its own read can tell (`cache.left_out`)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        copies, record, hub.state_api = subscriptions._copies, uuid7(), 6

        async def looked(*args: Any) -> subscriptions.Copies:
            monkeypatch.setattr(subscriptions, "_copies", copies)
            found = await copies(*args)
            await _take_login(env, hub, record, kind, RELEASED, at=(1, 0, primary))
            cache._writes(env.context).clear()  # as written before the list was asked for
            return found

        monkeypatch.setattr(subscriptions, "_copies", looked)
        assert await subscriptions.sync_owner(env.context, ALICE, kind)
        assert await _held(env, record, kind, primary=primary) == 1

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("newer", [False, True], ids=["alone", "newer-login"])
@pytest.mark.parametrize("cut", [False, True], ids=["refused", "cancelled"])
@pytest.mark.parametrize("way", ["owner", "id", "kind-unknown"])
def test_a_login_stored_past_its_deletion_leaves_again_and_no_newer_one_with_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, way: str, cut: bool, newer: bool
) -> None:
    """A list without the record comes while the answer is stored. The login leaves again, also when the read is
    cancelled right then, and only this very login: a `newer` one of the record that was read meanwhile stays."""
    primary = way == "owner"

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, left_out = hub.add(RELEASED, owner=ALICE, kind=kind, primary=primary), cache.left_out
        hub.state_api = 9

        async def judged(*args: Any) -> bool:
            monkeypatch.setattr(cache, "left_out", left_out)
            assert await _held(env, record, kind, primary=primary) == 1
            cache.listed(env.context, ALICE, kind, [])
            if newer:
                await _take_login(env, hub, record, kind, RELEASED, at=(2, 10, primary))
            if cut:
                raise asyncio.CancelledError
            return await left_out(*args)

        monkeypatch.setattr(cache, "left_out", judged)
        reading: Any = {
            "owner": lambda: cache.fetch(env.context, ALICE, kind),
            "id": lambda: subscriptions.fetch(env.context, record, kind),
            "kind-unknown": lambda: subscriptions.fetch_named(env.context, record),
        }[way]
        with pytest.raises(asyncio.CancelledError if cut else RecordRefused):
            await reading()
        assert await _held(env, record, kind, primary=primary) == (2 if newer else None)
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("cut", [False, True], ids=["ends", "cancelled"])
def test_a_login_deleted_while_this_device_writes_it_is_not_kept(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool, cut: bool
) -> None:
    """The hub stores the write, the owner deletes the record, and the list that says so is acted on before the write
    is answered: the written login enters the cache after that and leaves again, also when the write is cancelled."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        record, send, stands = uuid7(), cache.send_expecting, cache._stands_in
        await _take_login(env, hub, record, kind, RELEASED, at=(4, 0, primary))

        async def answered_late(*args: Any, **options: Any) -> Any:
            answer = await send(*args, **options)
            cache.listed(env.context, ALICE, kind, [])
            await (cache.purge(env.context, ALICE, kind) if primary else subscriptions.purge(env.context, record, kind))
            return answer

        async def stood(*args: Any, **options: Any) -> bool:
            task = asyncio.current_task()
            found = await stands(*args, **options)
            if cut and task is not None:
                task.cancel()
            return found

        monkeypatch.setattr(cache, "send_expecting", answered_late)
        monkeypatch.setattr(cache, "_stands_in", stood)
        ends: Any = pytest.raises(asyncio.CancelledError) if cut else contextlib.nullcontext()
        with ends:
            assert await _write_over(env, hub, record, kind, RELEASED, primary=primary) == 5
        for own in (True, False):
            assert await _held(env, record, kind, primary=own) is None
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("deleted", [False, True], ids=["stored-again", "deleted"])
def test_a_new_record_whose_deletion_this_device_learnt_is_read_again_at_once(
    store_dsn: str, *, kind: str, primary: bool, deleted: bool
) -> None:
    """The deletion this device learnt while it wrote version 1 may be the one of the record before it, or already the
    one of the new login: only the hub can tell."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        async with cache.storing(env.context, own=True) as held:
            asked = cache.asking(env.context)
            held.append((await _take_login(env, hub, record, kind, RELEASED, at=(1, 0, primary)), asked))
            cache.dropped(env.context, record, kind)
            if deleted:
                hub.served.pop(record, None)
                env.hub.records.pop((ALICE, kind), None)
        assert await _held(env, record, kind, primary=primary) == (None if deleted else 1)
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_new_record_that_cannot_be_read_again_stays_away_until_the_owner_is_read(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool
) -> None:
    """The write ends without an error all the same: the hub stored the login, only this device does not hold it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, client = uuid7(), cache._sync(env.context).client

        async def unreachable(*_args: Any, **_options: Any) -> Any:
            raise HubTransportError("hub_unreachable")

        async with cache.storing(env.context, own=True) as held:
            asked = cache.asking(env.context)
            held.append((await _take_login(env, hub, record, kind, RELEASED, at=(1, 0, primary)), asked))
            cache.dropped(env.context, record, kind)
            monkeypatch.setattr(client, "request", unreachable)
        assert await _held(env, record, kind, primary=primary) is None
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
@pytest.mark.parametrize("marked", [False, True], ids=["further", "marked"])
def test_a_withdrawal_that_leaves_with_a_cancelled_read_lets_no_older_release_serve(
    store_dsn: str, *, kind: str, primary: bool, marked: bool
) -> None:
    """Version 6 withdrew the release, signed by a clock that is behind; the other cache holds version 5 with it. The
    read of version 6 is cancelled while an empty list waits for its proof, so version 6 leaves: version 5, which only
    its presence kept from serving, leaves too, also when the cache by the ID holds it as the primary record."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()

        async def cut_short() -> None:
            async with cache.storing(env.context) as held:
                asked = cache.asking(env.context)
                held.append((await _take_login(env, hub, record, kind, WITHDRAWN, at=(6, 5, primary)), asked))
                cache.listed(env.context, ALICE, kind, [], proven=False)
                raise asyncio.CancelledError

        await _take_login(env, hub, record, kind, RELEASED, at=(5, 10, not primary))
        if marked:
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.subscription_cache SET is_primary = true WHERE id = %s", (record,))
        with pytest.raises(asyncio.CancelledError):
            await cut_short()
        for own in (True, False):
            assert await _held(env, record, kind, primary=own) is None
        assert ALICE in cache.unread(env.context)
        await _take_login(env, hub, record, kind, WITHDRAWN, at=(6, 5, primary))
        assert (await _serving(env, record, kind, primary=primary))["header"]["version"] == 6

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_withdrawal_stays_while_the_release_it_ended_cannot_leave(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool
) -> None:
    """As above, and version 5 cannot be deleted: version 6 stays as well, because only its presence keeps the release
    of version 5 from serving."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, purge_login = uuid7(), cache._purge_login

        async def failing(context: Any, header: Any, sig: str, *, primary: bool) -> bool:
            if header["version"] == 5:
                raise OSError("the table is locked")
            return await purge_login(context, header, sig, primary=primary)

        async def cut_short() -> None:
            async with cache.storing(env.context) as held:
                asked = cache.asking(env.context)
                held.append((await _take_login(env, hub, record, kind, WITHDRAWN, at=(6, 5, primary)), asked))
                cache.listed(env.context, ALICE, kind, [], proven=False)
                raise asyncio.CancelledError

        await _take_login(env, hub, record, kind, RELEASED, at=(5, 10, not primary))
        monkeypatch.setattr(cache, "_purge_login", failing)
        with pytest.raises(asyncio.CancelledError):
            await cut_short()
        assert await _held(env, record, kind, primary=primary) == 6
        assert (await _serving(env, record, kind, primary=primary))["header"]["version"] == 6
        assert f"recall_failed id={record} error=OSError" in env.log()
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_write_the_hub_refused_takes_no_login_out_of_a_cache(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool
) -> None:
    """The deletion this device learnt while the hub answered `version_conflict` says nothing about the refused login:
    the hub never stored it, and the login a cache holds may be the one that was stored again."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        env.hub.renewers.add(ALICE)
        record, recalled = uuid7(), list[str]()
        held = await _take_login(env, hub, record, kind, RELEASED, at=(4, 0, primary))
        sealed = await cache.seal(env.context, ALICE, kind, record, version=4, body=RELEASED, over=str(held["sig"]))

        async def refused(*_args: Any, **_options: Any) -> Any:
            cache.dropped(env.context, record, kind)
            raise HubRefusal(409, "version_conflict")

        async def recall(_context: Any, login: Any) -> list[bool]:
            recalled.append(str(login["sig"]))
            return []

        monkeypatch.setattr(cache, "send_expecting", refused)
        monkeypatch.setattr(cache, "recall", recall)
        over = str(held["sig"])
        if primary:
            assert await cache.put_renewal(env.context, ALICE, kind, sealed, 4, sig=over) is None
        else:
            assert await subscriptions.put_sealed(env.context, ALICE, record, 4, sealed, sig=over, kind=kind) is None
        assert recalled == []
        assert await _held(env, record, kind, primary=primary) == 4

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("proof", ["later", "never"])
def test_an_answer_confirms_no_login_while_an_empty_list_waits_for_its_proof(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, proof: str
) -> None:
    """The hub still answers the owner's login, and before that answer is here an empty list asked for earlier says that
    it is gone, which nobody proved yet. The login stays then. Once the proof is there and acting on the list is cut
    short, the login leaves: the older answer does not count against it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, client = uuid7(), cache._sync(env.context).client
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, True))
        request, asked, came = client.request, cache.asking(env.context), list[int]()

        async def answered_late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            came.append(cache.listed(env.context, ALICE, kind, [], proven=False))
            return answer

        monkeypatch.setattr(client, "request", answered_late)
        await subscriptions._gone_at_owner(env.context, record, kind, owners=[ALICE], proven=False)
        assert await _held(env, record, kind, primary=True) == 5
        assert ALICE in cache.unread(env.context)
        assert not cache.wrote_after(env.context, ALICE, kind, asked)
        if proof == "later":
            cache.proved(env.context, ALICE, kind, came[0])
            await subscriptions._cut_list(env.context, ALICE, kind, {}, asked)
            assert await _held(env, record, kind, primary=True) is None

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_failure_at_one_cache_keeps_no_deleted_login_in_the_other(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, primary: bool
) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()

        async def failing(*_args: Any, **_options: Any) -> Any:
            raise OSError("the table is locked")

        async def cut_short() -> None:
            async with cache.storing(env.context) as held:
                asked = cache.asking(env.context)
                held.append((await _take_login(env, hub, record, kind, RELEASED, at=(1, 0, primary)), asked))
                cache.listed(env.context, ALICE, kind, [])
                monkeypatch.setattr(subscriptions if primary else cache, "_delete", failing)
                raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await cut_short()
        assert await _held(env, record, kind, primary=primary) is None
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("since", [False, True], ids=["asked-before", "asked-since"])
def test_a_confirmation_never_overrides_a_deletion_learnt_since_it_was_asked_for(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, *, kind: str, since: bool
) -> None:
    """An old list left the owner's login out, and the hub still answers it to the read that asks once more. Before
    that answer is here the login is deleted, and a second list says so, asked for before that read or `since`. The
    second list is cut short: its deletion counts, not the older answer."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, client = uuid7(), cache._sync(env.context).client
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, True))
        request, lists = client.request, [cache.asking(env.context)]

        async def answered_late(*args: Any, **options: Any) -> Any:
            answer = await request(*args, **options)
            if since:
                lists.append(cache.asking(env.context))
            cache.listed(env.context, ALICE, kind, [])
            return answer

        monkeypatch.setattr(client, "request", answered_late)
        await subscriptions._gone_at_owner(env.context, record, kind, owners=[ALICE], proven=False)
        assert await _held(env, record, kind, primary=True) == 5
        await subscriptions._cut_list(env.context, ALICE, kind, {}, lists[-1])
        assert await _held(env, record, kind, primary=True) is None

    run(store_dsn, body)


@EVERY_KIND
def test_a_maybe_newer_login_of_the_owner_is_read_after_the_listed_records(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A login comes under the owner while a list without it is on its way. The read that tells whether it stands may
    take long, so the listed record in a later version, whose release may be withdrawn, is read before it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, own, client = uuid7(), uuid7(), cache._sync(env.context).client
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, False))
        hub.add(WITHDRAWN, owner=ALICE, kind=kind, version=6, record_id=record, ts=WALL + 10)
        request, asked = client.request, list[str]()

        async def reading(method: str, target: str, *args: Any, **options: Any) -> Any:
            asked.append("owner" if "/credentials/" in target else "record")
            return await request(method, target, *args, **options)

        async def late(*args: Any, **options: Any) -> Any:
            listed = await request(*args, **options)
            monkeypatch.setattr(client, "request", request)
            await _take_login(env, hub, own, kind, RELEASED, at=(1, 0, True))
            monkeypatch.setattr(client, "request", reading)
            return listed

        monkeypatch.setattr(client, "request", late)
        assert await subscriptions.sync_owner(env.context, ALICE, kind)
        assert asked == ["record", "owner"]
        assert await _held(env, record, kind, primary=False) == 6
        assert await _held(env, own, kind, primary=True) == 1

    run(store_dsn, body)


@EVERY_KIND
def test_a_login_the_hub_still_answers_stays_when_the_list_is_cut_short_later(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The list no longer names the owner's record, and the owner's read still answers a former version of it. The read
    of a listed record after that is cancelled: what the hub answered counts, not the list alone."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, client = uuid7(), cache._sync(env.context).client
        await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, True))
        hub.add(RELEASED, owner=ALICE, kind=kind, primary=True, version=4, record_id=record, ts=WALL - 10)
        del hub.served[record]
        other, request = hub.add(RELEASED, owner=ALICE, kind=kind), client.request

        async def reading(method: str, target: str, *args: Any, **options: Any) -> Any:
            if other in target:
                raise asyncio.CancelledError
            return await request(method, target, *args, **options)

        monkeypatch.setattr(client, "request", reading)
        with pytest.raises(asyncio.CancelledError):
            await subscriptions.sync_owner(env.context, ALICE, kind)
        assert await _held(env, record, kind, primary=True) == 5
        assert ALICE in cache.unread(env.context)

    run(store_dsn, body)


@pytest.mark.parametrize("fails", [False, True], ids=["ends", "fails"])
def test_work_that_must_finish_does_so_before_the_cancellation(fails: bool) -> None:
    async def main() -> None:
        begun, ends, done = asyncio.Event(), asyncio.Event(), list[int]()

        async def work() -> int:
            begun.set()
            await ends.wait()
            done.append(1)
            if fails:
                raise ValueError("work failed")
            return 1

        task = asyncio.create_task(cache.finished(work()))
        await begun.wait()
        for _ in range(3):
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done()
        ends.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert done == [1]
        if fails:
            with pytest.raises(ValueError, match="work failed"):
                await cache.finished(work())
        else:
            assert await cache.finished(work()) == 1

    asyncio.run(main())


@EVERY_KIND
def test_a_record_of_an_unknown_kind_that_is_gone_leaves_both_caches(store_dsn: str, kind: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        for primary in (True, False):
            await _take_login(env, hub, record, kind, RELEASED, at=(5, 0, primary))
        del hub.served[record]
        env.hub.records.pop((ALICE, kind), None)
        assert await subscriptions.fetch_named(env.context, record) is None
        for primary in (True, False):
            assert await _held(env, record, kind, primary=primary) is None

    run(store_dsn, body)


@EVERY_KIND
def test_the_deletion_of_a_record_never_takes_the_one_that_replaced_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The owner logged in anew. Another read brings that record while the read after the `404` fails: it stays."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        former, present, read = uuid7(), uuid7(), cache.fetch
        await _take_login(env, hub, former, kind, RELEASED, at=(5, 0, True))
        del hub.served[former]

        async def failed(*_args: Any) -> None:
            monkeypatch.setattr(cache, "fetch", read)
            await _take_login(env, hub, present, kind, RELEASED, at=(1, 10, True))
            raise HubTransportError("hub_unreachable")

        monkeypatch.setattr(cache, "fetch", failed)
        assert await subscriptions.fetch(env.context, former, kind) is None
        async with env.pool.connection() as conn:
            login = await cache.login_of(conn, ALICE, kind)
        assert login is not None
        assert login[0] == present

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_login_deleted_while_it_is_opened_serves_nobody(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, primary: bool
) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record, load = uuid7(), cache._key
        await _take_login(env, hub, record, kind, RELEASED, at=(4, 0, primary))
        async with env.pool.connection() as conn:
            copy = None if primary else await subscriptions.cached(conn, record, kind)

        async def loaded(*args: Any) -> bytes:
            monkeypatch.setattr(cache, "_key", load)
            key = await load(*args)
            del hub.served[record]
            env.hub.records.pop((ALICE, kind), None)
            assert await subscriptions.fetch(env.context, record, kind) is None
            return key

        monkeypatch.setattr(cache, "_key", loaded)
        opening: Any = cache.opened_copy(env.context, ALICE, kind)
        if copy is not None:
            opening = subscriptions.opened(env.context, copy, serving=True)
        with pytest.raises(CredentialUnavailable, match="invalid"):
            async with opening:
                pytest.fail("a deleted login was opened")

    run(store_dsn, body)


class Between:
    """A connection to the store on which something happens right after its first statement."""

    def __init__(self, conn: Any, happens: Callable[[], Awaitable[object]]) -> None:
        self.conn = conn
        self.happens: Callable[[], Awaitable[object]] | None = happens

    async def execute(self, *args: Any) -> Any:
        found = await self.conn.execute(*args)
        if self.happens is not None:
            happens, self.happens = self.happens, None
            await happens()
        return found


@EVERY_KIND
@EITHER_CACHE
def test_a_login_that_leaves_its_cache_meanwhile_is_still_known(store_dsn: str, kind: str, primary: bool) -> None:
    """What a cache holds and what left one are read at once, so a purge in between hides no login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 5, at=0, primary=primary)
        assert await _read(env, record, kind, primary=primary) == 5

        async def leaves() -> None:
            await (cache.purge(env.context, ALICE, kind) if primary else subscriptions.purge(env.context, record, kind))

        async with env.pool.connection() as conn:
            between: Any = Between(conn, leaves)
            known = await cache._known(between, record, kind)
            assert [one["version"] for one in known.above(1)] == [5]
            left = await cache._known(conn, record, kind)
            assert ([one["version"] for one in left.above(1)], left.held) == ([5], [])

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("at", [0.0, 60.0], ids=["same-time", "clock-ahead"])
def test_a_login_that_stores_a_deleted_record_again_begins_a_generation(store_dsn: str, kind: str, at: float) -> None:
    """This device writes version 1 under the ID of the version 5 it held. Every reader tells the two apart by the time:
    this device refuses version 4 from before, and one that missed the deletion takes the login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 5, at=at, primary=False)
        assert await _read(env, record, kind, primary=False) == 5
        former = hub.served.pop(record).record
        login = subscription_body("double-subscription-token-own")
        assert await subscriptions.store_login(env.context, ALICE, record, login, _login_request(env), kind=kind) == 1
        again = hub.served[record].record
        assert cache.stored_again(former, again)
        began = await env.rows("SELECT began FROM runner.subscription_generation WHERE id = %s", record)
        assert began == [(again["header"]["ts"],)]
        _offer(hub, record, kind, 4, at=-10, primary=False)
        assert await _read(env, record, kind, primary=False) == 1

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_a_generation_ends_once_the_deleted_record_is_long_gone(store_dsn: str, kind: str, primary: bool) -> None:
    """The row of a record a cache holds stays however old it is. After the deletion its days begin anew with every
    former version the hub still serves; without one the row goes, so none is kept for ever."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()

        async def after(days: int) -> tuple[int, int]:
            """The rows a round deletes `days` days later, and those it leaves."""
            async with env.pool.connection() as conn, conn.transaction():
                await conn.execute(
                    "UPDATE runner.subscription_generation SET changed_at = changed_at - make_interval(days => %s)",
                    (days,),
                )
            async with env.pool.connection() as conn, conn.transaction():
                deleted = await cache.prune_generations(conn)
            return deleted, len(await env.rows("SELECT 1 FROM runner.subscription_generation"))

        for version, at in ((5, 0.0), (1, 10.0)):
            _offer(hub, record, kind, version, at=at, primary=primary)
            assert await _read(env, record, kind, primary=primary) == version
        assert await after(cache.GENERATION_KEEP_DAYS + 1) == (0, 1)  # held
        del hub.served[record]
        env.hub.records.pop((ALICE, kind), None)
        assert await _read(env, record, kind, primary=primary) is None
        assert await after(cache.GENERATION_KEEP_DAYS - 1) == (0, 1)  # from the deletion on
        _offer(hub, record, kind, 4, at=-10, primary=primary)
        assert await _read(env, record, kind, primary=primary) is None
        assert await after(cache.GENERATION_KEEP_DAYS - 1) == (0, 1)  # from the refused version on
        async with env.pool.connection() as other, other.transaction():
            await cache.lock_generation(other, hub.served[record].record)
            assert await after(2) == (0, 1)  # its record is being written: left to the next round
        assert await after(0) == (1, 0)

    run(store_dsn, body)


@EVERY_KIND
@EITHER_CACHE
def test_the_retention_never_ends_a_generation_right_after_a_refusal(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str, primary: bool
) -> None:
    """The boundary is old and the record in no cache. A round of the retention runs once the former version was refused
    and before that is audited: the time of the refusal is stored already."""
    rejects = audit.reject
    deleted: list[int] = []

    async def body(env: Env, hub: SubscriptionHub) -> None:
        async def reject(*args: Any, **kwargs: Any) -> None:
            async with env.pool.connection() as conn, conn.transaction():
                deleted.append(await cache.prune_generations(conn))
            await rejects(*args, **kwargs)

        await env.add_ck()
        record = uuid7()
        for version, at in ((5, 0.0), (1, 10.0)):
            _offer(hub, record, kind, version, at=at, primary=primary)
            assert await _read(env, record, kind, primary=primary) == version
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
            await conn.execute("DELETE FROM runner.subscription_cache")
            await conn.execute(
                "UPDATE runner.subscription_generation SET changed_at = changed_at - make_interval(days => %s)",
                (cache.GENERATION_KEEP_DAYS + 1,),
            )
        monkeypatch.setattr(audit, "reject", reject)
        _offer(hub, record, kind, 4, at=-10, primary=primary)
        assert [await _read(env, record, kind, primary=primary) for _ in range(2)] == [None, None]
        assert deleted == [0, 0]

    run(store_dsn, body)


@pytest.mark.parametrize("first", [True, False], ids=["owner-first", "id-first"])
def test_a_reset_one_cache_saw_holds_for_the_other(store_dsn: str, first: bool) -> None:
    """The primary record of the first program is kept under its owner and by its ID."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, KIND, 5, at=0, primary=True)
        assert await _read(env, record, KIND, primary=first) == 5
        _offer(hub, record, KIND, 1, at=10, primary=True)
        assert await _read(env, record, KIND, primary=first) == 1
        _offer(hub, record, KIND, 4, at=-10, primary=True)
        assert await _read(env, record, KIND, primary=not first) is None
        _offer(hub, record, KIND, 2, at=20, primary=True)
        assert await _read(env, record, KIND, primary=not first) == 2

    run(store_dsn, body)


def test_a_further_record_that_returns_as_the_primary_one_begins_a_generation(store_dsn: str) -> None:
    """The second program keeps its primary record under its owner alone: the list drops the copy by ID, and what it
    was is still known."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, PROGRAM_KIND, 5, at=0, primary=False)
        assert await _read(env, record, PROGRAM_KIND, primary=False) == 5
        _offer(hub, record, PROGRAM_KIND, 1, at=10, primary=True)
        assert await subscriptions.sync_owner(env.context, ALICE, PROGRAM_KIND) is True
        assert await _read(env, record, PROGRAM_KIND, primary=True) == 1
        _offer(hub, record, PROGRAM_KIND, 4, at=-10, primary=True)
        assert await _read(env, record, PROGRAM_KIND, primary=True) == 1
        with pytest.raises(RecordRefused, match="version_conflict"):  # also where it is answered uncached
            await subscriptions.fetch(env.context, record, PROGRAM_KIND)

    run(store_dsn, body)


@pytest.mark.parametrize("held", [None, 1, 2])
def test_a_refused_record_is_asked_for_with_every_list_but_not_for_a_proof(store_dsn: str, held: int | None) -> None:
    """`held`: the version cached here, None for no record; the refused answer is version 2."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        if held is not None:
            hub.add(subscription_body(), owner=ALICE, version=held, record_id=record)
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        hub.add(subscription_body(), owner=ALICE, version=2, record_id=record)
        hub.served[record].record["sig"] = make_record({"token": "other"})["sig"]
        with pytest.raises(RecordRefused):
            await subscriptions.fetch(env.context, record)
        hub.asked.clear()
        assert await subscriptions.held_at_hub(env.context, ALICE, record) == subscriptions.STORED
        assert hub.asked == []
        assert await subscriptions.sync_owner(env.context, ALICE) is True
        assert hub.asked == [record]

    run(store_dsn, body)


@pytest.mark.parametrize("now", ["gone", "primary"])
def test_a_refused_answer_is_forgotten_once_nobody_asks_by_the_records_id(store_dsn: str, now: str) -> None:
    """Otherwise it says of every later login of the record that it is a former one (`quota.unopened`)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        login = {"token": "t", "refresh_token": "r", "account_id": "a"}
        record = hub.add(login, owner=ALICE, kind=PROGRAM_KIND)
        hub.served[record].record["sig"] = make_record({"token": "other"})["sig"]
        for _ in range(2):  # it stands while the list names the record as a further one
            assert await subscriptions.sync_owner(env.context, ALICE, PROGRAM_KIND) is True
            assert list(cache.refused(env.context)) == [(record, PROGRAM_KIND)]
        if now == "gone":
            del hub.served[record]
        else:
            hub.add(login, owner=ALICE, kind=PROGRAM_KIND, primary=True, record_id=record)
        assert await subscriptions.sync_owner(env.context, ALICE, PROGRAM_KIND) is True
        assert cache.refused(env.context) == {}

    run(store_dsn, body)


def test_a_record_that_does_not_open_is_unavailable(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record_id = hub.add(subscription_body(), owner=ALICE)
        found = await subscriptions.fetch(env.context, record_id)
        assert found is not None
        broken = found.__class__(found.id, BOB, False, 1, found.record)  # verified against another owner
        with pytest.raises(CredentialUnavailable, match="invalid"):
            async with subscriptions.opened(env.context, broken):
                pass
        wrong_key = make_record(subscription_body(), owner=ALICE, kind=KIND, record_id=record_id, key=ck(BOB))
        with pytest.raises(CredentialUnavailable, match="invalid"):
            async with subscriptions.opened(env.context, found.__class__(record_id, ALICE, False, 1, wrong_key)):
                pass
        listed = make_record(["not", "an", "object"], owner=ALICE, kind=KIND, record_id=record_id)  # type: ignore[arg-type]
        with pytest.raises(CredentialUnavailable, match="invalid"):
            async with subscriptions.opened(env.context, found.__class__(record_id, ALICE, False, 1, listed)):
                pass

    run(store_dsn, body)


def test_a_login_creates_a_record_or_keeps_name_note_and_use(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        request = _login_request(env)
        new_id = "01930099-0000-7000-8000-0000000000a1"
        fields = {"token": "double-new-token", "email": "new@example.com", "kind": "setup_token", "name": "Spare"}
        assert await subscriptions.store_login(env.context, ALICE, new_id, fields, request) == 1
        assert hub.opened(new_id) == fields
        assert hub.puts[-1]["request_id"] == request
        use = {"pool": True, "orgs": []}
        existing = hub.add(subscription_body(token=None, name="Team", note="for reviews", use=use), owner=ALICE)
        login = {"token": "double-again-token", "email": "x@example.com", "kind": "setup_token", "note": "new"}
        assert await subscriptions.store_login(env.context, ALICE, existing, login, request) == 2
        assert hub.opened(existing) == {**login, "name": "Team", "use": use}
        async with env.pool.connection() as conn:
            cached = await subscriptions.cached(conn, existing)
        assert cached is not None
        assert cached.version == 2
        assert "double-again-token" not in env.log()

    run(store_dsn, body)


def _provider(env: Env, answer: httpx.Response | Exception) -> list[str]:
    """The provider's profile endpoint for the tokens of this test; the paths it was asked for."""
    asked: list[str] = []

    def profile(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if isinstance(answer, Exception):
            raise answer
        return answer

    transport = httpx.MockTransport(profile)
    env.context.quota_options = QuotaOptions(client=lambda: httpx.AsyncClient(transport=transport))
    return asked


NEW_ID = "01930099-0000-7000-8000-0000000000a3"


def test_a_login_sends_its_address_with_the_record(store_dsn: str) -> None:
    """ADR-1892 section 6e: in the one request that stores the record, for its owner and for every organization the
    record concerns whose key this device holds - the ones its `use` names and the ones the hub names."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        request = _login_request(env)
        fields = {"token": "t", "email": "team@example.com", "kind": "oauth_login"}
        assert await subscriptions.store_login(env.context, ALICE, NEW_ID, fields, request) == 1
        assert opened_addresses(hub.puts[-1]) == ("team@example.com", {})
        used = {**fields, "use": {"pool": False, "orgs": [ORG_A, uuid7()]}}  # of the other one no key is held
        assert await subscriptions.store_login(env.context, ALICE, NEW_ID, used, request) == 2
        assert opened_addresses(hub.puts[-1]) == ("team@example.com", {ORG_A: "team@example.com"})
        other = hub.add(subscription_body(), owner=ALICE)
        env.hub.addressed = [{"id": other, "sealed": [], "due": [ORG_A]}]
        assert await subscriptions.store_login(env.context, ALICE, other, fields, request) == 2
        assert opened_addresses(hub.puts[-1]) == ("team@example.com", {ORG_A: "team@example.com"})
        env.hub.addressed = [{"id": "out of form"}]  # the hub's answer is no condition of a login
        assert await subscriptions.store_login(env.context, ALICE, other, fields, request) == 3
        assert opened_addresses(hub.puts[-1]) == ("team@example.com", {})
        assert "team@example.com" not in env.log()

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("section", "sent"), [({"api": 10}, False), ({"api": 10, "outcomes": True, "addresses": True}, True)]
)
def test_only_a_hub_that_takes_it_gets_the_address_of_a_login(
    store_dsn: str, section: dict[str, Any], sent: bool
) -> None:
    """An older hub refuses unknown fields: a login ordered through it is stored as before."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        service = session_service.SessionService.__new__(session_service.SessionService)
        service.env = SimpleNamespace(desired={"subscriptions": section})  # type: ignore[assignment]
        setattr(env.context, session_service.ATTRIBUTE, service)
        record = {"header": {"owner": ALICE, "id": NEW_ID, "epoch": 1}}
        fields = await addresses.sealed(env.context, record, "team@example.com", {})
        assert set(fields) == ({"address", "addresses"} if sent else set())

    run(store_dsn, body)


def test_a_login_of_an_organization_needs_that_organizations_key(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck(owner=ORG_A)
        request = uuid7()
        env.hub.stored_requests[request] = Stored({"header": {"id": request, "user": ORG_A, "follows": ""}})
        fields = {"token": "t", "email": "team@example.com", "kind": "oauth_login"}
        assert await subscriptions.store_login(env.context, ORG_A, NEW_ID, fields, request) == 1
        assert opened_addresses(hub.puts[-1]) == ("team@example.com", {ORG_A: "team@example.com"})
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'org'")
        with pytest.raises(CredentialUnavailable, match="key_missing"):
            await subscriptions.store_login(env.context, ORG_A, NEW_ID, fields, request)
        assert len(hub.puts) == 1

    run(store_dsn, body)


def test_a_login_without_an_address_asks_the_provider_and_stores_nothing_unnamed(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        request = _login_request(env)
        fields = {"token": "t", "email": None, "kind": "oauth_login"}
        answers: tuple[tuple[httpx.Response | Exception, str], ...] = (
            (httpx.Response(403), "no_address"),
            (httpx.Response(200, json={"account": {}}), "no_address"),
            (httpx.Response(500), "address_unread"),
            (httpx.ConnectError("no route"), "address_unread"),
        )
        for answer, reason in answers:
            _provider(env, answer)
            with pytest.raises(CredentialUnavailable, match=reason):
                await subscriptions.store_login(env.context, ALICE, NEW_ID, fields, request)
        assert (hub.puts, hub.served) == ([], {})
        asked = _provider(env, httpx.Response(200, json={"account": {"email": "holder@example.com"}}))
        assert await subscriptions.store_login(env.context, ALICE, NEW_ID, fields, request) == 1
        assert asked == ["/api/oauth/profile"]
        assert hub.opened(NEW_ID)["email"] == "holder@example.com"
        assert opened_addresses(hub.puts[-1]) == ("holder@example.com", {})

    run(store_dsn, body)


def test_a_refused_organization_never_costs_a_finished_login(store_dsn: str) -> None:
    """Only the owner's address is required of a login: the same record goes once more without the other ones."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        request = _login_request(env)
        fields = {
            "token": "t",
            "email": "team@example.com",
            "kind": "oauth_login",
            "use": {"pool": False, "orgs": [ORG_A]},
        }
        refusal = (400, {"error": "request_invalid", "detail": {"pointers": ["/addresses/0/epoch"]}})
        hub.put_refusals[:] = [refusal]
        assert await subscriptions.store_login(env.context, ALICE, NEW_ID, fields, request) == 1
        first, second = hub.puts
        assert first["record"] == second["record"]
        assert [set(opened_addresses(sent)[1]) for sent in (first, second)] == [{ORG_A}, set()]
        for other in (refusal, (400, {"error": "request_invalid", "detail": {"pointers": ["/address"]}})):
            hub.put_refusals[:] = [other, other]
            with pytest.raises(CredentialUnavailable) as caught:
                await subscriptions.store_login(env.context, ALICE, NEW_ID, fields, request)
            assert caught.value.code == "request_invalid"

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("pointer", "reason", "code"),
    [("/address", "no_address", "token_invalid"), ("/addresses", "key_missing", "credential_missing")],
)
def test_the_hubs_refusal_of_a_login_without_an_address_has_its_own_reason(
    store_dsn: str, pointer: str, reason: str, code: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        fields = {"token": "t", "email": "team@example.com", "kind": "oauth_login"}
        detail = {"pointers": [pointer], "reason": "address_required"}
        hub.put_refusals[:] = [(400, {"error": "request_invalid", "detail": detail})]
        with pytest.raises(CredentialUnavailable) as caught:
            await subscriptions.store_login(env.context, ALICE, NEW_ID, fields, _login_request(env))
        assert (caught.value.reason, caught.value.code) == (reason, "address_required")
        assert addresses.failure_code(caught.value.reason) == code
        assert (len(hub.puts), hub.served) == (1, {})

    run(store_dsn, body)


def test_a_change_without_a_token_creates_nothing_and_keeps_the_address(store_dsn: str) -> None:
    """The removal of a pool secret (`relay.secrets.import_pool`) is no login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        fields = {"name": "pool-a", "use": {"pool": False, "orgs": []}}
        assert await subscriptions.store_login(env.context, ALICE, NEW_ID, fields, None) == 0
        assert hub.puts == []
        record = hub.add(subscription_body(use={"pool": True, "orgs": []}), owner=ALICE)
        assert await subscriptions.store_login(env.context, ALICE, record, fields, None) == 2
        assert hub.opened(record) == {**fields, "email": "team@example.com"}
        assert not {"address", "addresses"} & set(hub.puts[-1])

    run(store_dsn, body)


@EVERY_KIND
def test_a_new_record_of_an_organization_names_it_for_the_first_program(store_dsn: str, kind: str) -> None:
    """ADR-1882, amendment of 2026-12-27: an older runner refuses an organization's record of the first program whose
    body names no use, so a login seals the organization into a new one; it opens one of the second program without. A
    later login keeps what the record says, also that it says nothing, and a person's new record names nobody."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        await env.add_ck(owner=ORG_A)
        request = "01930099-0000-7000-8000-0000000000b0"
        env.hub.stored_requests[request] = Stored({"header": {"id": request, "user": ORG_A, "follows": ""}})
        fields: dict[str, Any] = {"token": "double-token", "kind": "oauth_login", "email": "team@example.com"}
        if kind == PROGRAM_KIND:
            fields |= {"account_id": "account", "refresh_token": "double", "expires_at": "2026-12-30T00:00:00.000Z"}
        new, stored = "01930099-0000-7000-8000-0000000000b1", "01930099-0000-7000-8000-0000000000b2"
        assert await subscriptions.store_login(env.context, ORG_A, new, fields, request, kind=kind) == 1
        named = {"use": {"pool": False, "orgs": [ORG_A]}} if kind == KIND else {}
        assert hub.opened(new) == {**fields, **named}
        assert await subscriptions.store_login(env.context, ORG_A, new, fields, request, kind=kind) == 2
        assert hub.opened(new) == {**fields, **named}
        hub.add(dict(fields), owner=ORG_A, kind=kind, record_id=stored)
        assert await subscriptions.store_login(env.context, ORG_A, stored, fields, request, kind=kind) == 2
        assert hub.opened(stored) == fields

    run(store_dsn, body)


@EVERY_KIND
def test_a_login_no_person_chose_never_replaces_another_account(store_dsn: str, kind: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        request = _login_request(env)
        record_id = hub.add(subscription_body(email="team@example.com", name="Team"), owner=ALICE, kind=kind)
        other = {"token": "double-other-token", "email": "other@example.com", "kind": "oauth_login"}
        for fields in (other, {**other, "email": None}):
            with pytest.raises(CredentialUnavailable) as caught:
                await subscriptions.store_login(
                    env.context, ALICE, record_id, fields, request, kind=kind, same_account=True
                )
            assert (caught.value.reason, caught.value.code) == ("refused", subscriptions.OTHER_ACCOUNT)
        assert hub.puts == []
        same = {**other, "email": "Team@example.com"}
        found = await subscriptions.store_login(
            env.context, ALICE, record_id, same, request, kind=kind, same_account=True
        )
        assert found == 2
        # the login of a person may change the account
        assert await subscriptions.store_login(env.context, ALICE, record_id, other, request, kind=kind) == 3
        assert hub.opened(record_id) == {**other, "name": "Team"}

    run(store_dsn, body)


def test_a_login_never_writes_the_primary_or_anothers_record(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        await env.add_ck(BOB)
        request = _login_request(env)
        primary = hub.add(subscription_body(), owner=ALICE, primary=True)
        fields = {"token": "t", "email": "t@example.com", "kind": "setup_token"}
        with pytest.raises(CredentialUnavailable, match="refused") as caught:
            await subscriptions.store_login(env.context, ALICE, primary, fields, request)
        assert caught.value.code == "primary"
        theirs = hub.add(subscription_body(), owner=BOB, author="bob")
        with pytest.raises(CredentialUnavailable, match="refused") as caught:
            await subscriptions.store_login(env.context, ALICE, theirs, fields, request)
        assert caught.value.code == "owner"

    run(store_dsn, body)


def test_a_login_retries_a_concurrent_write_and_reports_refusals(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        request = _login_request(env)
        record_id = "01930099-0000-7000-8000-0000000000a2"
        fields = {"token": "t", "email": "t@example.com", "kind": "setup_token"}
        with pytest.raises(CredentialUnavailable, match="key_missing"):
            await subscriptions.store_login(env.context, ALICE, record_id, fields, request)
        await env.add_ck()
        conflict = (409, {"error": "version_conflict", "detail": {"expected": 0}})
        hub.put_refusals[:] = [conflict, conflict]
        assert await subscriptions.store_login(env.context, ALICE, record_id, fields, request) == 1
        hub.put_refusals[:] = [conflict, conflict, conflict]
        with pytest.raises(CredentialUnavailable) as caught:
            await subscriptions.store_login(env.context, ALICE, record_id, fields, request)
        assert (caught.value.reason, caught.value.code) == ("refused", "version_conflict")
        hub.put_refusals[:] = [(403, {"error": "forbidden"})]
        with pytest.raises(CredentialUnavailable) as caught:
            await subscriptions.store_login(env.context, ALICE, record_id, fields, request)
        assert caught.value.code == "forbidden"
        hub.put_refusals[:] = [(200, {"version": 0})]
        with pytest.raises(CredentialUnavailable) as caught:
            await subscriptions.store_login(env.context, ALICE, record_id, fields, request)
        assert caught.value.code == "response_invalid"

    run(store_dsn, body)


def test_a_record_under_an_older_epoch_is_resealed(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record_id = hub.add(subscription_body(name="Team"), owner=ALICE)
        found = await subscriptions.fetch(env.context, record_id)
        assert found is not None
        assert await subscriptions.reseal(env.context, found) is False  # already under the newest epoch
        await env.add_ck(epoch=2)
        env.hub.ck_epoch = 2
        primary = found.__class__(found.id, ALICE, True, found.version, found.record)
        assert await subscriptions.reseal(env.context, primary) is False
        hub.put_refusals[:] = [(409, {"error": "version_conflict", "detail": {"expected": 3}})]
        assert await subscriptions.reseal(env.context, found) is False
        hub.put_refusals[:] = [(403, {"error": "forbidden"})]
        assert await subscriptions.reseal(env.context, found) is False
        assert f"reseal_failed id={record_id} reason=refused" in env.log()
        assert await subscriptions.reseal(env.context, found) is True
        assert hub.opened(record_id) == subscription_body(name="Team")
        assert hub.served[record_id].record["header"]["epoch"] == 2
        assert not {"request_id", "address", "addresses"} & set(hub.puts[-1])
        assert f"resealed id={record_id} epoch=2" in env.log()
        broken = found.__class__(found.id, BOB, False, found.version, found.record)
        assert await subscriptions.reseal(env.context, broken) is False

    run(store_dsn, body)


@EVERY_KIND
def test_no_login_from_before_a_reset_is_sealed_under_the_newest_epoch(store_dsn: str, kind: str) -> None:
    """The record was stored again without the release, and the hub is back at the former version, which has it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        former = await _take_login(env, hub, record, kind, RELEASED, at=(4, -20, False))
        found = await subscriptions.fetch(env.context, record, kind)
        assert found is not None
        await _take_login(env, hub, record, kind, WITHDRAWN, at=(1, -10, False))
        hub.served[record] = Served(ALICE, False, former)
        await env.add_ck(epoch=2)
        env.hub.ck_epoch = 2
        assert await subscriptions.reseal(env.context, found) is False
        assert hub.served[record].record == former

    run(store_dsn, body)


def test_a_lost_answer_is_a_transport_error(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record_id = hub.add(subscription_body(), owner=ALICE)

        def lost(_method: str, _target: str, _body: Any) -> tuple[int, dict[str, Any]]:
            raise httpx.ReadError("connection lost")

        hub.hub.route = lost  # type: ignore[method-assign,assignment]
        assert await subscriptions.sync_owner(env.context, ALICE) is False
        assert f"list_failed owner={ALICE}" in env.log()
        del record_id

    run(store_dsn, body)


def test_the_reconcile_step_and_the_hint_list_the_changed_owners_subscriptions(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record_id = hub.add(subscription_body(name="One"), owner=ALICE)
        env.hub.changed = [ALICE]
        (step,) = STEPS
        await step.run(await env.desired())
        async with env.pool.connection() as conn:
            found = await subscriptions.cached(conn, record_id)
        assert found is not None
        hub.add(subscription_body(name="Two"), owner=ALICE, version=2, record_id=record_id)
        await HINTS["credentials"](env.context, {"owner_id": ALICE})
        async with env.pool.connection() as conn:
            found = await subscriptions.cached(conn, record_id)
        assert found is not None
        assert found.version == 2

    run(store_dsn, body)


def _asked(env: Env, record: str) -> int:
    """How often the hub was asked for the record by its ID."""
    return sum(item.method == "GET" and record in item.target for item in env.hub.requests)


@EVERY_KIND
def test_a_notice_finds_a_further_login_stored_again_at_its_version(store_dsn: str, kind: str) -> None:
    """The list of an older hub names the version alone, which did not change: only the notice makes the device read
    the record, once."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        hub.signatures = False
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 1, at=0, primary=False)
        assert await _read(env, record, kind, primary=False) == 1
        _offer(hub, record, kind, 1, at=10, primary=False)
        present, asked = (record, 1, hub.served[record].record["sig"]), _asked(env, record)
        assert await subscriptions.sync_owner(env.context, ALICE, kind)
        assert (await _stands(env, present, primary=False), _asked(env, record)) == (False, asked)
        subscriptions.noticed(env.context, ALICE)
        for _list in range(3):
            assert await subscriptions.sync_owner(env.context, ALICE, kind)
            assert (await _stands(env, present, primary=False), _asked(env, record)) == (True, asked + 1)

    run(store_dsn, body)


@EVERY_KIND
def test_a_list_with_signatures_finds_a_login_stored_again_without_a_notice(store_dsn: str, kind: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 1, at=0, primary=False)
        assert await _read(env, record, kind, primary=False) == 1
        _offer(hub, record, kind, 1, at=10, primary=False)
        present, asked = (record, 1, hub.served[record].record["sig"]), _asked(env, record)
        for _list in range(2):
            assert await subscriptions.sync_owner(env.context, ALICE, kind)
            assert (await _stands(env, present, primary=False), _asked(env, record)) == (True, asked + 1)

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("signatures", [True, False], ids=["signed", "older-hub"])
def test_a_notice_reads_only_the_record_that_changed(store_dsn: str, kind: str, signatures: bool) -> None:
    """One of an owner's records changes: the notice names the owner alone, and the signatures of the list tell which
    records this device holds already. Towards an older hub every one is read, as before."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        hub.signatures = signatures
        await env.add_ck()
        records = [uuid7() for _ in range(4)]
        for record in records:
            _offer(hub, record, kind, 1, at=0, primary=False)
        assert await subscriptions.sync_owner(env.context, ALICE, kind)
        before = [_asked(env, record) for record in records]
        _offer(hub, records[2], kind, 2, at=10, primary=False)
        subscriptions.noticed(env.context, ALICE)
        for _list in range(2):
            assert await subscriptions.sync_owner(env.context, ALICE, kind)
            read = [_asked(env, record) - count for record, count in zip(records, before, strict=True)]
            assert read == ([0, 0, 1, 0] if signatures else [1, 1, 1, 1])
        assert await _held(env, records[2], kind, primary=False) == 2
        assert not cache.owed(env.context).keys() & {(record, kind) for record in records}

    run(store_dsn, body)


@EVERY_KIND
def test_what_a_notice_owes_is_repeated_only_while_the_hub_cannot_answer(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        answers = [HubRefusal(503, "unavailable"), HubRefusal(403, "forbidden")]
        tried: list[str] = []

        async def fetch(_context: Any, record_id: str, _kind: str = KIND) -> None:
            tried.append(record_id)
            raise answers.pop(0)

        hub.signatures = False  # the version alone: the record this device holds is owed a read
        await env.add_ck()
        record = uuid7()
        _offer(hub, record, kind, 1, at=0, primary=False)
        assert await _read(env, record, kind, primary=False) == 1
        monkeypatch.setattr(subscriptions, "fetch", fetch)
        subscriptions.noticed(env.context, ALICE)
        for expected in (1, 2, 2):  # `503`: again with the next list; `403`: that would fail again
            assert await subscriptions.sync_owner(env.context, ALICE, kind)
            assert tried == [record] * expected

    run(store_dsn, body)
