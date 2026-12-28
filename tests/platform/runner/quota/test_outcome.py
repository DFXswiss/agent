"""U-RUN-quota, ADR-1892 section 6d: a measurement that gives no reading tells the hub its cause
(`agent_runner.quota.outcome`), for every poller of a subscription - the owner's own record, the further ones and those
of the second program -, and only towards a hub that takes it (`subscriptions.outcomes`)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.quota import outcome
from agent_runner.quota.program_quota import ACCOUNT_API, FAMILY_API, ProgramQuotaPoller

from ..credentials.identity_kit import ORG_A
from ..credentials.subscription_kit import SubscriptionHub
from ..model.kit import ALICE, TOKEN, Env, store_record, subscription_body
from . import test_further as further
from . import test_program_every_record as every
from . import test_program_quota as program
from . import test_subscription as own
from .double import USAGE_PATH, UsageDouble

NOW = 1_795_000_000.0
AT = "2026-11-18T11:06:40.000Z"
OUTCOMES: dict[str, Any] = {"quota_poll_owners": [ALICE], "subscriptions": {"api": FAMILY_API, "outcomes": True}}
ANSWERS: list[tuple[int, Any, str]] = [
    (429, {}, outcome.RATE_LIMITED),
    (500, {}, outcome.PROVIDER_ERROR),
    (200, b"not json", outcome.INVALID_ANSWER),
    (200, {}, outcome.NO_WINDOWS),
]


async def drained(env: Env) -> None:
    """The items pass `contracts/outbox/quota.json` at the hub, and none holds the token."""
    await env.sync.pusher.drain()
    assert TOKEN not in env.log()


@pytest.mark.parametrize(("status", "answer", "cause"), ANSWERS)
def test_the_owners_own_record_names_its_cause(store_dsn: str, status: int, answer: Any, cause: str) -> None:
    async def body(env: Env, double: UsageDouble) -> None:
        double.queue(USAGE_PATH, status, answer)
        await own.poller(env, double).tick(OUTCOMES, NOW)
        assert await own.quota_items(env) == [{"owner_id": ALICE, "failure": cause, "fetched_at": AT}]
        await drained(env)

    own.run(store_dsn, body)


@pytest.mark.parametrize(("status", "answer", "cause"), ANSWERS)
def test_a_further_record_names_its_cause(store_dsn: str, status: int, answer: Any, cause: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(further.further(), owner=ALICE)
        double.queue(USAGE_PATH, status, answer)
        await further.poller(env, double).tick(OUTCOMES, NOW)
        [item] = await further.quota_items(env)
        assert item == {"owner_id": ALICE, "subscription_id": record, "failure": cause, "fetched_at": AT}
        await drained(env)

    further.run(store_dsn, body)


@pytest.mark.parametrize(
    ("answer", "cause"),
    [
        (httpx.Response(429), outcome.RATE_LIMITED),
        (httpx.Response(500), outcome.PROVIDER_ERROR),
        (httpx.Response(200, content=b"not json"), outcome.INVALID_ANSWER),
        (httpx.Response(200, json=program.document()), outcome.NO_WINDOWS),
    ],
)
def test_a_record_of_the_second_program_names_its_cause(store_dsn: str, answer: httpx.Response, cause: str) -> None:
    async def body(env: Env, endpoint: program.Endpoint) -> None:
        program.add(env, program.login())
        endpoint.answers.append(answer)
        await program.poller(env, endpoint).tick(OUTCOMES, NOW)
        [item] = await program.quota_items(env)
        assert (item["owner_id"], item["failure"], item["fetched_at"]) == (ALICE, cause, AT)
        assert "windows" not in item
        await env.sync.pusher.drain()
        await program.assert_no_secret(env)

    program.run(store_dsn, body)


@pytest.mark.parametrize("owner", [ALICE, ORG_A])
def test_every_record_of_the_second_program_names_its_cause_by_its_id(store_dsn: str, owner: str) -> None:
    """Each record of a person as of an organization, the one the forms without an ID mean and any other."""
    state = {"quota_poll_owners": [owner], "subscriptions": {"api": ACCOUNT_API, "outcomes": True}}

    async def body(env: Env, hub: SubscriptionHub, usage: every.Usage, found: ProgramQuotaPoller) -> None:
        first, second = (every.add(hub, name, owner=owner, primary=name == "a") for name in "ab")
        await every.synced(env, owner)
        usage.answers.update({"access-a": [httpx.Response(500)], "access-b": [httpx.Response(429)]})
        await found.tick(state, NOW)
        causes = {item.pop("subscription_id"): item for item in await program.quota_items(env)}
        base = {"owner_id": owner, "family": "openai", "fetched_at": AT}
        assert causes == {
            first: {**base, "failure": outcome.PROVIDER_ERROR},
            second: {**base, "failure": outcome.RATE_LIMITED},
        }
        await env.sync.pusher.drain()

    every.run(store_dsn, body)


def test_no_connection_and_a_logged_out_record_are_causes_too(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        out, reachable = hub.add(further.further(token=None), owner=ALICE), hub.add(further.further(), owner=ALICE)
        polls = further.poller(env, double)
        polls.url = "http://127.0.0.1:9" + USAGE_PATH
        await polls.tick(OUTCOMES, NOW)
        causes = {item["subscription_id"]: item["failure"] for item in await further.quota_items(env)}
        assert causes == {out: outcome.NO_LOGIN, reachable: outcome.UNREACHABLE}
        await drained(env)

    further.run(store_dsn, body)


def test_a_record_that_does_not_open_is_told_once_the_hub_takes_causes(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub was updated after the runner: the cause is told then, and only once."""

    def closed(_context: Any, _item: Any) -> Any:
        raise CredentialUnavailable("key_missing")

    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        record = hub.add(further.further(), owner=ALICE)
        monkeypatch.setattr(subscriptions, "opened", closed)
        polls = further.poller(env, double)
        await polls.tick({**OUTCOMES, "subscriptions": {"api": FAMILY_API}}, NOW)
        assert await further.quota_items(env) == []
        for later in (30, 60):
            await polls.tick(OUTCOMES, NOW + later)
        [item] = await further.quota_items(env)
        assert (item["subscription_id"], item["failure"]) == (record, outcome.UNOPENED)

    further.run(store_dsn, body)


