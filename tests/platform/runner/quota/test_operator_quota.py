"""U-RUN-quota (KOR-50, ADR-081 section 6; KONZEPT E-71, ADR-818 sections 6 and 10): the quotas of the operator's
subscriptions are measured and reported - every token file read every 900 s (a renewed file at once), the snapshot
`operator_quota` sent on change, at most every minute, only to a hub with `model_fallback.api`; never a token. A
reading marks nothing on this device and feeds no choice: no file is used up, blocked or deferred here, no row of
`runner.access_limit` is written and no item carries a limit - the hub derives the state from the windows."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from agent_runner.credentials import cache
from agent_runner.model import limits, operator, orders
from agent_runner.quota import further, tasks
from agent_runner.quota import operator as operator_quota
from agent_runner.quota.subscription import SubscriptionPoller
from agent_runner.sync.outbox import open_item

from ..model.fallback_kit import T0, FKit, fallback_kit, state, usage_document
from ..model.kit import ALICE, TOKEN, model_env
from ..model.test_operator import MARKER, pool_dir, put, token
from ..quota.double import USAGE_PATH, Answer

API = state()
Body = Callable[[FKit], Awaitable[None]]


def run(dsn: str, tmp_path: Path | None, body: Body, **options: Any) -> None:
    async def main() -> None:
        async with model_env(dsn) as env:
            directory = None if tmp_path is None else pool_dir(tmp_path)
            async with fallback_kit(env, directory, **options) as found:
                await body(found)

    asyncio.run(main())


async def items(found: FKit, kind: str) -> list[dict[str, Any]]:
    rows = await found.env.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
    key = found.env.sync.storage_key
    return [open_item(key, seq, item, bytes(blob)) for seq, item, blob in rows if item == kind]


def reads(found: FKit) -> int:
    return sum(1 for path, _headers in found.quotas.requests if path == USAGE_PATH)


def test_every_file_is_polled_and_its_reading_is_kept_but_nothing_is_marked(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        directory = found.pool.directory
        assert directory is not None
        put(directory, "bad", token(9), mode=0o644)  # ignored: never read
        found.quotas.documents[token(1)] = usage_document(five=100.0)
        found.quotas.documents[token(2)] = Answer(500, b"{}")
        poller = operator_quota.OperatorPoller(context=found.context)
        await poller.tick(T0)
        assert reads(found) == 2
        # the full window is a reading for the report; this device marks nothing with it
        kept = limits.limits_for(found.context).readings
        assert sorted(kept) == [limits.operator_key("a")]  # the endpoint did not answer for `b`
        assert kept[limits.operator_key("a")].readable
        assert await found.limits() == 0
        assert found.pool.state("a") == operator.USABLE
        assert not hasattr(found.pool, "quota")
        await poller.tick(T0 + 60)  # not due
        assert reads(found) == 2
        put(directory, "a", token(1))  # renewed: read again at once
        found.quotas.documents[token(1)] = usage_document(five=20.0)
        await poller.tick(T0 + 120)
        assert reads(found) == 3
        assert await found.limits() == 0
        (directory / "b.token").unlink()
        await poller.tick(T0 + operator_quota.POLL_S)
        assert sorted(poller.next_at) == ["a"]

    run(store_dsn, tmp_path, body, own=False)


def test_measuring_does_not_depend_on_what_the_hub_orders(store_dsn: str, tmp_path: Path) -> None:
    """ADR-818 section 5: towards a hub that decides the model access the pool opens only the further subscriptions
    an access order names and those its live sessions are bound to. Measuring is reporting, not choice: every token
    file is still read and reported while no session is ordered onto anything, and the readings of the further
    subscriptions never came from the pool - the measuring device reads those records itself (`quota.further`)."""

    async def body(found: FKit) -> None:
        listed = [{"subscription_id": "01930060-0000-7000-8000-000000000060", "owner_id": ALICE, "orgs": []}]
        decides = {**API, "subscriptions": {"api": 6, "shared": listed, "duplicates": []}}
        found.set_desired(decides)
        assert orders.obeys(decides)
        await operator.refresh_shared(found.context, found.pool)
        assert found.pool.shared == {}  # listed, but ordered for nobody: its record is not opened
        poller = operator_quota.OperatorPoller(context=found.context)
        await poller.tick(T0)
        assert reads(found) == 2
        assert sorted(poller.next_at) == ["a", "b"]
        assert await operator_quota.report(found.context, decides, T0)
        (item,) = await items(found, "operator_quota")
        assert [(entry["name"], entry["readable"]) for entry in item["subscriptions"]] == [("a", True), ("b", True)]
        # the measurement of the further subscriptions does not go through the pool at all
        assert not hasattr(further, "operator")

    run(store_dsn, tmp_path, body, own=False)


def test_without_a_pool_nothing_is_polled_or_reported(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        await operator_quota.OperatorPoller(context=found.context).tick(T0)
        assert reads(found) == 0
        assert operator_quota.snapshot(found.context) is None
        assert not await operator_quota.report(found.context, API, T0)

    run(store_dsn, None, body)


def test_the_snapshot_is_sent_on_change_at_most_every_minute(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        context = found.context
        found.pool.scan()
        assert not await operator_quota.report(context, state(api=False), T0)  # an older hub
        assert await operator_quota.report(context, API, T0)
        assert not await operator_quota.report(context, API, T0 + 120)  # unchanged
        await operator_quota.OperatorPoller(context=context).tick(T0)
        assert not await operator_quota.report(context, API, T0 + 30)  # changed, but within the minute
        # `a` is full by its reading: the snapshot says so with its windows, and with nothing else
        found.quotas.documents[token(1)] = usage_document(five=100.0)
        await operator_quota.OperatorPoller(context=context).tick(T0 + 40)
        directory = found.pool.directory
        assert directory is not None
        put(directory, "b", "no token")
        found.pool.scan()
        assert await operator_quota.report(context, API, T0 + 60)
        first, second = await items(found, "operator_quota")
        assert first["subscriptions"][0] == {
            "name": "a",
            "state": "usable",
            "readable": False,
            "windows": [],
            "limited_at": None,
            "until": None,
            "fetched_at": None,
        }
        a, b = second["subscriptions"]
        # this device keeps no limit: a file is `usable` or `ignored`, `limited_at` and `until` are always null
        assert (a["state"], a["readable"], a["until"], a["limited_at"]) == ("usable", True, None, None)
        assert a["fetched_at"] == "2026-11-18T11:07:20.000Z"
        assert [window["used_percent"] for window in a["windows"]] == [100.0, 5.0]
        assert (b["state"], b["until"], b["limited_at"]) == ("ignored", None, None)
        assert second["at"] == "2026-11-18T11:07:40.000Z"
        assert MARKER not in repr(second)
        await found.env.sync.pusher.drain()  # the contract-checking hub takes both items

    run(store_dsn, tmp_path, body, own=False)


def test_a_device_that_is_not_enrolled_reports_nothing(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        identity = found.context.identity
        sync = found.context.sync_runtime
        del found.context.sync_runtime
        found.context.identity = None
        try:
            assert not await operator_quota.report(found.context, API, T0)
        finally:
            found.context.identity = identity
            found.context.sync_runtime = sync

    run(store_dsn, tmp_path, body, own=False)


def test_the_owners_quota_items_carry_the_windows_and_no_limit(store_dsn: str) -> None:
    async def body(found: FKit) -> None:
        await cache.fetch(found.context, ALICE, "claude_subscription")
        polls = SubscriptionPoller(context=found.context, url=found.quotas.url + USAGE_PATH)
        found.quotas.documents[TOKEN] = usage_document(five=100.0)
        await polls.tick({**API, "quota_poll_owners": [ALICE]}, T0)
        [item] = await items(found, "quota")
        # the full window goes to the hub as it was read; the hub derives the state and keeps the limit
        assert "limited" not in item
        assert [window["used_percent"] for window in item["windows"]] == [100.0, 5.0]
        assert await found.limits() == 0
        assert limits.limits_for(found.context).readings == {}  # only the token files' readings are kept here
        # a refusal of the token is reported as such, again without a limit
        found.quotas.documents[TOKEN] = Answer(401, b"{}")
        await polls.tick({"quota_poll_owners": [ALICE]}, T0 + 900)
        last = (await items(found, "quota"))[-1]
        assert (last["unavailable"], "limited" in last) == (True, False)
        assert await found.limits() == 0
        await found.env.sync.pusher.drain()

    run(store_dsn, None, body)


def test_the_quota_task_polls_the_operator_files_too(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        found.context.config.openrouter_key_file = None
        polls = SubscriptionPoller(context=found.context, url=found.quotas.url + USAGE_PATH)
        await tasks.tick(found.context, polls, lambda: T0)
        await tasks.tick(found.context, polls, lambda: T0 + 30)
        assert reads(found) == 2  # the two files, once
        assert len(await items(found, "operator_quota")) == 1

    run(store_dsn, tmp_path, body, own=False)
