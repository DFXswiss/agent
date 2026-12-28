"""U-RUN-quota (ADR-1882, amendment of 2026-12-27): every subscription of the second program an owner holds is measured
alike and by its ID, a new version at once and with the early retries of the first program's further records; before,
only the one record of `/v1/device/credentials` was measured, and nothing once that one was removed."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.login.program_login import KIND
from agent_runner.quota import program_account, program_quota
from agent_runner.quota.parsers import program_windows
from agent_runner.quota.renewal import EARLY_RETRY_S, Outcome
from agent_runner.quota.subscription import POLL_S
from agent_runner.sessions.records import time_text

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, Env, kit_env
from ..credentials.subscription_kit import SubscriptionHub
from .test_program_quota import NOW, USAGE, central, desired, login, quota_items

STATE = desired(ORG_A, api=program_quota.RECORDS_API)


class Usage:
    """The usage endpoint: each access token has its own answers, the last one for good; the documents by default."""

    def __init__(self) -> None:
        self.answers: dict[str, list[httpx.Response | Exception]] = {}
        self.asked: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        token = request.headers["authorization"].removeprefix("Bearer ")
        self.asked.append(token)
        waiting = self.answers.get(token, [])
        found = waiting.pop(0) if waiting else httpx.Response(200, json=USAGE)
        if isinstance(found, Exception):
            raise found
        return found


Body = Callable[[Env, SubscriptionHub, Usage, program_quota.ProgramQuotaPoller], Awaitable[None]]


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck(owner=ORG_A)
            await env.add_ck()
            hub = SubscriptionHub(env.hub, state_api=program_quota.RECORDS_API).install()
            usage = Usage()
            found = program_quota.ProgramQuotaPoller(
                context=env.context,
                client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(usage.handler)),
                central=central,
                clock=lambda: 0.0,
            )
            await body(env, hub, usage, found)

    asyncio.run(main())


def add(hub: SubscriptionHub, label: str, **changes: Any) -> str:
    return hub.add(login(token=f"access-{label}"), **{"owner": ORG_A, "kind": KIND, **changes})


async def synced(env: Env, owner: str = ORG_A) -> None:
    assert await subscriptions.sync_owner(env.context, owner, KIND)


@pytest.mark.parametrize("owner", [ORG_A, ALICE])
def test_every_record_is_measured_by_its_id(store_dsn: str, owner: str) -> None:
    state = desired(owner, api=program_quota.RECORDS_API)

    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        first, second, third = (add(hub, name, owner=owner, primary=name == "a") for name in "abc")
        await synced(env, owner)
        await found.tick(state, NOW)
        items = {item["subscription_id"]: item for item in await quota_items(env)}
        assert set(items) == {first, second, third}
        for record_id, item in items.items():
            assert item == {
                "owner_id": owner,
                "family": "openai",
                "subscription_id": record_id,
                "windows": program_windows(USAGE),
                "fetched_at": time_text(NOW),
            }
        await found.tick(state, NOW + POLL_S - 1)
        assert len(usage.asked) == 3
        await found.tick(state, NOW + POLL_S)
        assert sorted(usage.asked) == sorted(2 * ["access-a", "access-b", "access-c"])

    run(store_dsn, body)


def test_a_reading_names_the_account_only_towards_a_hub_that_takes_it(store_dsn: str) -> None:
    """HOT-39 for the second program (owner order of 2026-12-27): `account_ref` of the login the reading was made with,
    none for a login without an address and none towards a hub below `ACCOUNT_API`."""
    accounts = desired(ORG_A, api=program_quota.ACCOUNT_API)

    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        named, unnamed = add(hub, "a"), add(hub, "b")
        hub.add(login(token="access-a", email="Seat@example.com"), owner=ORG_A, kind=KIND, version=2, record_id=named)
        await synced(env)
        await found.tick(STATE, NOW)
        assert all("account_ref" not in item for item in await quota_items(env))
        await found.tick(accounts, NOW + POLL_S)
        refs = {item["subscription_id"]: item.get("account_ref") for item in (await quota_items(env))[2:]}
        ref = program_account.ref_of(login(email="seat@example.com"))
        assert ref is not None
        assert refs == {named: ref, unnamed: None}
        # another login of the record: its own account; a refused one names none
        hub.add(login(token="access-a", email="other@example.com"), owner=ORG_A, kind=KIND, version=3, record_id=named)
        await synced(env)
        usage.answers["access-b"] = [httpx.Response(401)]
        await found.tick(accounts, NOW + 2 * POLL_S)
        last = {item["subscription_id"]: item for item in (await quota_items(env))[4:]}
        assert last[named]["account_ref"] not in (None, ref)
        assert last[unnamed]["unavailable"] is True
        assert "account_ref" not in last[unnamed]
        assert all("record_version" not in item for item in await quota_items(env))
        # a hub that takes the measured version beside the account
        versioned = {**accounts, "subscriptions": {**accounts["subscriptions"], "quota_version": True}}
        await found.tick(versioned, NOW + 3 * POLL_S)
        versions = {item["subscription_id"]: item.get("record_version") for item in (await quota_items(env))[6:]}
        assert versions[named] == 3
        assert versions.get(unnamed) is None

    run(store_dsn, body)


def test_the_record_that_is_left_is_measured_on(store_dsn: str) -> None:
    """The record of `/v1/device/credentials` is removed while another one exists: the other one is measured as
    before, and what was kept for the removed one goes."""

    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        first, second = add(hub, "a", primary=True), add(hub, "b")
        await synced(env)
        await found.tick(STATE, NOW)
        assert set(found.records) == {first, second}
        del hub.served[first], env.hub.records[(ORG_A, KIND)]
        await cache.fetch(env.context, ORG_A, KIND)  # the hub's `404` purges it
        usage.asked.clear()
        await found.tick(STATE, NOW + POLL_S)
        assert usage.asked == ["access-b"]
        assert set(found.records) == {second}
        assert found.settled(second) == NOW + POLL_S
        assert found.settled(first) == float("-inf")

    run(store_dsn, body)


def test_a_hub_that_takes_no_record_id_gets_the_one_record_as_before(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        add(hub, "a", primary=True)
        add(hub, "b")
        await synced(env)
        await found.tick(desired(ORG_A, api=program_records.API), NOW)
        assert usage.asked == ["access-a"]
        [item] = await quota_items(env)
        assert "subscription_id" not in item

    run(store_dsn, body)


def test_a_new_record_and_a_new_login_are_read_at_the_next_tick(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        add(hub, "a", primary=True)
        await found.tick(STATE, NOW)
        second = add(hub, "b")
        await synced(env)
        await found.tick(STATE, NOW + 1)
        assert usage.asked == ["access-a", "access-b"]
        add(hub, "b2", version=2, record_id=second)
        await synced(env)
        await found.tick(STATE, NOW + 2)
        assert usage.asked == ["access-a", "access-b", "access-b2"]

    run(store_dsn, body)


def test_the_wait_after_a_429_holds_for_a_new_login_and_for_a_read_after_a_limit(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        second = add(hub, "b")
        await synced(env)
        usage.answers["access-b"] = [httpx.Response(429, headers={"retry-after": "1200"})]
        await found.tick(STATE, NOW)
        add(hub, "b2", version=2, record_id=second)
        await synced(env)
        assert not found.hasten(second, NOW + 1199)
        await found.tick(STATE, NOW + 1199)
        assert usage.asked == ["access-b"]
        await found.tick(STATE, NOW + 1200)
        assert usage.asked == ["access-b", "access-b2"]
        assert found.hasten(second, NOW + 1201)
        await found.tick(STATE, NOW + 1201)
        assert len(usage.asked) == 3
        assert not found.hasten("another", NOW)

    run(store_dsn, body)


def test_the_wait_after_a_429_counts_from_the_answer_and_not_from_the_start_of_the_round(store_dsn: str) -> None:
    """A slow record before it: the wait of the second record starts when its own answer arrives."""

    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        second = add(hub, "b")
        await synced(env)
        at = iter([100.0, 145.0])  # the start of the round, the arrival of the `429` 45 s later
        found.clock = lambda: next(at, 0.0)
        usage.answers["access-b"] = [httpx.Response(429, headers={"retry-after": "1200"})]
        await found.tick(STATE, NOW)
        assert found.records[second].limited_until == NOW + 45 + 1200
        found.clock = lambda: 0.0
        await found.tick(STATE, NOW + 1244)
        assert usage.asked == ["access-b"]
        await found.tick(STATE, NOW + 1245)
        assert usage.asked == ["access-b", "access-b"]

    run(store_dsn, body)


@pytest.mark.parametrize(
    "failure",
    [
        lambda: httpx.Response(503),
        lambda: httpx.Response(200, content=b"not json"),
        lambda: httpx.Response(200, json={}),
        lambda: httpx.ConnectError("no route"),
    ],
    ids=["status", "json", "no-windows", "transport"],
)
def test_the_first_reading_is_tried_again_soon_after_a_passing_failure(
    store_dsn: str, failure: Callable[[], httpx.Response | Exception]
) -> None:
    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        second = add(hub, "b")
        await synced(env)
        usage.answers["access-b"] = [failure() for _ in range(len(EARLY_RETRY_S) + 2)]
        at = NOW
        await found.tick(STATE, at)
        for tried, after in enumerate(EARLY_RETRY_S, start=1):
            await found.tick(STATE, at + after - 1)
            assert len(usage.asked) == tried
            at += after
            await found.tick(STATE, at)
            assert len(usage.asked) == tried + 1
        assert f"program_early_read_failed owner={ORG_A} tries={len(EARLY_RETRY_S) + 1} id={second}" in env.log()
        # used up: the record waits for its round, and a failure there is no early one
        await found.tick(STATE, at + POLL_S - 1)
        assert len(usage.asked) == 1 + len(EARLY_RETRY_S)
        await found.tick(STATE, at + POLL_S)
        assert found.records[second].next_at == at + 2 * POLL_S
        assert await quota_items(env) == []
        await found.tick(STATE, at + 2 * POLL_S)
        assert [item["subscription_id"] for item in await quota_items(env)] == [second]

    run(store_dsn, body)


def test_a_refused_login_is_read_in_every_round_like_the_others(store_dsn: str) -> None:
    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        second, third = add(hub, "b"), add(hub, "c")
        await synced(env)
        usage.answers["access-b"] = [httpx.Response(401), httpx.Response(403, json={"error": {}}), httpx.Response(401)]
        for turn in range(4):
            await found.tick(STATE, NOW + turn * POLL_S)
            await found.tick(STATE, NOW + turn * POLL_S + 30)
        assert sorted(usage.asked) == 4 * ["access-b"] + 4 * ["access-c"]
        items = await quota_items(env)
        assert ["windows" in item for item in items if item["subscription_id"] == second] == [False, False, False, True]
        assert ["windows" in item for item in items if item["subscription_id"] == third] == 4 * [True]

    run(store_dsn, body)


def test_one_record_that_does_not_open_or_fails_stops_no_other(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        closed, broken, third = sorted([add(hub, "b"), add(hub, "c"), add(hub, "d")])
        await synced(env)
        blocked = {closed}
        opened, poll = subscriptions.opened, found.poll

        def opens(context: Any, item: subscriptions.Subscription) -> Any:
            if item.id in blocked:
                raise cache.CredentialUnavailable("key_missing")
            return opened(context, item)

        async def polls(item: subscriptions.Subscription, *rest: Any) -> None:
            if item.id == broken:
                raise RuntimeError
            await poll(item, *rest)

        monkeypatch.setattr(subscriptions, "opened", opens)
        monkeypatch.setattr(found, "poll", polls)
        await found.tick(STATE, NOW)
        assert [item["subscription_id"] for item in await quota_items(env)] == [third]
        await found.tick(STATE, NOW + 30)
        line = f"program_credential_unusable owner={ORG_A} reason=key_missing id={closed}"
        assert env.log().count(line) == 1  # once per version
        assert f"program_poll_failed owner={ORG_A} error=RuntimeError id={broken}" in env.log()
        blocked.clear()  # its key arrived: read at the next tick, not after the interval
        await found.tick(STATE, NOW + 60)
        assert [item["subscription_id"] for item in await quota_items(env)] == [third, closed]

    run(store_dsn, body)


def test_an_owner_whose_records_cannot_be_read_keeps_its_schedule(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        second = add(hub, "b")
        await synced(env)
        await found.tick(STATE, NOW)

        async def broken(*_args: Any) -> Any:
            raise RuntimeError

        with monkeypatch.context() as patched:
            patched.setattr(subscriptions, "cached_of", broken)
            await found.tick(STATE, NOW + 30)
        assert f"program_poll_failed owner={ORG_A} error=RuntimeError" in env.log()
        assert set(found.records) == {second}
        await found.tick(desired(ALICE, api=program_quota.RECORDS_API), NOW + 60)
        assert found.records == {}  # the owner is another device's now

    run(store_dsn, body)


def test_a_version_that_opened_before_and_no_longer_opens_hands_nothing_over(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record whose key is missing for a while says nothing about its login, so it withdraws no need."""

    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        record = add(hub, "a")
        await synced(env)
        handed: list[int | None] = []

        async def settle(_item: subscriptions.Subscription, _now: float, refusal: int | None) -> Outcome:
            handed.append(refusal)
            return Outcome.SETTLED

        def missing(*_args: Any) -> Any:
            raise cache.CredentialUnavailable("key_missing")

        found.settle = settle
        await found.tick(STATE, NOW)
        assert handed == [None]
        with monkeypatch.context() as patched:
            patched.setattr(subscriptions, "opened", missing)
            await found.tick(STATE, NOW + POLL_S)
        assert f"program_credential_unusable owner={ORG_A} reason=key_missing id={record}" in env.log()
        assert (handed, usage.asked) == ([None], ["access-a"])
        await found.tick(STATE, NOW + 2 * POLL_S)
        assert (handed, usage.asked) == ([None, None], ["access-a", "access-a"])

    run(store_dsn, body)


