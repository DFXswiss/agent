"""U-RUN-credentials (ADR-1882 as amended on 2026-12-24 and 2026-12-27): the subscriptions of the second agent program
of an organization and of a person by record ID. The primary record stays in the cache of one record per owner and
kind, every further one is kept by its ID; no record evicts another, an ordered record is opened as exactly that record
or not at all, a login writes exactly the named one, and a purge names the record it deleted. Real store, keys, seals
and verified organization logs; the hub's endpoints are the kit's (`SubscriptionHub`). Every token is a test double."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.credentials.hints import HANDLERS as HINTS
from agent_runner.credentials.reconcile import STEPS
from agent_runner.crypto.ids import uuid7
from agent_runner.model import access, gateways, operator, ordered, orders
from agent_runner.relay import book as books
from agent_runner.relay import families
from agent_runner.relay.resolver import ExecutorResolver
from agent_runner.sessions.records import time_text

from ..held import no_frame_kept
from .identity_kit import ORG_A
from .kit import ALICE, BOB, WALL, Env, Stored, kit_env, opened_addresses, seal_request
from .subscription_kit import EVERY_KIND, KIND, PROGRAM_KIND, Served, SubscriptionHub, subscription_body

Body = Callable[[Env, SubscriptionHub], Awaitable[None]]
DESIRED = {"subscriptions": {"api": program_records.API}}
PERSONAL = {"subscriptions": {"api": program_records.PERSONAL_API}}
"""The desired state of a hub that lists a person's further records of the second program."""
MAILBOX = {
    "imap_host": "imap.example.test",
    "imap_port": 993,
    "imap_user": "team@example.test",
    "imap_password": "mailbox-password",
    "email": "team@example.test",
}


def login(token: str, **extra: Any) -> dict[str, Any]:
    return {
        "token": token,
        "refresh_token": f"{token}-refresh",
        "account_id": f"account-{token}",
        "expires_at": time_text(WALL + 86_400),
        "kind": "oauth_login",
        "email": f"{token}@example.com",
        **extra,
    }


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            await env.add_ck(owner=ORG_A)
            await body(env, SubscriptionHub(env.hub).install())

    asyncio.run(main())


def org_request(env: Env) -> str:
    """An open login request the hub accepts for the organization's records."""
    request_id = uuid7()
    env.hub.stored_requests[request_id] = Stored({"header": {"id": request_id, "user": ORG_A, "follows": ""}})
    return request_id


def person_request(env: Env) -> str:
    """An open login request of the person `ALICE`."""
    request_id = uuid7()
    env.hub.stored_requests[request_id] = Stored({"header": {"id": request_id, "user": ALICE, "follows": ""}})
    return request_id


