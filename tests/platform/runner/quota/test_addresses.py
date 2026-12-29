"""U-RUN-quota, ADR-1892 sections 6d and 6e: the device that measures a subscription stores its account's address,
sealed for the members of each organization the hub names due and, for a record from before without one, for its owner
(`agent_runner.quota.addresses`): the address the record names, for the second program the one of its access token,
else the one the provider's profile names; a record nobody names is logged by its ID and nothing is written."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.subaddress import PROFILE_CLAIM, open_address, open_owner_address, seal_owner_address
from agent_runner.encoding import b64u_encode
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.quota import addresses, need, outcome
from agent_runner.quota.further import FurtherPoller
from agent_runner.quota.program_quota import ProgramQuotaPoller
from agent_runner.quota.subscription import POLL_S

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, WALL, Env, ck, kit_env
from ..credentials.subscription_kit import KIND, PROGRAM_KIND, SubscriptionHub, subscription_body

NOW = 1_795_000_000.0
DESIRED = {"quota_poll_owners": [ALICE], "subscriptions": {"api": 10, "outcomes": True}}
KEY = v.scope_key("org", ORG_A, 1)
WORKS = need.facts({"token": "t", "kind": "setup_token"})


class AddressHub:
    """The two routes of the addresses on the rig's hub: what is due and what was written."""

    def __init__(self, hub: SubscriptionHub) -> None:
        self.hub, self.asked, self.puts = hub, 0, []  # type: ignore[var-annotated]
        self.due: dict[str, list[str]] = {}
        self.owner_due: set[str] = set()
        self.kept: dict[str, dict[str, Any]] = {}
        """Record ID -> the owner's address the hub holds."""
        self.refusals: list[tuple[int, dict[str, Any]]] = []
        original = hub.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            split = urlsplit(target)
            parts = split.path.strip("/").split("/")
            if parts == ["v1", "device", "subscription-addresses"]:
                return self.listing(parse_qs(split.query)["owner_id"][0])
            if parts[:3] == ["v1", "device", "subscriptions"] and parts[4:] == ["addresses"]:
                hub.hub.check("api/device-subscription-addresses.request.json", body)
                if self.refusals:
                    return self.refusals.pop(0)
                self.puts.append((parts[3], body))
                self.due[parts[3]] = []
                self.owner_due.discard(parts[3])
                return 200, {"written": len(body["addresses"]), "unchanged": 0}
            answer: tuple[int, dict[str, Any]] = original(method, target, body)
            return answer

        hub.hub.route = route  # type: ignore[method-assign]

    def listing(self, owner: str) -> tuple[int, dict[str, Any]]:
        self.asked += 1
        found = [
            {
                "id": record_id,
                "kind": item.record["header"]["kind"],
                "version": item.record["header"]["version"],
                "address": self.kept.get(record_id),
                "owner_due": record_id in self.owner_due,
                "sealed": [],
                "due": self.due.get(record_id, [ORG_A]),
            }
            for record_id, item in sorted(self.hub.served.items())
            if item.owner_id == owner
        ]
        self.hub.hub.check("api/device-subscription-addresses-list.response.json", {"addresses": found})
        return 200, {"addresses": found}

    def named(self) -> list[tuple[str, str]]:
        """Each written record with the address a member opens."""
        found: list[tuple[str, str]] = []
        for record_id, body in self.puts:
            record = self.hub.served[record_id].record
            assert (body["version"], body["sig"]) == (record["header"]["version"], record["sig"])
            for item in body["addresses"]:
                assert (item["org_id"], item["epoch"]) == (ORG_A, 1)
                email = open_address(KEY, org_id=ORG_A, epoch=1, record_id=record_id, sealed=item["sealed"])
                found.append((record_id, email))
        return found

    def own(self) -> list[tuple[str, str]]:
        """Each written record with the address its owner opens."""
        return [
            (
                record_id,
                open_owner_address(
                    ck(epoch=body["address"]["epoch"]),
                    owner_id=ALICE,
                    epoch=body["address"]["epoch"],
                    record_id=record_id,
                    sealed=body["address"]["sealed"],
                ),
            )
            for record_id, body in self.puts
            if "address" in body
        ]


