"""U-RUN-quota (HOT-39, ADR-081 section 8): the account behind a subscription token. The reference is the hex SHA-256 of
`claude-account:` and the lower-case account UUID of the profile endpoint; both quota pollers read it once per record
version after a successful reading and send it as `quota.account_ref`, only to a hub with `subscriptions.api >= 3`."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from agent_runner.credentials import cache
from agent_runner.quota import account
from agent_runner.quota.further import FurtherPoller
from agent_runner.quota.subscription import SubscriptionPoller
from agent_runner.sync.outbox import open_item

from ..credentials.subscription_kit import SubscriptionHub
from ..model.kit import ALICE, TOKEN, Env, model_env, store_record, subscription_body
from .double import ACCOUNT_ID, PROFILE_PATH, USAGE_PATH, UsageDouble

NOW = 1_795_000_000.0
REF = hashlib.sha256(f"claude-account:{ACCOUNT_ID}".encode()).hexdigest()
PRIMARY = {"quota_poll_owners": [ALICE], "subscriptions": {"api": 3}}
VERSIONED = {"api": 3, "quota_version": True}
"""The section of a hub that takes the measured record version as well."""


def test_the_reference_of_an_account() -> None:
    assert (
        account.profile_url("https://api.example.test/api/oauth/usage") == "https://api.example.test/api/oauth/profile"
    )
    assert account.profile_url("http://127.0.0.1:9/api/oauth/usage/") == "http://127.0.0.1:9/api/oauth/profile"
    assert account.account_ref(ACCOUNT_ID.upper()) == REF
    assert account.REF_RE.fullmatch(REF)
    assert account.ref_of({"account": {"uuid": ACCOUNT_ID}}) == REF
    documents: tuple[object, ...] = (
        None,
        [],
        {},
        {"account": None},
        {"account": {"uuid": 5}},
        {"account": {"uuid": "x"}},
    )
    for document in documents:
        assert account.ref_of(document) is None


def test_the_hub_must_announce_the_account_api() -> None:
    assert account.api(PRIMARY) is True
    for desired in (None, {}, {"subscriptions": None}, {"subscriptions": {"api": 2}}, {"subscriptions": {"api": True}}):
        assert account.api(desired) is False


def _client(answer: Callable[[httpx.Request], httpx.Response]) -> Callable[[], httpx.AsyncClient]:
    return lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer))


@pytest.mark.parametrize(
    ("answer", "found"),
    [
        (lambda request: httpx.Response(200, json={"account": {"uuid": ACCOUNT_ID}}), REF),
        (lambda request: httpx.Response(200, json={"account": {}}), None),
        (lambda request: httpx.Response(200, content=b"not json"), None),
        (lambda request: httpx.Response(403, json={"error": "scope"}), None),
    ],
)
def test_reading_the_reference(answer: Callable[[httpx.Request], httpx.Response], found: str | None) -> None:
    seen: list[httpx.Request] = []

    def recorded(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer(request)

    usage = "https://api.example.test/api/oauth/usage"
    assert asyncio.run(account.read_ref(_client(recorded), usage, TOKEN)) == found
    [request] = seen
    assert str(request.url) == "https://api.example.test/api/oauth/profile"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert request.headers["anthropic-beta"] == "oauth-2025-04-20"


def test_a_transport_error_reads_no_reference() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert asyncio.run(account.read_ref(_client(broken), "http://x.test/api/oauth/usage", TOKEN)) is None
    assert asyncio.run(account.read_address(_client(broken), "http://x.test/api/oauth/usage", TOKEN)) == (False, None)


@pytest.mark.parametrize(
    ("answer", "found"),
    [
        (httpx.Response(200, json={"account": {"email": "holder@example.com"}}), (True, "holder@example.com")),
        (httpx.Response(200, json={"account": {"email": "nobody"}}), (True, None)),
        (httpx.Response(200, json={"account": None}), (True, None)),
        (httpx.Response(200, json=[]), (True, None)),
        (httpx.Response(401), (True, None)),
        (httpx.Response(403), (True, None)),
        (httpx.Response(429), (False, None)),
        (httpx.Response(200, content=b"not json"), (False, None)),
    ],
)
def test_reading_the_address(answer: httpx.Response, found: tuple[bool, str | None]) -> None:
    """An answer without an address is final for the token; no answer is asked again."""
    seen: list[str] = []

    def recorded(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return answer

    usage = "https://api.example.test/api/oauth/usage"
    assert asyncio.run(account.read_address(_client(recorded), usage, TOKEN)) == found
    assert seen == ["https://api.example.test/api/oauth/profile"]


# --- the primary record's poller ---


async def _items(env: Env) -> list[dict[str, Any]]:
    rows = await env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
    return [open_item(env.sync.storage_key, seq, kind, bytes(blob)) for seq, kind, blob in rows if kind == "quota"]


def _primary(dsn: str, body: Callable[[Env, UsageDouble], Awaitable[None]]) -> None:
    async def main() -> None:
        async with model_env(dsn) as env:
            store_record(env, "claude_subscription", subscription_body())
            await cache.fetch(env.context, ALICE, "claude_subscription")
            with UsageDouble(TOKEN) as double:
                await body(env, double)

    asyncio.run(main())


def _paths(double: UsageDouble) -> list[str]:
    return [path for path, _headers in double.requests]


def test_the_primary_poller_names_the_account_once_per_version(store_dsn: str) -> None:
    async def body(env: Env, double: UsageDouble) -> None:
        polls = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        await polls.tick({"quota_poll_owners": [ALICE], "subscriptions": {"api": 2}}, NOW)  # an older hub
        await polls.tick(PRIMARY, NOW + 900)
        await polls.tick(PRIMARY, NOW + 1800)  # the same version: the profile is not read again
        assert _paths(double) == [USAGE_PATH, USAGE_PATH, PROFILE_PATH, USAGE_PATH]
        items = await _items(env)
        assert ["account_ref" in item for item in items] == [False, True, True]
        assert items[1]["account_ref"] == REF
        assert all("record_version" not in item for item in items)  # no hub that takes it
        await env.sync.pusher.drain()  # the hub checks contracts/outbox/quota.json
        assert [item["item_kind"] for item in env.hub.items()].count("quota") == 3
        # a new login: read again; a failed read sends no reference and is tried at the next poll
        store_record(env, "claude_subscription", subscription_body(), version=2)
        await cache.refresh_owner(env.context, ALICE)
        double.queue(PROFILE_PATH, 500, {"error": "x"})
        await polls.tick(PRIMARY, NOW + 2700)
        assert f"account_unreadable owner={ALICE}" in env.log()
        assert "account_ref" not in (await _items(env))[-1]
        await polls.tick({**PRIMARY, "subscriptions": VERSIONED}, NOW + 3600)
        assert (await _items(env))[-1]["account_ref"] == REF
        assert (await _items(env))[-1]["record_version"] == 2  # the version whose token was measured
        await env.sync.pusher.drain()
        assert _paths(double)[-4:] == [USAGE_PATH, PROFILE_PATH, USAGE_PATH, PROFILE_PATH]
        assert TOKEN not in env.log()
        # the owner leaves the list: its reference goes
        await polls.tick({**PRIMARY, "quota_poll_owners": []}, NOW + 4500)
        assert polls.refs == {}

    _primary(store_dsn, body)


def test_a_refused_reading_reads_no_profile(store_dsn: str) -> None:
    async def body(env: Env, double: UsageDouble) -> None:
        polls = SubscriptionPoller(context=env.context, url=double.url + USAGE_PATH)
        double.queue(USAGE_PATH, 403, {"error": "x"})
        await polls.tick(PRIMARY, NOW)
        assert _paths(double) == [USAGE_PATH]
        assert await _items(env) == [{"owner_id": ALICE, "unavailable": True, "fetched_at": "2026-11-18T11:06:40.000Z"}]

    _primary(store_dsn, body)


# --- further subscriptions ---

FURTHER = {"quota_poll_owners": [ALICE], "subscriptions": {"api": 3}}


def test_the_further_poller_names_the_account_once_per_version(store_dsn: str) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env:
            hub = SubscriptionHub(env.hub).install()
            record = hub.add({"email": None, "kind": "setup_token", "name": "Team", "token": TOKEN}, owner=ALICE)
            with UsageDouble(TOKEN) as double:
                polls = FurtherPoller(context=env.context, url=double.url + USAGE_PATH)
                await polls.tick({**FURTHER, "subscriptions": {"api": 2}}, NOW)  # an older hub: no reference
                await polls.tick(FURTHER, NOW + 900)
                await polls.tick(FURTHER, NOW + 1800)
                assert _paths(double) == [USAGE_PATH, USAGE_PATH, PROFILE_PATH, USAGE_PATH]
                items = await _items(env)
                assert [item.get("account_ref") for item in items] == [None, REF, REF]
                assert {item["subscription_id"] for item in items} == {record}
                await env.sync.pusher.drain()
                # a new login whose profile cannot be read: no reference, tried again at the next poll
                hub.add(
                    {"email": None, "kind": "setup_token", "name": "Team", "token": TOKEN},
                    owner=ALICE,
                    version=2,
                    record_id=record,
                )
                double.queue(PROFILE_PATH, 403, {"error": "scope"})
                await polls.tick(FURTHER, NOW + 2700)
                assert f"account_unreadable id={record}" in env.log()
                assert "account_ref" not in (await _items(env))[-1]
                assert all("record_version" not in item for item in await _items(env))
                await polls.tick({**FURTHER, "subscriptions": VERSIONED}, NOW + 3600)
                last = (await _items(env))[-1]
                assert (last["account_ref"], last["record_version"]) == (REF, 2)
                await env.sync.pusher.drain()
                # the record leaves the list: its reference goes
                await polls.tick({**FURTHER, "quota_poll_owners": []}, NOW + 4500)
                assert polls.refs == {}

    asyncio.run(main())