def test_the_own_record_without_a_connection_names_it(store_dsn: str) -> None:
    async def body(env: Env, double: UsageDouble) -> None:
        polls = own.poller(env, double)
        polls.url = "http://127.0.0.1:9" + USAGE_PATH
        await polls.tick(OUTCOMES, NOW)
        assert [item["failure"] for item in await own.quota_items(env)] == [outcome.UNREACHABLE]

    own.run(store_dsn, body)


def test_another_own_record_within_the_demanded_wait_names_it_once(store_dsn: str) -> None:
    """The wait of a `429` holds for the record that takes the place of the limited one: it is not read, and the hub
    learns why at once instead of `no_device` after its own wait."""

    async def body(env: Env, double: UsageDouble) -> None:
        polls = own.poller(env, double)
        double.queue(USAGE_PATH, 429, {}, {"retry-after": "1200"})
        await polls.tick(OUTCOMES, NOW)
        store_record(env, "claude_subscription", subscription_body(), version=2)
        await cache.refresh_owner(env.context, ALICE)
        await polls.tick(OUTCOMES, NOW + 10)
        await polls.tick(OUTCOMES, NOW + 20)
        assert len(double.requests) == 1
        assert [item["failure"] for item in await own.quota_items(env)] == [outcome.RATE_LIMITED] * 2
        await polls.tick(OUTCOMES, NOW + 1300)
        assert [path for path, _headers in double.requests].count(USAGE_PATH) == 2

    own.run(store_dsn, body)


def test_an_older_hub_gets_no_cause(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, double: UsageDouble) -> None:
        hub.add(further.further(), owner=ALICE)
        double.queue(USAGE_PATH, 500, {})
        older = {**OUTCOMES, "subscriptions": {"api": FAMILY_API}}
        await further.poller(env, double).tick(older, NOW)
        assert len(double.requests) == 1
        assert await further.quota_items(env) == []

    further.run(store_dsn, body)