Body = Callable[[Env, SubscriptionHub, AddressHub, addresses.AddressWriter, list[httpx.Request]], Awaitable[None]]


Profile = httpx.Response | Exception


def run(dsn: str, body: Body, profile: Profile | list[Profile] | None = None) -> None:
    """`profile`: the provider's answer to every read of the profile, or a list with one answer each."""

    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            async with session(env.context.pool) as conn:
                await store_scope_key(conn, env.sync.storage_key, ("org", ORG_A, 1), KEY, source="wrap")
            hub = SubscriptionHub(env.hub).install()
            routes = AddressHub(hub)
            seen: list[httpx.Request] = []

            def provider(request: httpx.Request) -> httpx.Response:
                seen.append(request)
                answer = profile.pop(0) if isinstance(profile, list) else profile
                if isinstance(answer, Exception):
                    raise answer
                return httpx.Response(500) if answer is None else answer

            writer = addresses.AddressWriter(
                env.context,
                usage_url="https://provider.example/api/oauth/usage",
                client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
            )
            await body(env, hub, routes, writer, seen)

    asyncio.run(main())


async def synced(env: Env, kind: str = KIND) -> None:
    assert await subscriptions.sync_owner(env.context, ALICE, kind)


def state_of(hub: SubscriptionHub, record_id: str) -> subscriptions.State:
    """The version and the signature of the record the hub holds."""
    record = hub.served[record_id].record
    return subscriptions.state_of(record["header"]["version"], record)


def access_token(email: str) -> str:
    part = b64u_encode(json.dumps({PROFILE_CLAIM: {"email": email}}).encode())
    return f"e30.{part}.c2ln"