def three(hub: SubscriptionHub) -> tuple[str, str, str]:
    primary = hub.add(login("one"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)
    second = hub.add(login("two"), owner=ORG_A, kind=PROGRAM_KIND)
    third = hub.add(login("three"), owner=ORG_A, kind=PROGRAM_KIND)
    return primary, second, third


async def token_of(env: Env, record_id: str, org: str = ORG_A) -> str:
    async with program_records.opened(env.context, org, PROGRAM_KIND, record_id) as (header, body):
        assert (header["id"], header["owner"]) == (record_id, org)
        return str(body["token"])


async def by_id(env: Env, owner: str = ORG_A) -> list[str]:
    async with env.pool.connection() as conn:
        return [item.id for item in await subscriptions.cached_of(conn, owner, PROGRAM_KIND)]


def gets(env: Env) -> list[str]:
    return [item.target for item in env.hub.requests if item.method == "GET"]


def test_the_records_of_an_organization_are_cached_side_by_side(store_dsn: str) -> None:
    """No record evicts another: once read, each opens from this device's store without another call of the hub."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        records = three(hub)
        for _round in range(2):
            assert [await token_of(env, record_id) for record_id in records] == ["one", "two", "three"]
        assert await by_id(env) == sorted(records[1:])
        [(owner, kind, version, record)] = await env.cache_rows()
        assert (owner, kind, version, record["header"]["id"]) == (ORG_A, PROGRAM_KIND, 1, records[0])
        before = len(gets(env))
        assert [await token_of(env, record_id) for record_id in records] == ["one", "two", "three"]
        assert len(gets(env)) == before
        async with env.pool.connection() as conn:
            for record_id in records:
                assert await program_records.held(conn, ORG_A, PROGRAM_KIND, record_id)
                assert not await program_records.held(conn, ALICE, PROGRAM_KIND, record_id)

    run(store_dsn, body)


def test_a_reader_of_the_first_program_never_meets_a_record_of_the_second(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        first = hub.add(subscription_body(), owner=ORG_A)
        _primary, second, third = three(hub)
        assert await subscriptions.sync_owner(env.context, ORG_A)
        assert await program_records.sync(env.context, ORG_A, DESIRED)
        async with env.pool.connection() as conn:
            assert [item.id for item in await subscriptions.cached_of(conn, ORG_A)] == [first]
            assert await subscriptions.cached(conn, second) is None
            assert await subscriptions.cached(conn, first, PROGRAM_KIND) is None
        assert await by_id(env) == sorted([second, third])

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["unknown", "of_the_person", "no_primary"])
def test_a_wrong_record_id_opens_nothing(store_dsn: str, case: str) -> None:
    """Never another record of the organization and never the owner's own: the order is `unreadable` - `absent` when
    the organization holds no record at all -, after a fixed number of calls of the hub."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        wrong = uuid7()
        if case != "no_primary":
            three(hub)
        if case == "of_the_person":
            wrong = hub.add(login("own"), owner=ALICE, kind=PROGRAM_KIND, primary=True)
            assert await cache.fetch(env.context, ALICE, PROGRAM_KIND) is not None
        for _round in range(2):
            before = len(gets(env))
            with pytest.raises(ordered.Refused) as refused:
                await ordered._org_opened(env.context, ORG_A, PROGRAM_KIND, wrong)
            assert refused.value.reason == (orders.ABSENT if case == "no_primary" else orders.UNREADABLE)
            assert len(gets(env)) - before <= 3

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["unknown", "no_primary", "elsewhere", "found_later"])
def test_a_record_that_does_not_open_at_once_leaves_no_failure_behind(store_dsn: str, case: str) -> None:
    """The frame of `_open` names the opened record: a failure it kept would hold both until a garbage collection."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        wrong = uuid7()
        if case == "unknown":
            three(hub)
        elif case == "elsewhere":
            wrong = hub.add(login("own"), owner=ALICE, kind=PROGRAM_KIND, primary=True)
            assert await cache.fetch(env.context, ALICE, PROGRAM_KIND) is not None
        elif case == "found_later":  # no primary record opens, the further one does
            wrong = hub.add(login("two"), owner=ORG_A, kind=PROGRAM_KIND)
        opened = 0
        with no_frame_kept(program_records._open), contextlib.suppress(CredentialUnavailable):
            assert await token_of(env, wrong) == "two"
            opened += 1
        assert opened == (case == "found_later")

    run(store_dsn, body)


@pytest.mark.parametrize("read", ["the_new_one", "still_the_former"])
def test_a_record_the_hub_names_the_primary_one_is_read_as_such(store_dsn: str, read: str) -> None:
    """This device caches the former primary record of the organization, the order names its new one. The primary record
    is read again and opens; when that read still gives the former one, nothing opens - never another record."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        former = hub.add(login("former"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)
        assert await token_of(env, former) == "former"
        wanted = hub.add(login("new"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)
        if read == "still_the_former":
            env.hub.records[(ORG_A, PROGRAM_KIND)] = hub.served[former].record
        before = len(gets(env))
        if read == "the_new_one":
            assert await token_of(env, wanted) == "new"
        else:
            with pytest.raises(CredentialUnavailable) as refused:
                await token_of(env, wanted)
            assert refused.value.reason == "invalid"
        assert gets(env)[before:] == [
            f"/v1/device/subscriptions/{wanted}",
            f"/v1/device/credentials/{ORG_A}/{PROGRAM_KIND}",
        ]
        [(_owner, _kind, _version, record)] = await env.cache_rows()
        assert record["header"]["id"] == (wanted if read == "the_new_one" else former)
        assert await by_id(env) == []

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["primary_lost", "further_lost", "further_refused"])
def test_a_record_that_cannot_be_read_from_the_hub_is_unreadable(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """An ordered record this device does not cache while the hub does not answer or refuses the read: the order is
    `unreadable` on the device's direct path and at the central relay, never another error; once the hub answers, it
    opens."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary, second, _third = three(hub)
        wanted = primary if case == "primary_lost" else second
        relay = ExecutorResolver(env.context, platform_key=lambda: None, sealed=lambda _owner, _use, _org: False)

        def lost(_record_id: str) -> tuple[int, dict[str, Any]]:
            raise httpx.ReadError("connection lost")

        def refused(_record_id: str) -> tuple[int, dict[str, Any]]:
            return 403, {"error": "forbidden"}

        with monkeypatch.context() as patched:
            if case != "primary_lost":
                patched.setattr(hub, "answer", lost if case == "further_lost" else refused)
            for direct in (True, False):
                if case == "primary_lost":
                    env.hub.get_refusals.append((0, {}))  # an answer that does not verify: a transport error
                if direct:
                    with pytest.raises(ordered.Refused) as unreadable:
                        await ordered._org_opened(env.context, ORG_A, PROGRAM_KIND, wanted)
                    assert unreadable.value.reason == orders.UNREADABLE
                else:
                    assert await relay._organization(ORG_A, wanted, PROGRAM_KIND) == orders.UNREADABLE
        assert await token_of(env, wanted) == ("one" if case == "primary_lost" else "two")

    run(store_dsn, body)


def test_an_ordered_record_opens_as_exactly_that_record(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        records = three(hub)
        found = [await ordered._org_opened(env.context, ORG_A, PROGRAM_KIND, record_id) for record_id in records]
        assert found == [("one", "account-one", 1), ("two", "account-two", 1), ("three", "account-three", 1)]

    run(store_dsn, body)


def test_the_primary_record_and_its_holder_survive_the_upgrade(store_dsn: str) -> None:
    """The state a runner of the release before leaves: the organization's one record in `runner.credential_cache`. This
    release opens it from there, without a call of the hub, and the holder of the stamp is the one the running
    session's row already keeps - so nothing is withdrawn and nobody logs in again -, also once further records are
    cached."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary, _second, _third = three(hub)
        assert await cache.fetch(env.context, ORG_A, PROGRAM_KIND) is not None  # as the release before cached it
        [before] = await env.cache_rows()
        calls = len(env.hub.requests)
        assert await ordered._org_opened(env.context, ORG_A, PROGRAM_KIND, primary) == ("one", "account-one", 1)
        assert len(env.hub.requests) == calls
        stamp = access.Stamp(access="subscription", owner_id=ORG_A, version=1, record=primary)
        assert access.holder_of(stamp) == f"owner:{ORG_A}:{primary}"
        assert await program_records.sync(env.context, ORG_A, DESIRED)
        assert await env.cache_rows() == [before]
        async with env.pool.connection() as conn:
            assert await program_records.held(conn, ORG_A, PROGRAM_KIND, primary)

    run(store_dsn, body)


def test_a_change_notice_reads_the_records_again_and_a_gone_one_is_purged_by_its_id(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        purged: list[tuple[str, str, str | None]] = []

        async def listener(owner: str, kind: str, record_id: str | None) -> None:
            purged.append((owner, kind, record_id))

        primary, second, third = three(hub)
        cache.subscribe(env.context, listener)
        assert await program_records.sync(env.context, ORG_A, DESIRED)
        assert await token_of(env, primary) == "one"
        assert (await by_id(env), hub.asked) == (sorted([second, third]), sorted([second, third]))
        hub.add(login("again"), owner=ORG_A, kind=PROGRAM_KIND, version=2, record_id=third)
        del hub.served[second]
        assert await program_records.sync(env.context, ORG_A, DESIRED)
        assert purged == [(ORG_A, PROGRAM_KIND, second)]
        assert [await token_of(env, record_id) for record_id in (primary, third)] == ["one", "again"]
        assert await by_id(env) == [third]

    run(store_dsn, body)


def serve(monkeypatch: pytest.MonkeyPatch, desired: dict[str, Any] | None) -> None:
    """The session service with this desired state, as the last reconcile left it."""
    service = SimpleNamespace(env=SimpleNamespace(desired=desired))
    monkeypatch.setattr(gateways, "running_service", lambda _context: service)


def noticed(env: Env) -> None:
    """The hub's notice of a change of the organization's records of the kind: one for all of them, cleared by the read
    of the primary one and by the list (`agent_hub.credentials.notices`)."""
    env.hub.changed = [ORG_A]
    primary = f"/v1/device/credentials/{ORG_A}/{PROGRAM_KIND}"
    clears = {primary, f"/v1/device/subscriptions?owner_id={ORG_A}&kind={PROGRAM_KIND}"}
    original = env.hub.route

    def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
        status, answer = original(method, target, body)
        if method == "GET" and target in clears and status in (200, 404):
            env.hub.changed = []
        return status, answer

    env.hub.route = route  # type: ignore[method-assign]


@pytest.mark.parametrize("case", ["no_state_yet", "list_refused", "list_lost"])
def test_a_change_notice_stays_until_the_further_records_were_listed(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A device that renews nothing learns of a changed further record from the notice alone. When it cannot list the
    records - before its first desired state, or the hub refuses or does not answer -, it leaves the primary one unread
    as well: that read would clear the notice. The next reconcile reads every record."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary, second, third = three(hub)
        await program_records.reread(env.context, ORG_A, DESIRED)
        hub.add(login("one-new"), owner=ORG_A, kind=PROGRAM_KIND, primary=True, version=2, record_id=primary)
        hub.add(login("two-new"), owner=ORG_A, kind=PROGRAM_KIND, version=2, record_id=second)
        noticed(env)
        serve(monkeypatch, None if case == "no_state_yet" else DESIRED)
        with monkeypatch.context() as patched:
            if case == "list_refused":
                hub.list_refusals[ORG_A] = (503, {"error": "unavailable"})
            elif case == "list_lost":

                def lost(_query: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
                    raise httpx.ReadError("connection lost")

                patched.setattr(hub, "listing", lost)
            await HINTS["credentials"](env.context, {"owner_id": ORG_A})
        hub.list_refusals.clear()
        assert env.hub.changed == [ORG_A]
        assert [await token_of(env, record_id) for record_id in (primary, second, third)] == ["one", "two", "three"]
        found = await env.desired()
        found.desired = {**(found.desired or {}), **DESIRED}
        assert found.desired["credentials_changed"] == [ORG_A]
        (step,) = STEPS
        await step.run(found)
        assert env.hub.changed == []
        assert [await token_of(env, record_id) for record_id in (primary, second, third)] == [
            "one-new",
            "two-new",
            "three",
        ]

    run(store_dsn, body)


@pytest.mark.parametrize("answer", ["refused", "lost"])
@pytest.mark.parametrize("failing", ["further", "primary", "first_program"])
def test_a_record_that_could_not_be_read_after_the_list_is_read_with_the_next_reconcile(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, failing: str, answer: str
) -> None:
    """The list clears the hub's notice before the listed records and the primary one are read. When one of these reads
    fails, the device reads the owner's records again with each reconcile until all were read, and then no more."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary, second, _third = three(hub)
        first = hub.add(subscription_body(), owner=ORG_A)
        await program_records.reread(env.context, ORG_A, DESIRED)
        hub.add(login("one-new"), owner=ORG_A, kind=PROGRAM_KIND, primary=True, version=2, record_id=primary)
        hub.add(login("two-new"), owner=ORG_A, kind=PROGRAM_KIND, version=2, record_id=second)
        hub.add(subscription_body(), owner=ORG_A, version=2, record_id=first)
        noticed(env)
        serve(monkeypatch, DESIRED)
        failing_read = {
            "further": f"/v1/device/subscriptions/{second}",
            "primary": f"/v1/device/credentials/{ORG_A}/{PROGRAM_KIND}",
            "first_program": f"/v1/device/subscriptions/{first}",
        }[failing]
        original = env.hub.route

        def failed(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            if target != failing_read:
                return original(method, target, body)
            if answer == "lost":
                raise httpx.ReadError("connection lost")
            return 503, {"error": "unavailable"}

        async def read() -> tuple[str, str, int]:
            async with env.pool.connection() as conn:
                found = await subscriptions.cached(conn, first)
            assert found is not None
            return await token_of(env, primary), await token_of(env, second), found.version

        async def reconcile() -> int:
            found = await env.desired()
            found.desired = {**(found.desired or {}), **DESIRED}
            assert found.desired["credentials_changed"] == []  # the hub names the owner no more
            before = len(gets(env))
            (step,) = STEPS
            await step.run(found)
            return len(gets(env)) - before

        env.hub.route = failed  # type: ignore[method-assign]
        await HINTS["credentials"](env.context, {"owner_id": ORG_A})
        behind = {"further": ("one-new", "two", 2), "primary": ("one", "two-new", 2)}
        assert await read() == behind.get(failing, ("one-new", "two-new", 1))
        assert await reconcile() > 0  # still failing: asked again, and kept
        assert await read() == behind.get(failing, ("one-new", "two-new", 1))
        env.hub.route = original  # type: ignore[method-assign]
        assert await reconcile() > 0
        assert await read() == ("one-new", "two-new", 2)
        assert await reconcile() == 0

    run(store_dsn, body)


def test_a_refused_record_is_not_asked_for_again(store_dsn: str) -> None:
    """A refusal another round would not change - no right to the record - waits for the next notice."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        _primary, second, _third = three(hub)
        hub.refusals[second] = (403, {"error": "forbidden"})
        await program_records.reread(env.context, ORG_A, DESIRED)
        assert cache.unread(env.context) == set()
        hub.refusals[second] = (429, {"error": "rate_limited"})
        await program_records.reread(env.context, ORG_A, DESIRED)
        assert cache.unread(env.context) == {ORG_A}
        await program_records.reread(env.context, ORG_A, None)  # without a desired state not every record is read
        assert cache.unread(env.context) == {ORG_A}

    run(store_dsn, body)


def test_towards_an_older_hub_the_notice_reads_the_primary_record_alone(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary, _second, _third = three(hub)
        noticed(env)
        serve(monkeypatch, {"subscriptions": {"api": program_records.API - 1}})
        await HINTS["credentials"](env.context, {"owner_id": ORG_A})
        assert [target for target in gets(env) if "kind=" in target] == []
        assert (env.hub.changed, await by_id(env)) == ([], [])
        calls = len(gets(env))
        assert await token_of(env, primary) == "one"
        assert len(gets(env)) == calls  # read with the notice

    run(store_dsn, body)


def test_the_list_is_read_only_from_a_hub_that_knows_it_for_the_owner(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        three(hub)
        older = {"subscriptions": {"api": program_records.API - 1}}
        broken = {"subscriptions": {"api": True}}
        for owner, desired in ((ORG_A, older), (ORG_A, None), (ORG_A, broken), (ALICE, DESIRED)):
            assert await program_records.sync(env.context, owner, desired) is False
        assert [target for target in gets(env) if "kind=" in target] == []
        # a person's further ones from a hub that knows them (owner order of 2026-12-27)
        own = hub.add(login("own"), owner=ALICE, kind=PROGRAM_KIND)
        assert await program_records.sync(env.context, ALICE, PERSONAL) is True
        assert await by_id(env, ALICE) == [own]

    run(store_dsn, body)


def test_a_login_by_id_writes_exactly_that_record(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary, second, _third = three(hub)
        before = login("two", name="Team two", note="Kept", email="a@example.com", mailbox=MAILBOX)
        hub.add(before, owner=ORG_A, kind=PROGRAM_KIND, version=2, record_id=second)
        request = org_request(env)
        fresh = login("fresh", account_id="account-two")
        del fresh["email"]  # the token names no address: the record's stays, as the account is the same one
        assert await program_records.store_login(env.context, ORG_A, second, fresh, request) == 3
        assert hub.opened(second) == {
            **fresh,
            "name": "Team two",
            "note": "Kept",
            "email": "a@example.com",
            "mailbox": MAILBOX,
        }
        assert hub.served[primary].record["header"]["version"] == 1
        assert opened_addresses(hub.puts[-1]) == ("a@example.com", {ORG_A: "a@example.com"})
        # another account: the former address is not its own, and without one nothing is stored; a named field wins
        other = login("other", name="Renamed")
        with pytest.raises(CredentialUnavailable, match="no_address"):
            await program_records.store_login(env.context, ORG_A, second, {**other, "email": None}, request)
        assert (len(hub.puts), hub.served[second].record["header"]["version"]) == (1, 3)
        assert await program_records.store_login(env.context, ORG_A, second, other, request) == 4
        assert hub.opened(second) == {**other, "note": "Kept", "mailbox": MAILBOX}
        # a record that does not exist yet
        created = uuid7()
        new = login("new", name="New")
        assert await program_records.store_login(env.context, ORG_A, created, new, request) == 1
        assert (hub.opened(created), hub.served[created].primary) == (new, False)
        assert await token_of(env, created) == "new"
        assert "fresh" not in env.log()

    run(store_dsn, body)


@pytest.mark.parametrize("named", [True, False])
def test_a_login_of_the_primary_record_keeps_its_endpoint(store_dsn: str, named: bool) -> None:
    """By its ID or without an ID: written on the endpoint of the primary record, as before."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary = hub.add(login("one", name="First"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)
        second = hub.add(login("two"), owner=ORG_A, kind=PROGRAM_KIND)
        fresh = login("fresh")
        request = org_request(env)
        found = await program_records.store_login(env.context, ORG_A, primary if named else None, fresh, request)
        assert found == 2
        assert hub.opened(primary) == {**fresh, "name": "First"}
        assert hub.served[second].record["header"]["version"] == 1
        assert hub.puts == []  # nothing on the endpoint of the further records
        assert await token_of(env, primary) == "fresh"

    run(store_dsn, body)


@pytest.mark.parametrize("owner", [ALICE, ORG_A])
@pytest.mark.parametrize("primary", [True, False])
def test_the_platforms_own_login_is_written_without_a_request(store_dsn: str, owner: str, primary: bool) -> None:
    """`login.unattended`: only the device that renews the owner's records writes one without a request; name, note, use
    and mailbox stay, the mark `relogin` goes."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        use = {"pool": False, "orgs": [ORG_A]}
        refused = {"account_id": "account-one", "kind": "oauth_login", "relogin": "renewal_refused"}
        kept = {"name": "Seat", "note": "Kept", "use": use, "mailbox": MAILBOX}
        record = hub.add({**refused, **kept}, owner=owner, kind=PROGRAM_KIND, primary=primary)
        fresh = login("fresh", email="team@example.test")
        env.hub.renewers.discard(owner)
        with pytest.raises(CredentialUnavailable):
            await program_records.store_login(env.context, owner, record, fresh, None)
        assert hub.served[record].record["header"]["version"] == 1
        env.hub.renewers.add(owner)
        assert await program_records.store_login(env.context, owner, record, fresh, None) == 2
        assert hub.opened(record) == {**fresh, **kept}
        assert hub.served[record].primary is primary
        # the hub tells this login from a renewal by the account's address
        written = env.hub.writes[-1] if primary else hub.puts[-1]
        assert {"address", "addresses"} <= set(written)
        assert "request_id" not in written

    run(store_dsn, body)


@pytest.mark.parametrize("owner", [ALICE, ORG_A])
@pytest.mark.parametrize("primary", [True, False])
def test_the_platforms_own_login_never_replaces_another_account(store_dsn: str, owner: str, primary: bool) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(owner)
        record = hub.add(login("one"), owner=owner, kind=PROGRAM_KIND, primary=primary)
        other = login("other", email="one@example.com")
        with pytest.raises(CredentialUnavailable) as caught:
            await program_records.store_login(env.context, owner, record, other, None, same_account=True)
        assert (caught.value.reason, caught.value.code) == ("refused", subscriptions.OTHER_ACCOUNT)
        assert hub.served[record].record["header"]["version"] == 1
        same = login("fresh", account_id="account-one", email="one@example.com")
        assert await program_records.store_login(env.context, owner, record, same, None, same_account=True) == 2

    run(store_dsn, body)


@pytest.mark.parametrize("owner", [ALICE, ORG_A])
@pytest.mark.parametrize("primary", [True, False])
def test_a_login_bound_to_a_version_is_written_over_that_version_alone(
    store_dsn: str, owner: str, primary: bool
) -> None:
    """`started`: a newer version of the same account, another record in the place of the primary one and a deleted
    record all refuse the login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(owner)
        same = login("fresh", account_id="account-one", email="one@example.com")

        async def store(started: subscriptions.State) -> int:
            return await program_records.store_login(
                env.context, owner, record, same, None, same_account=True, started=started
            )

        def state() -> subscriptions.State:
            found = hub.served[record].record if not primary else env.hub.records[(owner, PROGRAM_KIND)]
            return subscriptions.state_of(found["header"]["version"], found)

        record = hub.add(login("one"), owner=owner, kind=PROGRAM_KIND, primary=primary, version=2)
        former = state()
        hub.add(login("one"), owner=owner, kind=PROGRAM_KIND, primary=primary, version=2, record_id=record)
        for other in (former, (1, former[1])):  # one created again under the ID at the same version, and an older one
            with pytest.raises(CredentialUnavailable) as caught:
                await store(other)
            assert (caught.value.reason, caught.value.code) == ("refused", "version_conflict")
        assert await store(state()) == 3
        written = state()
        del hub.served[record]
        env.hub.records.pop((owner, PROGRAM_KIND), None)
        with pytest.raises(CredentialUnavailable) as caught:
            await store(written)
        assert (caught.value.reason, caught.value.code) == ("refused", "version_conflict")
        if primary:  # another record at the same version
            beside = hub.add(login("one"), owner=owner, kind=PROGRAM_KIND, primary=True, version=3)
            with pytest.raises(CredentialUnavailable) as caught:
                await store(written)
            assert (caught.value.reason, caught.value.code) == ("refused", "version_conflict")
            assert hub.served[beside].record["header"]["version"] == 3
        assert record not in hub.served

    run(store_dsn, body)


def test_an_unreadable_primary_record_is_replaced_only_by_a_person(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        own = hub.add(login("one"), owner=ALICE, kind=PROGRAM_KIND, primary=True)
        stored = env.hub.records[(ALICE, PROGRAM_KIND)]
        stored["ct"] = "A" * len(stored["ct"])
        request = uuid7()
        env.hub.stored_requests[request] = Stored({"header": {"id": request, "user": ALICE, "follows": ""}})
        fresh = login("fresh")
        with pytest.raises(CredentialUnavailable) as caught:
            await program_records.store_login(env.context, ALICE, None, fresh, request, same_account=True)
        assert caught.value.reason == "invalid"
        assert await program_records.store_login(env.context, ALICE, None, fresh, request) == 2
        assert hub.opened(own) == fresh

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize("named", [True, False], ids=["by-id", "without-an-id"])
def test_a_login_over_a_former_version_never_signs_its_words_anew(
    store_dsn: str, kind: str, held: bool, named: bool
) -> None:
    """The hub serves a version from before a reset, which releases the record to an organization. The login a person
    asks for goes over it, also one that names the record, but keeps the words of the login this device holds, or none
    without one, and of its use only what the refused version names too: that one may be a withdrawal a slower clock
    signed."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        released = login("former", name="Former", use={"pool": False, "orgs": [ORG_A, ALICE]})
        present = login("present", name="Present", use={"pool": True, "orgs": [ALICE, BOB]})
        record = hub.add(released, owner=ALICE, kind=kind, primary=True, version=5)
        await cache.fetch(env.context, ALICE, kind)
        hub.add(present, owner=ALICE, kind=kind, primary=True, record_id=record, ts=WALL + 10)
        await cache.fetch(env.context, ALICE, kind)
        if not held:
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.credential_cache")
        hub.add(released, owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL - 10)
        fresh, asked = login("fresh"), (record, person_request(env)) if named else (None, None)
        assert await program_records.store_login(env.context, ALICE, asked[0], fresh, asked[1], kind=kind) == 5
        words = {"name": "Present", "use": {"pool": False, "orgs": [ALICE]}} if held else {}
        assert hub.opened(record) == {**fresh, **words}

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("primary", [True, False], ids=["primary", "further"])
def test_a_former_version_is_overwritten_by_no_other_login_that_names_its_record(
    store_dsn: str, kind: str, primary: bool
) -> None:
    """Only a login a person asked for goes over the refused version, and only over the primary record: neither the
    platform's own login does, nor any login of a further record."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        record = hub.add(login("former"), owner=ALICE, kind=kind, primary=primary, version=5)
        for version, ts in ((5, WALL), (1, WALL + 10), (4, WALL - 10)):
            hub.add(login("one"), owner=ALICE, kind=kind, primary=primary, record_id=record, version=version, ts=ts)
            with contextlib.suppress(RecordRefused):
                if primary:
                    await cache.fetch(env.context, ALICE, kind)
                else:
                    await subscriptions.fetch(env.context, record, kind)
        ways: list[tuple[str | None, dict[str, Any]]] = [(None, {}), (None, {"same_account": True})]
        if not primary:
            ways.append((person_request(env), {}))
        for request, how in ways:
            with pytest.raises(RecordRefused, match="version_conflict"):
                await program_records.store_login(env.context, ALICE, record, login("one"), request, kind=kind, **how)
        assert hub.served[record].record["header"]["version"] == 4

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("seen", [True, False], ids=["copy-seen", "copy-missed"])
def test_a_login_over_a_former_version_keeps_no_words_from_before_the_reset(
    store_dsn: str, kind: str, seen: bool
) -> None:
    """The first program keeps its primary record under its owner and by its ID, the second one while the record was a
    further one in between, and only the copy by ID saw the reset.
    The owner's copy is of the ended generation, so its words, a release among them, are not signed anew: the login
    keeps those of the copy by ID, and none once that one is gone."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        released = login("former", name="Former", use={"pool": True, "orgs": [ORG_A, ALICE]})
        present = login("present", name="Present", use={"pool": False, "orgs": [ALICE]})
        record = hub.add(released, owner=ALICE, kind=kind, primary=True, version=5)
        await cache.fetch(env.context, ALICE, kind)
        hub.add(present, owner=ALICE, kind=kind, primary=kind == KIND, record_id=record, ts=WALL + 10)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        if not seen:
            async with env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.subscription_cache")
        hub.add(released, owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL - 10)
        fresh = login("fresh")
        assert await program_records.store_login(env.context, ALICE, None, fresh, None, kind=kind) == 5
        words = {"name": "Present", "use": {"pool": False, "orgs": [ALICE]}} if seen else {}
        assert hub.opened(record) == {**fresh, **words}

    run(store_dsn, body)


@EVERY_KIND
def test_a_login_keeps_no_words_of_one_whose_successor_left_the_cache(store_dsn: str, kind: str) -> None:
    """The owner withdrew the release with version 6, which only the copy by ID saw before it was removed. The hub
    serves version 4: neither that one nor the owner's copy, version 5, still says what the owner wants."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        released = login("former", name="Former", use={"pool": True, "orgs": [ORG_A, ALICE]})
        record = hub.add(released, owner=ALICE, kind=kind, primary=True, version=5)
        await cache.fetch(env.context, ALICE, kind)
        withdrawn = login("present", use={"pool": False, "orgs": []})
        hub.add(withdrawn, owner=ALICE, kind=kind, primary=kind == KIND, record_id=record, version=6, ts=WALL + 10)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        assert await subscriptions.purge(env.context, record, kind)
        hub.add(released, owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL - 10)
        fresh = login("fresh")
        assert await program_records.store_login(env.context, ALICE, None, fresh, None, kind=kind) == 5
        assert hub.opened(record) == fresh

    run(store_dsn, body)


RELEASED = {"name": "Former", "use": {"pool": True, "orgs": [ORG_A, ALICE]}}
WITHDRAWN = {"name": "Present", "use": {"pool": False, "orgs": [ALICE]}}


@EVERY_KIND
@pytest.mark.parametrize("named", [True, False], ids=["by-id", "without-an-id"])
def test_a_login_never_undoes_a_withdrawal_only_the_copy_by_id_saw(store_dsn: str, kind: str, named: bool) -> None:
    """The owner's cache holds version 3, the one by ID version 6, which withdrew the release, and the hub serves
    version 4, which has it. The login keeps no release and is the present one at once, signed after version 6, which is
    taken again when the hub returns to it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        record = hub.add(login("former", **RELEASED), owner=ALICE, kind=kind, primary=True, version=3)
        await cache.fetch(env.context, ALICE, kind)
        withdrawn = login("present", **WITHDRAWN)
        hub.add(withdrawn, owner=ALICE, kind=kind, record_id=record, version=6, ts=WALL + 10)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        withdrawal = hub.served[record].record
        rolled_back = login("former", **RELEASED)
        hub.add(rolled_back, owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL + 5)
        fresh, asked = login("fresh"), (record, person_request(env)) if named else (None, None)
        assert await program_records.store_login(env.context, ALICE, asked[0], fresh, asked[1], kind=kind) == 5
        assert hub.opened(record) == {**fresh, **WITHDRAWN}
        written = hub.served[record].record
        assert cache.later(written["header"], withdrawal["header"])
        async with env.pool.connection() as conn, conn.transaction():
            assert await subscriptions.stands(conn, ALICE, (record, 5, written["sig"]), primary=True)
        hub.served[record] = Served(ALICE, True, withdrawal)
        env.hub.records[(ALICE, kind)] = withdrawal
        assert await cache.fetch(env.context, ALICE, kind) == withdrawal
        found = await subscriptions.fetch(env.context, record, kind)
        assert found is not None
        assert found.record == withdrawal
        assert await env.rows("SELECT 1 FROM runner.subscription_generation WHERE began IS NOT NULL") == []

    run(store_dsn, body)


@EVERY_KIND
def test_a_login_of_a_further_record_never_undoes_a_withdrawal_only_the_owners_copy_saw(
    store_dsn: str, kind: str
) -> None:
    """The mirrored case: the copy by ID is behind. Only a login a person asked for goes over the former version."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        record = hub.add(login("former", **RELEASED), owner=ALICE, kind=kind, version=3)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        withdrawn = login("present", **WITHDRAWN)
        hub.add(withdrawn, owner=ALICE, kind=kind, primary=True, record_id=record, version=6, ts=WALL + 10)
        await cache.fetch(env.context, ALICE, kind)
        withdrawal = hub.served[record].record
        hub.add(login("former", **RELEASED), owner=ALICE, kind=kind, record_id=record, version=4, ts=WALL + 5)
        same = login("former")
        with pytest.raises(RecordRefused, match="version_conflict"):
            await program_records.store_login(env.context, ALICE, record, same, None, kind=kind, same_account=True)
        fresh, request = login("fresh"), person_request(env)
        assert await program_records.store_login(env.context, ALICE, record, fresh, request, kind=kind) == 5
        assert hub.opened(record) == {**fresh, **WITHDRAWN}
        hub.served[record] = Served(ALICE, False, withdrawal)
        found = await subscriptions.fetch(env.context, record, kind)
        assert found is not None
        assert found.record == withdrawal

    run(store_dsn, body)


@pytest.mark.parametrize("other", [True, False], ids=["another-record", "none"])
def test_a_withdrawal_read_by_the_id_of_a_primary_record_is_kept_in_mind(store_dsn: str, other: bool) -> None:
    """The organization's cache holds another record, or none. The ordered one is its primary one now, at version 6
    without the release; the hub then answers version 4 for the organization, which has it. That one is opened neither
    now nor later: version 6 stays what this device knows."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        if other:
            hub.add(login("other"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)
            assert await cache.fetch(env.context, ORG_A, PROGRAM_KIND) is not None
        former = hub.add(login("former", **RELEASED), owner=ORG_A, kind=PROGRAM_KIND, version=4, ts=WALL + 10)
        answered = hub.served[former].record
        withdrawn = login("present", **WITHDRAWN)
        hub.add(withdrawn, owner=ORG_A, kind=PROGRAM_KIND, primary=True, record_id=former, version=6, ts=WALL + 20)
        present = hub.served[former].record
        env.hub.records[(ORG_A, PROGRAM_KIND)] = answered
        assert await subscriptions.fetch(env.context, former, PROGRAM_KIND) is not None
        with pytest.raises(RecordRefused, match="version_conflict"):
            await cache.fetch(env.context, ORG_A, PROGRAM_KIND)
        assert await token_of(env, former) == "present"
        async with env.pool.connection() as conn:
            assert await cache.cached(conn, ORG_A, PROGRAM_KIND) == (6, present)
        assert (ORG_A in cache.unread(env.context)) is other

    run(store_dsn, body)


def _meanwhile(monkeypatch: pytest.MonkeyPatch, module: Any, name: str, happens: Callable[[], Awaitable[None]]) -> None:
    """`happens` once, before the next call of the function `name` of `module` goes on."""
    going, waiting = getattr(module, name), [happens]

    async def called(*args: Any, **options: Any) -> Any:
        while waiting:
            await waiting.pop()()
        return await going(*args, **options)

    monkeypatch.setattr(module, name, called)


@pytest.mark.parametrize("found", ["deleted", "another-record", "another-record-by-its-id"])
def test_a_read_by_an_id_never_undoes_what_a_later_read_of_the_owner_found(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    """The hub answers the read of the primary record by its ID. Before this device caches it, the record is deleted, or
    another one takes its place, and the read of the organization, or of the other record by its ID, says so: that
    stays, and the organization is read again. The answer of a deleted record is refused (`cache.dropped`)."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        record = hub.add(login("former", **RELEASED), owner=ORG_A, kind=PROGRAM_KIND, primary=True, version=4)
        assert await cache.fetch(env.context, ORG_A, PROGRAM_KIND) is not None

        async def meanwhile() -> None:
            del hub.served[record]
            del env.hub.records[(ORG_A, PROGRAM_KIND)]
            if found != "deleted":
                other = hub.add(login("other"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)
            if found == "another-record-by-its-id":
                assert await subscriptions.fetch(env.context, other, PROGRAM_KIND) is not None
                return
            assert (await cache.fetch(env.context, ORG_A, PROGRAM_KIND) is None) is (found == "deleted")

        _meanwhile(monkeypatch, subscriptions, "verify", meanwhile)
        refused: Any = contextlib.nullcontext()
        if found == "deleted":
            refused = pytest.raises(RecordRefused, match="version_conflict")
        with refused:
            assert await subscriptions.fetch(env.context, record, PROGRAM_KIND) is not None
        assert ORG_A in cache.unread(env.context)
        async with env.pool.connection() as conn:
            held = await cache.cached(conn, ORG_A, PROGRAM_KIND)
            assert await subscriptions.cached(conn, record, PROGRAM_KIND) is None
        present = env.hub.records.get((ORG_A, PROGRAM_KIND))
        assert (None if held is None else held[1]) == present
        with pytest.raises(CredentialUnavailable):
            await token_of(env, record)

    run(store_dsn, body)


def test_a_read_by_an_id_never_undoes_an_overlapping_read_of_the_owner(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read of the organization began first. While it is on its way the hub answers the read of the primary record
    by its ID, another record takes its place, and the hub answers the organization with that one: it stays."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        record = hub.add(login("former", **RELEASED), owner=ORG_A, kind=PROGRAM_KIND, primary=True, version=4)
        answered, reads = asyncio.Event(), list[asyncio.Task[Any]]()

        async def read() -> None:
            answered.set()

        async def meanwhile() -> None:
            reads.append(asyncio.create_task(subscriptions.fetch(env.context, record, PROGRAM_KIND)))
            await answered.wait()
            del hub.served[record]
            hub.add(login("other"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)

        _meanwhile(monkeypatch, subscriptions, "verify", read)
        _meanwhile(monkeypatch, cache._sync(env.context).client, "request", meanwhile)
        async with asyncio.timeout(20):
            present = await cache.fetch(env.context, ORG_A, PROGRAM_KIND)
            await asyncio.gather(*reads)
        assert present is not None
        assert present["header"]["id"] != record
        async with env.pool.connection() as conn:
            held = await cache.cached(conn, ORG_A, PROGRAM_KIND)
        assert held is not None
        assert held[1] == present
        assert ORG_A in cache.unread(env.context)

    run(store_dsn, body)


@pytest.mark.parametrize("crossed", [False, True])
def test_no_id_of_a_record_holds_a_read_up(store_dsn: str, monkeypatch: pytest.MonkeyPatch, crossed: bool) -> None:
    """A record may have the ID of its owner, and two records may have the ID of each other's owner. Both reads hold the
    lock of their record when they take the one of its owner: no read waits for itself or for the other."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        owners = {ORG_A: ALICE, ALICE: ORG_A} if crossed else {ORG_A: ORG_A, ALICE: ALICE}
        for record, owner in owners.items():
            hub.add(login("present"), owner=owner, kind=PROGRAM_KIND, primary=True, record_id=record)
        both, verify = asyncio.Barrier(len(owners)), subscriptions.verify

        async def together(*args: Any) -> Any:
            await both.wait()
            return await verify(*args)

        monkeypatch.setattr(subscriptions, "verify", together)
        async with asyncio.timeout(20):
            reads = [subscriptions.fetch(env.context, record, PROGRAM_KIND) for record in owners]
            found = await asyncio.gather(*reads)
        assert [(one.id, one.owner) for one in found if one is not None] == list(owners.items())

    run(store_dsn, body)


def test_a_later_read_of_the_other_record_by_its_id_hides_no_withdrawal(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The organization's cache holds a record that is a further one by now. It is read by its ID while the read of the
    present primary one, which withdrew the release, is under way: that says nothing about the primary one."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        other = hub.add(login("other"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)
        assert await cache.fetch(env.context, ORG_A, PROGRAM_KIND) is not None
        record = hub.add(login("former", **RELEASED), owner=ORG_A, kind=PROGRAM_KIND, version=4, ts=WALL + 10)
        answered = hub.served[record].record
        withdrawn = login("present", **WITHDRAWN)
        hub.add(withdrawn, owner=ORG_A, kind=PROGRAM_KIND, primary=True, record_id=record, version=6, ts=WALL + 20)
        hub.served[other] = Served(ORG_A, False, hub.served[other].record)

        async def meanwhile() -> None:
            assert await subscriptions.fetch(env.context, other, PROGRAM_KIND) is not None

        _meanwhile(monkeypatch, subscriptions, "verify", meanwhile)
        assert await subscriptions.fetch(env.context, record, PROGRAM_KIND) is not None
        env.hub.records[(ORG_A, PROGRAM_KIND)] = answered
        with pytest.raises(RecordRefused, match="version_conflict"):
            await cache.fetch(env.context, ORG_A, PROGRAM_KIND)
        assert await token_of(env, record) == "present"

    run(store_dsn, body)


@EVERY_KIND
def test_a_login_a_withdrawal_overtook_is_sealed_anew(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A person's login is sealed over version 3, which has a release. Right before it is sent the copy by ID reads
    version 6, which withdrew it, and the hub is back at version 3: the login keeps the words of version 6."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        record = hub.add(login("former", **RELEASED), owner=ALICE, kind=kind, primary=True, version=3)
        await cache.fetch(env.context, ALICE, kind)
        former = hub.served[record]

        async def meanwhile() -> None:
            withdrawn = login("present", **WITHDRAWN)
            hub.add(withdrawn, owner=ALICE, kind=kind, record_id=record, version=6, ts=WALL + 10)
            assert await subscriptions.fetch(env.context, record, kind) is not None
            hub.served[record], env.hub.records[(ALICE, kind)] = former, former.record

        _meanwhile(monkeypatch, cache, "before_write", meanwhile)
        fresh = login("fresh")
        assert await program_records.store_login(env.context, ALICE, None, fresh, person_request(env), kind=kind) == 4
        assert f"write_overtaken id={record} version=4" in env.log()
        assert hub.opened(record) == {**fresh, **WITHDRAWN}

    run(store_dsn, body)


def test_no_former_version_is_opened_after_the_primary_record_was_read_by_its_id(store_dsn: str) -> None:
    """The same within one opening: the read by the ID, then the read of the organization."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        hub.add(login("other"), owner=ORG_A, kind=PROGRAM_KIND, primary=True)
        assert await cache.fetch(env.context, ORG_A, PROGRAM_KIND) is not None
        record = hub.add(login("former", **RELEASED), owner=ORG_A, kind=PROGRAM_KIND, version=4, ts=WALL + 10)
        answered = hub.served[record].record
        withdrawn = login("present", **WITHDRAWN)
        hub.add(withdrawn, owner=ORG_A, kind=PROGRAM_KIND, primary=True, record_id=record, version=6, ts=WALL + 20)
        env.hub.records[(ORG_A, PROGRAM_KIND)] = answered
        with pytest.raises(CredentialUnavailable):
            await token_of(env, record)

    run(store_dsn, body)


@EVERY_KIND
def test_a_first_read_of_the_owner_opens_no_login_the_copy_by_its_id_is_newer_than(store_dsn: str, kind: str) -> None:
    """The owner withdrew the own sessions with version 6, which made the record a further one: this device holds it by
    its ID alone. The hub answers the owner with version 4 then: the very first opening gives no login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        nobody = login("present", use={"pool": False, "orgs": []})
        record = hub.add(nobody, owner=ALICE, kind=kind, version=6, ts=WALL + 10)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        withdrawal = hub.served[record].record
        hub.add(login("former", **RELEASED), owner=ALICE, kind=kind, primary=True, record_id=record, version=4)
        for _again in range(2):
            with pytest.raises(CredentialUnavailable) as refused:
                async with cache.opened_copy(env.context, ALICE, kind):
                    pass
            assert refused.value.reason == "invalid"
        env.hub.records[(ALICE, kind)] = withdrawal
        async with cache.opened_copy(env.context, ALICE, kind) as (found, _body):
            assert found == withdrawal

    run(store_dsn, body)


@EVERY_KIND
def test_a_release_is_judged_on_no_copy_this_device_knows_a_newer_login_of(store_dsn: str, kind: str) -> None:
    """The copy by ID has the release the owner's copy saw withdrawn. While the hub answers a former login the record
    serves nobody else, and then by what the newer one says."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        record = hub.add(login("former", **RELEASED), owner=ALICE, kind=kind, version=3)
        found = await subscriptions.present(env.context, record, kind)
        assert found is not None
        assert found.version == 3
        withdrawn = login("present", **WITHDRAWN)
        hub.add(withdrawn, owner=ALICE, kind=kind, primary=True, record_id=record, version=6, ts=WALL + 10)
        await cache.fetch(env.context, ALICE, kind)
        withdrawal = hub.served[record].record
        hub.add(login("former", **RELEASED), owner=ALICE, kind=kind, record_id=record, version=4, ts=WALL + 5)
        with pytest.raises(RecordRefused, match="version_conflict"):
            await subscriptions.present(env.context, record, kind)
        hub.served[record] = Served(ALICE, False, withdrawal)
        found = await subscriptions.present(env.context, record, kind)
        assert found is not None
        assert found.record == withdrawal

    run(store_dsn, body)


@EVERY_KIND
def test_an_organization_opens_no_login_this_device_knows_a_newer_one_of(store_dsn: str, kind: str) -> None:
    """Version 6 by ID left its cache, and the hub serves version 4 under the organization: that one is not opened,
    neither from the cache nor after another read, until the hub returns to version 6."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        record = hub.add(login("present"), owner=ORG_A, kind=kind, version=6, ts=WALL + 10)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        present = hub.served[record].record
        hub.add(login("former"), owner=ORG_A, kind=kind, primary=True, record_id=record, version=4, ts=WALL + 5)
        assert await cache.fetch(env.context, ORG_A, kind) == hub.served[record].record
        assert await subscriptions.purge(env.context, record, kind)
        for _again in range(2):
            with pytest.raises(CredentialUnavailable):
                async with program_records.opened(env.context, ORG_A, kind, record):
                    pass
        hub.served[record] = Served(ORG_A, True, present)
        env.hub.records[(ORG_A, kind)] = present
        await cache.fetch(env.context, ORG_A, kind)
        async with program_records.opened(env.context, ORG_A, kind, record) as (header, opened):
            assert (header["version"], opened["token"]) == (6, "present")

    run(store_dsn, body)


NO_USE: dict[str, Any] = {}
NULL_USE = {"use": None}
IN_FORM = {"use": {"pool": True, "orgs": [ALICE]}}
OWN = {"use": {"pool": False, "orgs": [ALICE]}}
NOTHING = {"use": {"pool": False, "orgs": []}}


@EVERY_KIND
@pytest.mark.parametrize(
    ("refused", "held", "kept"),
    [
        (IN_FORM, IN_FORM, OWN),
        (NO_USE, IN_FORM, OWN),
        (IN_FORM, NO_USE, OWN),
        ({"use": {"pool": True, "orgs": [ALICE], "more": 1}}, IN_FORM, NOTHING),
        (IN_FORM, {"use": {"pool": True, "orgs": [ALICE, ALICE]}}, NOTHING),
        (NULL_USE, NO_USE, NOTHING),
        (NO_USE, NULL_USE, NOTHING),
        (NO_USE, NO_USE, NO_USE),
    ],
    ids=[
        "both",
        "refused-missing",
        "held-missing",
        "refused-malformed",
        "held-malformed",
        "refused-null",
        "held-null",
        "neither",
    ],
)
def test_a_login_over_a_former_version_keeps_the_own_sessions_unless_a_use_denies_them(
    store_dsn: str, kind: str, refused: dict[str, Any], held: dict[str, Any], kept: dict[str, Any]
) -> None:
    """A null use or one out of form denies the own sessions too, and an absent one does not, so the two are told
    apart. The refused version is below the one held, so at most the permission for the own sessions stays."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        record = hub.add(login("present", **held), owner=ALICE, kind=kind, primary=True, version=5)
        await cache.fetch(env.context, ALICE, kind)
        former = login("former", **refused)
        hub.add(former, owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL - 10)
        fresh = login("fresh")
        assert await program_records.store_login(env.context, ALICE, None, fresh, None, kind=kind) == 5
        assert hub.opened(record) == {**fresh, **kept}

    run(store_dsn, body)


@EVERY_KIND
def test_a_login_over_the_version_before_the_first_name_keeps_the_own_sessions(store_dsn: str, kind: str) -> None:
    """The first name sealed the owner's permission with version 5, which only the copy by ID holds. The hub is set
    back to version 4, which served its owner without a use: the login keeps the name and the permission."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        named = login("present", name="Seat", **OWN)
        record = hub.add(named, owner=ALICE, kind=kind, primary=kind == KIND, version=5)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        hub.add(login("former"), owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL - 10)
        fresh = login("fresh")
        assert await program_records.store_login(env.context, ALICE, None, fresh, None, kind=kind) == 5
        assert hub.opened(record) == {**fresh, "name": "Seat", **OWN}

    run(store_dsn, body)


@EVERY_KIND
def test_a_login_over_a_former_version_of_a_further_record_allows_nothing_without_a_use(
    store_dsn: str, kind: str
) -> None:
    """A further record without a use is measured only, so the login signs no permission the newer one does not name."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        record = hub.add(login("former", **IN_FORM), owner=ALICE, kind=kind, version=3)
        assert await subscriptions.fetch(env.context, record, kind) is not None
        hub.add(login("present"), owner=ALICE, kind=kind, primary=True, record_id=record, version=6, ts=WALL + 10)
        await cache.fetch(env.context, ALICE, kind)
        hub.add(login("former", **IN_FORM), owner=ALICE, kind=kind, record_id=record, version=4, ts=WALL + 5)
        fresh, request = login("fresh"), person_request(env)
        assert await program_records.store_login(env.context, ALICE, record, fresh, request, kind=kind) == 5
        assert hub.opened(record) == {**fresh, **NOTHING}

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("word", ["name", "note"])
def test_the_first_words_over_a_former_version_keep_the_owners_permission(store_dsn: str, kind: str, word: str) -> None:
    """The primary record never had a use, a name or a note, so it serves its owner. The hub is set back by a version,
    and the login that brings the first name or note seals the owner's permission: it does not lose it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        record = hub.add(login("present"), owner=ALICE, kind=kind, primary=True, version=5)
        await cache.fetch(env.context, ALICE, kind)
        former = login("former")
        hub.add(former, owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL - 10)
        fresh = login("fresh", **{word: "Seat"})
        assert await program_records.store_login(env.context, ALICE, None, fresh, None, kind=kind) == 5
        assert hub.opened(record) == {**fresh, **OWN}

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize(
    ("body", "newest", "primary", "kept"),
    [
        (OWN, NO_USE, True, OWN),
        (RELEASED, NO_USE, True, OWN),
        (NO_USE, RELEASED, True, OWN),
        (NO_USE, NOTHING, True, NOTHING),
        (OWN, NULL_USE, True, NOTHING),
        (OWN, NO_USE, False, NOTHING),
        (NO_USE, OWN, False, NOTHING),
        (NO_USE, NO_USE, True, NO_USE),
        (RELEASED, None, False, OWN),
    ],
)
def test_a_missing_use_allows_the_own_sessions_of_a_primary_record_alone(
    kind: str, body: dict[str, Any], newest: dict[str, Any] | None, primary: bool, kept: dict[str, Any]
) -> None:
    """A primary record without a use serves its owner and nobody else, a further one is measured only."""
    assert cache.narrowed(ALICE, kind, newest, body, primary=primary) == {**body, **kept}


@EVERY_KIND
def test_a_named_record_without_a_use_allows_what_its_program_says(kind: str) -> None:
    """One of the first program is measured only (`model.operator.serves_owner`), so nothing of it is signed anew."""
    kept = NOTHING if kind == KIND else OWN
    assert cache.narrowed(ALICE, kind, {"name": "Seat"}, OWN, primary=True) == kept


@EVERY_KIND
def test_a_login_stored_right_after_a_refused_version_keeps_its_words(store_dsn: str, kind: str) -> None:
    """The hub answers with a former version, and another device stores a login before this one writes: at the version
    of the refused one, so only the signature tells them apart. The hub refuses the write over the refused version, and
    the login keeps every word of the one stored since."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        record = hub.add(login("present", name="Present"), owner=ALICE, kind=kind, primary=True, version=5)
        await cache.fetch(env.context, ALICE, kind)
        hub.add(login("reset", name="Reset"), owner=ALICE, kind=kind, primary=True, record_id=record, ts=WALL + 10)
        await cache.fetch(env.context, ALICE, kind)
        former = login("former", name="Former")
        hub.add(former, owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL - 10)
        words = {"name": "Later", "use": {"pool": False, "orgs": [BOB]}}
        route = env.hub.route
        reads: list[str] = []

        def stored_since(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            answer: tuple[int, dict[str, Any]] = route(method, target, body)
            if method == "GET" and target.endswith(f"/{kind}"):
                reads.append(answer[1]["record"]["header"]["ts"])
                if len(reads) == 1:
                    later = login("later", **words)
                    hub.add(later, owner=ALICE, kind=kind, primary=True, record_id=record, version=4, ts=WALL + 20)
            return answer

        env.hub.route = stored_since  # type: ignore[method-assign]
        fresh = login("fresh")
        assert await program_records.store_login(env.context, ALICE, None, fresh, None, kind=kind) == 5
        assert reads == [time_text(WALL - 10), time_text(WALL + 20)]
        assert hub.opened(record) == {**fresh, **words}

    run(store_dsn, body)


def test_the_first_login_of_an_organization_and_a_persons_login_are_as_before(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        assert await program_records.store_login(env.context, ORG_A, None, login("one"), org_request(env)) == 1
        record_id = str(env.hub.records[(ORG_A, PROGRAM_KIND)]["header"]["id"])
        assert await token_of(env, record_id) == "one"
        own = uuid7()
        env.hub.stored_requests[own] = Stored({"header": {"id": own, "user": ALICE, "follows": ""}})
        assert await program_records.store_login(env.context, ALICE, None, login("own"), own) == 1
        assert await by_id(env, ALICE) == []
        # each write carries its address: for its owner, and for the members of the organization that owns it
        assert [opened_addresses(body) for body in env.hub.writes] == [
            ("one@example.com", {ORG_A: "one@example.com"}),
            ("own@example.com", {}),
        ]
        async with cache.opened(env.context, ALICE, PROGRAM_KIND) as opened:
            assert opened["token"] == "own"

    run(store_dsn, body)


def test_a_persons_login_without_an_id_keeps_the_words_of_the_stored_record(store_dsn: str) -> None:
    """PR-3381: the write of a person's primary login reads the record it replaces as an organization's does; one that
    does not open is replaced, as before."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        words = {"name": "Seat", "note": "Kept"}
        before = login("one", account_id="account-one", email="a@example.com", **words)
        own = hub.add(before, owner=ALICE, kind=PROGRAM_KIND, primary=True)
        request = uuid7()
        env.hub.stored_requests[request] = Stored({"header": {"id": request, "user": ALICE, "follows": ""}})
        same = login("same", account_id="account-one")
        del same["email"]  # the token names no address: the record's stays, as the account is the same one
        assert await program_records.store_login(env.context, ALICE, None, same, request) == 2
        assert hub.opened(own) == {**same, **words, "email": "a@example.com"}
        # another account: its own address takes the place of the former one, the owner's words stay
        other = login("other")
        assert await program_records.store_login(env.context, ALICE, None, other, request) == 3
        assert hub.opened(own) == {**other, **words}
        assert hub.puts == []
        stored = env.hub.records[(ALICE, PROGRAM_KIND)]
        stored["ct"] = "A" * len(stored["ct"])
        fresh = login("fresh")
        assert await program_records.store_login(env.context, ALICE, None, fresh, request) == 4
        assert hub.opened(own) == fresh

    run(store_dsn, body)


@EVERY_KIND
@pytest.mark.parametrize("word", ["name", "note"])
@pytest.mark.parametrize(
    ("former", "use"),
    [
        ({}, {"pool": False, "orgs": [ALICE]}),
        ({"name": "Former"}, None),
        ({"note": "Former"}, None),
        ({"use": {"pool": False, "orgs": []}}, {"pool": False, "orgs": []}),
    ],
    ids=["unnamed", "name", "note", "measured"],
)
def test_the_first_words_of_a_primary_record_seal_its_owners_permission(
    store_dsn: str, former: dict[str, Any], use: dict[str, Any] | None, word: str, kind: str
) -> None:
    """A runner refuses the own sessions a named record of the first program without a use, so the login that brings the
    first name or note seals the use that names the owner, for either kind. One that had them without a use, or with
    another one, keeps what it says: no login lets a record that is measured only serve them."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        env.hub.renewers.add(ALICE)
        record = hub.add(login("one", **former), owner=ALICE, kind=kind, primary=True)
        fresh = login("fresh", **{word: "Seat"})
        assert await program_records.store_login(env.context, ALICE, record, fresh, None, kind=kind) == 2
        assert (hub.opened(record).get("use"), hub.served[record].primary) == (use, True)
        assert "use" not in env.hub.writes[-1]  # it would end the mark of the primary record

    run(store_dsn, body)


def test_a_login_naming_another_owners_record_is_refused(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        three(hub)
        theirs = hub.add(login("own"), owner=ALICE, kind=PROGRAM_KIND)
        with pytest.raises(CredentialUnavailable) as refused:
            await program_records.store_login(env.context, ORG_A, theirs, login("x"), org_request(env))
        assert (refused.value.reason, refused.value.code) == ("refused", "owner")
        assert hub.served[theirs].record["header"]["version"] == 1

    run(store_dsn, body)


# --- a person's further records, and a released record of either owner (owner order of 2026-12-27) ---


def test_a_change_notice_of_a_person_reads_every_record(store_dsn: str) -> None:
    """A person's records of the second program follow the hub like an organization's: the list first, then the primary
    one; a removed one goes, and a hub that lists none for a person leaves the primary one alone."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary = hub.add(login("own"), owner=ALICE, kind=PROGRAM_KIND, primary=True)
        second, third = (hub.add(login(name), owner=ALICE, kind=PROGRAM_KIND) for name in ("two", "three"))
        await program_records.reread(env.context, ALICE, DESIRED)
        assert await by_id(env, ALICE) == []
        await program_records.reread(env.context, ALICE, PERSONAL)
        assert await by_id(env, ALICE) == sorted([second, third])
        [(owner, kind, _version, record)] = await env.cache_rows()
        assert (owner, kind, record["header"]["id"]) == (ALICE, PROGRAM_KIND, primary)
        del hub.served[second]
        await program_records.reread(env.context, ALICE, PERSONAL)
        assert await by_id(env, ALICE) == [third]
        hub.list_refusals[ALICE] = (503, {"error": "unavailable"})
        await program_records.reread(env.context, ALICE, PERSONAL)
        assert cache.unread(env.context) == {ALICE}  # asked again with the next round

    run(store_dsn, body)


def test_a_notice_of_a_person_before_the_first_state_of_the_hub_is_read_again(store_dsn: str) -> None:
    """Before this device knows the level of the hub it asks no list of a person's records of the second program, but
    the read of the primary one clears the shared notice: the person is noted and read with the next round. An
    organization's notice stays at the hub, so it needs no note."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        hub.add(login("own"), owner=ALICE, kind=PROGRAM_KIND, primary=True)
        second = hub.add(login("two"), owner=ALICE, kind=PROGRAM_KIND)
        await program_records.reread(env.context, ORG_A, None)
        assert cache.unread(env.context) == set()
        await program_records.reread(env.context, ALICE, None)
        assert await by_id(env, ALICE) == []
        assert cache.unread(env.context) == {ALICE}
        await program_records.reread(env.context, ALICE, PERSONAL)
        assert await by_id(env, ALICE) == [second]
        assert cache.unread(env.context) == set()

    run(store_dsn, body)


def test_a_persons_login_by_id_writes_exactly_that_record_and_keeps_its_use(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary = hub.add(login("own"), owner=ALICE, kind=PROGRAM_KIND, primary=True)
        use = {"pool": False, "orgs": [ORG_A]}
        second = hub.add(login("two", use=use, name="Seat"), owner=ALICE, kind=PROGRAM_KIND)
        request = uuid7()
        env.hub.stored_requests[request] = Stored({"header": {"id": request, "user": ALICE, "follows": ""}})
        fresh = login("fresh")
        assert await program_records.store_login(env.context, ALICE, second, fresh, request) == 2
        assert hub.opened(second) == {**fresh, "use": use, "name": "Seat"}
        created = uuid7()
        assert await program_records.store_login(env.context, ALICE, created, login("new"), request) == 1
        assert (hub.opened(created), hub.served[created].primary) == (login("new"), False)
        assert hub.served[primary].record["header"]["version"] == 1
        assert await by_id(env, ALICE) == sorted([second, created])

    run(store_dsn, body)


def released(env: Env, rows: list[tuple[str, str, list[str]]]) -> Any:
    """The session service's environment whose desired state releases `rows` (record, owner, organizations)."""
    shared = [
        {"subscription_id": record, "owner_id": owner, "orgs": orgs, "kind": PROGRAM_KIND}
        for record, owner, orgs in rows
    ]
    section = {"api": program_records.PERSONAL_API, "shared": shared}
    return SimpleNamespace(context=env.context, desired={"subscriptions": section})


def session_of(org: str) -> Any:
    return SimpleNamespace(session_id=uuid7(), parent_session_id=None, depth=1, org_id=org, owner_id=BOB)


@pytest.mark.parametrize("owner", [ALICE, ORG_A])
def test_a_released_record_opens_only_by_the_hubs_list_and_its_sealed_use(store_dsn: str, owner: str) -> None:
    """The two checks of the first program (`model.ordered.entry`) for a record of the second one, a person's and an
    organization's by the same rule: the hub's row names the session's organization, and the sealed use allows it."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        def add(token: str, **extra: Any) -> str:
            return hub.add(login(token, **extra), owner=owner, kind=PROGRAM_KIND)

        named = add("named", use={"pool": False, "orgs": [ORG_A]})
        other = add("other", use={"pool": False, "orgs": []})
        plain = add("plain")
        rows = [(record, owner, [ORG_A]) for record in (named, other, plain)]
        service = released(env, rows)

        async def opened(record: str, org: str = ORG_A, given: Any = service) -> Any:
            try:
                return await ordered._released_opened(given, session_of(org), PROGRAM_KIND, record)
            except ordered.Refused as refused:
                return refused.reason

        assert await opened(named) == (owner, ("named", "account-named", 1))
        assert await opened(other) == orders.SEALED_USE
        # without a use the record serves its owner alone: the organization, nobody for a person
        assert await opened(plain) == ((owner, ("plain", "account-plain", 1)) if owner == ORG_A else orders.SEALED_USE)
        assert await opened(named, org=uuid7()) == orders.NOT_RELEASED
        assert await opened(named, given=released(env, [(named, owner, [])])) == orders.NOT_RELEASED
        assert await opened(named, given=released(env, [])) is None  # not in the list: the former path decides
        assert await opened(named, given=SimpleNamespace(context=env.context, desired=None)) is None

    run(store_dsn, body)


def test_a_record_of_the_own_sessions_opens_for_its_owner_everywhere(store_dsn: str) -> None:
    """ADR-1882, "Built: the own sessions as a use", for the second program as `Pool.allowed` for the first one: the
    row and the sealed use name the session's owner, in whatever organization; one without a use never serves so."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        use = {"pool": False, "orgs": [ALICE]}
        own = hub.add(login("own", use=use), owner=ALICE, kind=PROGRAM_KIND)
        plain = hub.add(login("plain"), owner=ALICE, kind=PROGRAM_KIND)
        service = released(env, [(own, ALICE, [ALICE]), (plain, ALICE, [ALICE])])

        async def opened(record: str, owner: str) -> Any:
            session = session_of(uuid7())
            session.owner_id = owner
            try:
                return await ordered._released_opened(service, session, PROGRAM_KIND, record)
            except ordered.Refused as refused:
                return refused.reason

        assert await opened(own, ALICE) == (ALICE, ("own", "account-own", 1))
        assert await opened(own, BOB) == orders.NOT_RELEASED
        assert await opened(plain, ALICE) == orders.SEALED_USE

    run(store_dsn, body)


@pytest.mark.parametrize("case", ["gone", "primary", "elsewhere", "refused", "lost", "no_account"])
def test_a_released_record_of_a_person_that_does_not_open_is_refused(
    store_dsn: str, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never another record: `absent` when the hub does not know it, or it is a primary record or another owner's;
    `unreadable` when it could not be read or carries no login."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        use = {"pool": False, "orgs": [ORG_A]}
        found = login("two", use=use)
        if case == "no_account":
            del found["account_id"]
        owner = ORG_A if case == "elsewhere" else ALICE
        record = hub.add(found, owner=owner, kind=PROGRAM_KIND, primary=case == "primary")
        if case == "gone":
            del hub.served[record]
        elif case == "refused":
            hub.refusals[record] = (503, {"error": "unavailable"})
        elif case == "lost":

            def lost(_record_id: str) -> tuple[int, dict[str, Any]]:
                raise httpx.ReadError("connection lost")

            monkeypatch.setattr(hub, "answer", lost)
        service = released(env, [(record, ALICE, [ORG_A])])
        with pytest.raises(ordered.Refused) as refused:
            await ordered._released_opened(service, session_of(ORG_A), PROGRAM_KIND, record)
        absent = case in {"gone", "primary", "elsewhere"}
        assert refused.value.reason == (orders.ABSENT if absent else orders.UNREADABLE)

    run(store_dsn, body)


def test_the_relay_opens_a_persons_released_record_by_its_sealed_use(store_dsn: str) -> None:
    """The central relay has no list of the hub for its sessions: it opens the ordered record of a person like a
    further one of the first program, also when it reads it for the first time, and only while its sealed use names
    the session's organization."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        named = hub.add(login("named", use={"pool": False, "orgs": [ORG_A]}), owner=ALICE, kind=PROGRAM_KIND)
        other = hub.add(login("other", use={"pool": False, "orgs": []}), owner=ALICE, kind=PROGRAM_KIND)
        primary = hub.add(login("own"), owner=ALICE, kind=PROGRAM_KIND, primary=True)

        def sealed(owner: str, use: object, org: str) -> bool:
            return operator.sealed_use_allows(env.context, owner, use, org)

        at = datetime.fromtimestamp(WALL, UTC)
        relay = ExecutorResolver(env.context, platform_key=lambda: None, sealed=sealed, now=lambda: at)
        injection = families.FAMILIES["openai"].kinds["subscription"]

        async def given(record: str) -> Any:
            access = {"seq": 1, "kind": "subscription", "source": "shared", "subscription_id": record}
            listed = books.Listed("s", "d", ORG_A, BOB, "A" * 43, "openai", access, None)
            return await relay.secret(listed, injection)

        for _round in range(2):  # read by its ID, then from the cache
            found = await given(named)
            assert isinstance(found, families.Secret)
            assert (found.value, found.fields) == ("named", {"owner_id": ALICE, "account_id": "account-named"})
            assert await given(other) == orders.SEALED_USE
            assert isinstance(await given(primary), str)
            assert isinstance(await given(uuid7()), str)

    run(store_dsn, body)


@pytest.mark.parametrize("opens", [True, False])
def test_a_manual_login_over_an_unreadable_primary_record_keeps_the_words_of_the_one_in_its_place(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, opens: bool
) -> None:
    """The primary record does not verify, so the login replaces it as it is. The owner stored a new one with a mailbox
    under the same ID and version meanwhile: the record the write names is the one whose words it carries. One that
    does not open keeps none."""

    async def body(env: Env, hub: SubscriptionHub) -> None:
        primary = hub.add(login("broken"), owner=ALICE, kind=PROGRAM_KIND, primary=True, author="bob")
        read = cache.fetch
        waiting = [opens]  # the owner stores the new one once, right after the first read

        async def fetch(context: Any, owner: str, kind: str) -> Any:
            try:
                return await read(context, owner, kind)
            finally:
                if waiting and waiting.pop():
                    words = login("new", name="Seat", mailbox=MAILBOX)
                    hub.add(words, owner=ALICE, kind=PROGRAM_KIND, primary=True, record_id=primary)

        monkeypatch.setattr(cache, "fetch", fetch)
        request_id = env.hub.add_request(seal_request("program.login", {}))
        assert await program_records.store_login(env.context, ALICE, None, login("again"), request_id) == 2
        hub.served[primary].record = env.hub.records[(ALICE, PROGRAM_KIND)]
        stored = hub.opened(primary)
        assert (stored["token"], stored.get("name")) == ("again", "Seat" if opens else None)
        assert stored.get("mailbox") == (MAILBOX if opens else None)

    run(store_dsn, body)