def test_every_settled_reading_is_handed_to_the_renewal_of_its_login(store_dsn: str) -> None:
    """What a login needs follows from its settled readings (`ProgramQuotaPoller.settle`): windows, a refusal and a
    login that cannot be read; not a failed read. A login the renewal renewed instead is read again at the next tick,
    and nothing is reported of the refusal."""

    async def body(env: Env, hub: SubscriptionHub, usage: Usage, found: program_quota.ProgramQuotaPoller) -> None:
        read, refused, failed = add(hub, "read", primary=True), add(hub, "refused"), add(hub, "failed")
        without = {name: value for name, value in login().items() if name != "token"}
        empty = hub.add(without, owner=ORG_A, kind=KIND)
        usage.answers["access-refused"] = [httpx.Response(401, json={"error": {}}) for _ in range(2)]
        usage.answers["access-failed"] = [httpx.Response(500)]
        handed: dict[str, list[int | None]] = {}

        async def settle(item: subscriptions.Subscription, now: float, refusal: int | None) -> Outcome:
            handed.setdefault(item.id, []).append(refusal)
            again = refusal is not None and len(handed[item.id]) == 1  # renewed the first time
            return Outcome.RENEWED if again else Outcome.SETTLED

        found.settle = settle
        await synced(env)
        await found.tick(STATE, NOW)
        assert handed == {read: [None], refused: [401], empty: [None]}
        assert [item["subscription_id"] for item in await quota_items(env)] == [read]
        await found.tick(STATE, NOW + 1)
        assert handed == {read: [None], refused: [401, 401], empty: [None]}
        [_read, item] = await quota_items(env)
        assert (item["subscription_id"], item["unavailable"], "need" in item) == (refused, True, False)
        assert failed in found.records

    run(store_dsn, body)