def test_a_record_gets_the_address_it_names(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        record = hub.add(subscription_body(), owner=ALICE)
        await synced(env)
        await writer.tick({**DESIRED, "subscriptions": {"api": 10}}, [ALICE], NOW)  # an older hub is never asked
        assert routes.asked == 0
        await writer.tick(DESIRED, [ALICE], NOW)
        assert routes.named() == [(record, "team@example.com")]
        await writer.tick(DESIRED, [ALICE], NOW + 1)  # nothing new: not asked again before `POLL_S`
        assert routes.asked == 1
        await writer.tick(DESIRED, [ALICE], NOW + POLL_S)
        assert (routes.asked, len(routes.puts), seen) == (2, 1, [])
        assert "team@example.com" not in env.log()

    run(store_dsn, body)


def test_a_new_version_is_written_at_once(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(subscription_body(), owner=ALICE)
        await synced(env)
        await writer.tick(DESIRED, [ALICE], NOW)
        hub.add(subscription_body(email="other@example.com"), owner=ALICE, version=2, record_id=record)
        routes.due.clear()  # the login cleared the stored address
        await synced(env)
        await writer.tick(DESIRED, [ALICE], NOW + 1)
        assert [email for _record, email in routes.named()[-1:]] == ["other@example.com"]

    run(store_dsn, _tolerant(body))


def _tolerant(body: Body) -> Body:
    """The first write names the version it opened, which the served record no longer has: only the last is opened."""

    async def found(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        original = routes.named

        def last() -> list[tuple[str, str]]:
            routes.puts[:] = routes.puts[-1:]
            return original()

        routes.named = last  # type: ignore[method-assign]
        await body(env, hub, routes, writer, seen)

    return found


def test_the_second_program_names_the_address_of_its_token(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        body = {"token": access_token("seat@example.com"), "refresh_token": "r", "account_id": "a"}
        records = {hub.add(body, owner=ALICE, kind=PROGRAM_KIND) for _ in range(2)}
        await synced(env, PROGRAM_KIND)
        await writer.tick(DESIRED, [ALICE], NOW)
        assert dict(routes.named()) == dict.fromkeys(records, "seat@example.com")
        assert seen == []

    run(store_dsn, body)


def test_a_setup_token_is_named_by_the_providers_profile(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        record = hub.add(subscription_body(email=None), owner=ALICE)
        await synced(env)
        await writer.tick(DESIRED, [ALICE], NOW)
        assert routes.named() == [(record, "holder@example.com")]
        assert [request.url.path for request in seen] == ["/api/oauth/profile"]

    run(store_dsn, body, httpx.Response(200, json={"account": {"email": "holder@example.com"}}))


@pytest.mark.parametrize("answer", [httpx.Response(403), httpx.Response(200, json={"account": {}})])
def test_a_record_nobody_names_is_reported_by_its_id_and_asked_about_once_per_login(
    store_dsn: str, answer: httpx.Response
) -> None:
    """Nothing is written for it - never an empty address -, and its owner logs it in again."""

    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        record = hub.add(subscription_body(email=None), owner=ALICE)
        routes.owner_due.add(record)
        await synced(env)
        for at in (NOW, NOW + POLL_S, NOW + 100 * POLL_S):
            await writer.tick(DESIRED, [ALICE], at)
            assert (routes.puts, len(seen)) == ([], 1)
            assert env.log().count(f"runner.quota address_unknown id={record}\n") == 1
        hub.add(subscription_body(email=None), owner=ALICE, version=2, record_id=record)
        await synced(env)
        await writer.tick(DESIRED, [ALICE], NOW + 101 * POLL_S)
        assert (routes.puts, len(seen)) == ([], 2)

    run(store_dsn, body, answer)


def test_a_marked_record_nobody_names_needs_a_login_until_its_address_is_stored(store_dsn: str) -> None:
    """`need.with_address`: from the round that found nobody naming it, for that version alone, until the hub no longer
    marks it; a list that fails changes nothing."""

    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(subscription_body(email=None), owner=ALICE)
        unmarked = hub.add(subscription_body(email=None), owner=ALICE)
        routes.owner_due.add(record)
        await synced(env)
        takes = {**DESIRED, "subscriptions": {"api": 10, "outcomes": True, "addresses": True}}

        def wanted(record_id: str, version: int = 1, state: dict[str, Any] = takes) -> need.Need | None:
            login = (record_id, version, state_of(hub, record_id)[1])
            return need.with_address(env.context, state, ALICE, login, None, found=WORKS)

        assert wanted(record) is None
        for at in (NOW, NOW + POLL_S):  # asked at the provider once, needed in every round
            await writer.tick(takes, [ALICE], at)
            assert wanted(record) == need.Need("address_unknown", "manual")
        assert (wanted(unmarked), wanted(record, 2), wanted(record, state=DESIRED)) == (None, None, None)
        token = need.Need("token_refused", "manual")
        login = (record, *state_of(hub, record))
        assert need.with_address(env.context, takes, ALICE, login, token, found=WORKS) == token
        routes.owner_due.clear()  # a client stored it
        await writer.tick(takes, [ALICE], NOW + 2 * POLL_S)
        assert wanted(record) is None
        routes.owner_due.add(record)
        await writer.tick(takes, [ALICE], NOW + 3 * POLL_S)
        assert wanted(record) is not None
        await writer.tick(takes, [], NOW + 3 * POLL_S + 1)  # no longer the measuring device
        assert (need.unnamed(env.context), need.judged(env.context)) == ({}, {})

    run(store_dsn, body, httpx.Response(403))


@pytest.mark.parametrize("silent", [httpx.Response(500), httpx.Response(429), httpx.ConnectError("no route"), None])
@pytest.mark.parametrize("version", [1, 2])
def test_a_new_login_of_a_record_nobody_named_waits_until_the_round_has_an_answer(
    store_dsn: str, silent: httpx.Response | Exception | None, version: int
) -> None:
    """`version` 1: the record was removed and stored again under its ID.
    `need.waits`: neither the provider (`silent`) nor the hub (None: its list fails) without an answer lets the new
    version send a reading without its need, or keeps another record from being read."""
    answers: list[Profile] = [httpx.Response(403), httpx.Response(403)]
    if silent is not None:
        answers.insert(1, silent)

    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        record = hub.add(subscription_body(email=None), owner=ALICE)
        routes.owner_due.add(record)
        await synced(env)
        takes = {**DESIRED, "subscriptions": {"api": 10, "outcomes": True, "addresses": True}}

        def waits(record_id: str) -> bool:
            return need.waits(env.context, takes, ALICE, (record_id, *state_of(hub, record_id)))

        await writer.tick(takes, [ALICE], NOW)
        former = state_of(hub, record)
        assert (waits(record), need.unnamed(env.context)) == (False, {ALICE: {record: former}})
        if version == 1:
            hub.served.pop(record)
            await synced(env)  # the device read a list without it: the list names no signature
        hub.add(subscription_body(email=None), owner=ALICE, version=version, record_id=record)
        other = hub.add(subscription_body(), owner=ALICE)
        await synced(env)
        assert (waits(record), waits(other)) == (True, True)  # new here, whatever its version: read after this round
        listing = routes.listing
        if silent is None:
            routes.listing = lambda _owner: (503, {"error": "unavailable"})  # type: ignore[assignment, method-assign]
        await writer.tick(takes, [ALICE], NOW + 30)
        assert (waits(record), waits(other)) == (True, False)
        assert need.unnamed(env.context) == {ALICE: {record: former}}  # never the new login's
        routes.listing = listing  # type: ignore[method-assign]
        await writer.tick(takes, [ALICE], NOW + 60)  # asked again with the next round, not after `POLL_S`
        assert (waits(record), need.unnamed(env.context)) == (False, {ALICE: {record: state_of(hub, record)}})
        assert (len(seen), answers) == (2 if silent is None else 3, [])

    run(store_dsn, body, answers)


@pytest.mark.parametrize("former", [1, 3])
def test_a_primary_login_stored_again_is_judged_as_the_one_the_poller_reads(store_dsn: str, former: int) -> None:
    """The notice read it at version 1 as the owner's primary record; the copy kept by its ID is still the login before
    it, at version `former`."""

    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(subscription_body(), owner=ALICE, primary=True, version=former)
        await synced(env)
        hub.add(subscription_body("double-subscription-token-2"), owner=ALICE, primary=True, record_id=record)
        await cache.fetch(env.context, ALICE, KIND)
        takes = {**DESIRED, "subscriptions": {"api": 10, "outcomes": True, "addresses": True}}
        await writer.tick(takes, [ALICE], NOW)
        assert need.waits(env.context, takes, ALICE, (record, *state_of(hub, record))) is False
        assert routes.named() == [(record, "team@example.com")]  # over the stored record, by its signature

    run(store_dsn, body)


@pytest.mark.parametrize(("former", "present"), [(1, 2), (1, 1), (3, 1)])
@pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND])
def test_a_newer_login_that_is_no_longer_the_primary_one_is_judged(
    store_dsn: str, kind: str, former: int, present: int
) -> None:
    """The owner chose the use of the primary record: the copy by its ID is the newer login of a further record, the
    one under the owner is the login before it. The quota round measures the login the address round judged, while both
    copies are cached."""

    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        before, login = subscription_body("double-subscription-token-former"), subscription_body()
        if kind == PROGRAM_KIND:
            before, login = (
                {"token": access_token(email), "refresh_token": "r", "account_id": "a"}
                for email in ("former@example.com", "team@example.com")
            )
        record = hub.add(before, owner=ALICE, kind=kind, primary=True, version=former)
        await cache.fetch(env.context, ALICE, kind)
        hub.add(login, owner=ALICE, kind=kind, version=present, record_id=record, ts=WALL + 1)
        await subscriptions.fetch(env.context, record, kind)
        section = {"api": program_records.PERSONAL_API, "outcomes": True, "addresses": True}
        takes = {**DESIRED, "subscriptions": section}
        await writer.tick(takes, [ALICE], NOW)
        assert need.waits(env.context, takes, ALICE, (record, *state_of(hub, record))) is False
        assert routes.named() == [(record, "team@example.com")]
        async with session(env.pool) as conn:
            assert await cache.cached(conn, ALICE, kind) is not None
            assert await subscriptions.cached(conn, record, kind) is not None
        measured: list[str] = []

        def usage(request: httpx.Request) -> httpx.Response:
            measured.append(request.headers["authorization"])
            return httpx.Response(403)

        def client() -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.MockTransport(usage))

        if kind == PROGRAM_KIND:
            await ProgramQuotaPoller(context=env.context, client=client, central=lambda *_args: True).tick(takes, NOW)
        else:
            url = "https://provider.example/api/oauth/usage"
            await FurtherPoller(context=env.context, url=url, client=client).tick(takes, NOW)
        assert set(measured) == {f"Bearer {login['token']}"}

    run(store_dsn, body)


@pytest.mark.parametrize(
    "ended",
    [
        {"kind": "oauth_login", "relogin": "renewal_refused"},
        {"kind": "login_token", "token": "over", "expires_at": "2026-11-17T00:00:00.000Z"},
        {"kind": "oauth_login"},
    ],
)
def test_the_address_a_record_names_is_stored_although_its_login_has_ended(
    store_dsn: str, ended: dict[str, Any]
) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        record = hub.add({"email": "team@example.com", **ended}, owner=ALICE)
        routes.owner_due.add(record)
        await synced(env)
        await writer.tick(DESIRED, [ALICE], NOW)
        assert (routes.own(), routes.named()) == ([(record, "team@example.com")], [(record, "team@example.com")])
        assert (need.unnamed(env.context), seen) == ({ALICE: {}}, [])

    run(store_dsn, body)


@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        (KIND, {"email": None, "kind": "setup_token", "token": "works"}),
        (KIND, {"email": None, "kind": "oauth_login", "relogin": "renewal_refused"}),
        (PROGRAM_KIND, {"account_id": "a", "kind": "oauth_login", "relogin": "renewal_refused"}),
    ],
)
def test_a_rotated_key_never_makes_a_record_nameless(
    store_dsn: str, kind: str, fields: dict[str, Any], held: bool
) -> None:
    """The address the hub holds under the older epoch is sealed again, for the owner and for an organization due;
    `held`: this device still has that epoch's key. Without it nothing is written, and the owner is not told that the
    account is unknown."""

    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(fields, owner=ALICE, kind=kind, version=2, epoch=2)
        sealed = seal_owner_address(
            ck() if held else ck(epoch=3), owner_id=ALICE, epoch=1, record_id=record, email="seat@example.com"
        )
        routes.kept[record] = {"epoch": 1, "sealed": sealed}
        routes.owner_due.add(record)
        await env.add_ck(epoch=2)
        await synced(env, kind)
        await writer.tick(DESIRED, [ALICE], NOW)
        written = [(record, "seat@example.com")] if held else []
        assert (routes.own(), routes.named()) == (written, written)
        assert [body["address"]["epoch"] for _id, body in routes.puts] == ([2] if held else [])
        assert need.unnamed(env.context) == {ALICE: {}}
        assert (f"address_unopened id={record} error=CryptoError" in env.log()) is not held
        assert "seat@example.com" not in env.log()

    run(store_dsn, body, httpx.Response(403))


def test_a_record_of_the_second_program_nobody_names_is_reported(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        record = hub.add({"token": "opaque", "refresh_token": "r"}, owner=ALICE, kind=PROGRAM_KIND)
        await synced(env, PROGRAM_KIND)
        await writer.tick(DESIRED, [ALICE], NOW)
        assert (routes.puts, seen) == ([], [])  # the first program's provider is never asked about it
        assert f"address_unknown id={record}\n" in env.log()

    run(store_dsn, body)


@pytest.mark.parametrize("orgs", [[ORG_A], []])
def test_a_record_from_before_gets_its_owners_address(store_dsn: str, orgs: list[str]) -> None:
    """`owner_due`: sealed under the owner's key in the same write as the organizations' ones, also without any."""

    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(subscription_body(), owner=ALICE)
        routes.due[record] = orgs
        routes.owner_due.add(record)
        await synced(env)
        await writer.tick(DESIRED, [ALICE], NOW)
        assert (len(routes.puts), routes.own()) == (1, [(record, "team@example.com")])
        assert routes.named() == [(record, "team@example.com") for _org in orgs]
        assert f"addresses_stored id={record} orgs={len(orgs)} owner=yes" in env.log()

    run(store_dsn, body)


def test_a_refused_organization_keeps_the_address_not_from_the_owner(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(subscription_body(), owner=ALICE)
        routes.owner_due.add(record)
        await synced(env)
        routes.refusals.append((400, {"error": "request_invalid", "detail": {"pointers": ["/addresses/0/epoch"]}}))
        await writer.tick(DESIRED, [ALICE], NOW)
        assert routes.own() == [(record, "team@example.com")]
        assert routes.named() == [(record, "team@example.com")]
        assert [len(body["addresses"]) for _record, body in routes.puts] == [0, 1]  # each alone

    run(store_dsn, body)


@pytest.mark.parametrize("answer", [httpx.Response(500), httpx.ConnectError("no route"), httpx.Response(200, text="x")])
def test_a_provider_without_an_answer_writes_nothing(store_dsn: str, answer: httpx.Response | Exception) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, seen: list[Any]) -> None:
        hub.add(subscription_body(email=None), owner=ALICE)
        await synced(env)
        await writer.tick(DESIRED, [ALICE], NOW)
        assert (routes.puts, len(seen)) == ([], 1)

    run(store_dsn, body, answer)


def test_an_organization_whose_key_the_device_does_not_hold_is_left(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(subscription_body(), owner=ALICE)
        routes.due[record] = [uuid7()]
        await synced(env)
        await writer.tick(DESIRED, [ALICE], NOW)
        assert (routes.asked, routes.puts) == (1, [])

    run(store_dsn, body)


def test_a_refused_write_is_tried_again_with_the_next_round(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(subscription_body(), owner=ALICE)
        await synced(env)
        routes.refusals.append((409, {"error": "version_conflict", "detail": {"expected": 2}}))
        await writer.tick(DESIRED, [ALICE], NOW)
        assert routes.puts == []
        await writer.tick(DESIRED, [ALICE], NOW + 1)
        assert routes.named() == [(record, "team@example.com")]
        await writer.tick(DESIRED, [], NOW + 2)  # no longer the measuring device: its state goes
        assert writer.owners == {}

    run(store_dsn, body)


def test_one_refused_organization_keeps_the_address_from_no_other(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, routes: AddressHub, writer: Any, _seen: list[Any]) -> None:
        record = hub.add(subscription_body(), owner=ALICE)
        other = uuid7()
        async with session(env.context.pool) as conn:
            await store_scope_key(conn, env.sync.storage_key, ("org", other, 1), KEY, source="wrap")
        routes.due[record] = [ORG_A, other]
        await synced(env)
        wrong = (400, {"error": "request_invalid", "detail": {"pointers": ["/addresses/1/epoch"]}})
        routes.refusals += [wrong, wrong]  # the whole write, then its first item alone
        await writer.tick(DESIRED, [ALICE], NOW)
        assert [[item["org_id"] for item in sent["addresses"]] for _id, sent in routes.puts] == [[other]]
        assert "address_failed" in env.log()
        routes.due[record] = [ORG_A]
        await writer.tick(DESIRED, [ALICE], NOW + 1)  # the refused one again with the next round
        assert [item["org_id"] for item in routes.puts[-1][1]["addresses"]] == [ORG_A]

    run(store_dsn, body)


def test_only_a_hub_that_names_it_takes_failures_and_addresses() -> None:
    assert outcome.accepted(DESIRED) is True
    older = ({"subscriptions": None}, {"subscriptions": {"api": 99}}, {"subscriptions": {"outcomes": 1}})
    for state in (None, {}, *older):
        assert outcome.accepted(state) is False
        assert need.takes_address(state) is False
    assert need.takes_address({"subscriptions": {"api": need.API, "addresses": True}}) is True
    for section in ({"api": 3, "addresses": True}, {"api": 10, "addresses": 1}, {"api": 10}):
        assert need.takes_address({"subscriptions": section}) is False
    assert outcome.failure({"owner_id": ALICE}, outcome.UNREACHABLE, NOW) == {
        "owner_id": ALICE,
        "failure": "unreachable",
        "fetched_at": "2026-11-18T11:06:40.000Z",
    }
