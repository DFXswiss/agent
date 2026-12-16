"""U-HUB-centralbuilds (ADR-538 section 4c points 1 and 9): the inputs of the build loop from the stored records
(`agent_hub.centralbuilds.seams`) with a real PostgreSQL - the build rules the root signed (`hub.build_rule`) and the
executors' archive channel addresses (`hub.central_channel`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.central import channel
from agent_hub.centralbuilds import loop, seams, store
from tests.platform.hub.central.test_build_rules import RULE, RULE_ID, _store, signed
from tests.platform.hub.credentials.support import Desk

AT = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)


def test_without_records_the_seams_give_nothing(desk: Desk) -> None:
    executor = desk.fleet.platform_device()[0]
    with desk.hub.pool.connection() as connection:
        assert seams.rules(connection) == []
        assert seams.items(connection, []) == {}
        assert seams.items(connection, [(RULE_ID, 1)]) == {}
        assert seams.channel(connection, UUID(executor.id)) is None
        assert store.to_read(connection) == []


def test_the_rules_the_root_signed_are_read_and_a_removed_one_is_listed_not_read(desk: Desk) -> None:
    first, second = signed(), signed({**RULE, "tag": "beta"}, version=2, created_at="2026-12-16T10:05:00.000Z")
    assert _store(desk, first)["result"] == "stored"
    assert _store(desk, second)["result"] == "stored"
    with desk.hub.pool.connection() as connection:
        assert seams.rules(connection) == [second]  # the newest version of every rule, as its signed item
        wanted = [(RULE_ID, 1), (RULE_ID, 1), (RULE_ID, 3)]  # a version the rule replaced since, twice, and none
        assert seams.items(connection, wanted) == {(RULE_ID, 1): first}
        assert [view.id for view in store.to_read(connection)] == [RULE_ID]
    removal = signed(None, version=3, created_at="2026-12-16T10:10:00.000Z")
    assert _store(desk, removal)["result"] == "stored"
    with desk.hub.pool.connection() as connection:
        assert seams.rules(connection) == [removal]  # removed ones included: a running build ends as it runs
        assert store.to_read(connection) == []  # no head of a removed rule is read


def test_a_device_state_reads_each_executors_channel_once_and_older_versions_in_one_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`store.device_orders` without a database: three builds placed on the device by one executor, one of them of a
    version the hub no longer holds, which is left out."""
    executor, device = "01a27e33-0000-7000-8000-0000000000f1", "01a27e33-0000-7000-8000-0000000000f2"
    ids = [f"01a27e33-0000-7000-8000-0000000000a{number}" for number in range(3)]
    views = {rule_id: store.RuleView({**signed(), "id": rule_id, "version": 2}) for rule_id in ids}
    builds = {
        rule_id: loop.Build(f"b{number}", rule_id, 2 if number == 0 else 1, "l", "i", "a" * 40, loop.BUILDING)
        for number, rule_id in enumerate(ids)
    }
    builds = {key: replace(build, executor=executor, device=device) for key, build in builds.items()}
    asked: list[Any] = []

    def items(connection: Any, wanted: Any) -> dict[tuple[str, int], dict[str, Any]]:
        asked.append(list(wanted))
        return {(ids[1], 1): signed()}

    def channel_of(connection: Any, found: UUID) -> str:
        asked.append(str(found))
        return "https://e.test"

    monkeypatch.setattr(store, "views", lambda connection: views)
    monkeypatch.setattr(store, "newest", lambda connection, rules: builds)
    monkeypatch.setattr(seams, "items", items)
    monkeypatch.setattr(seams, "channel", channel_of)
    orders = store.device_orders(cast(Any, None), UUID(device))
    assert [order["build_id"] for order in orders] == ["b0", "b1"]  # b2's version is not held
    assert {order["channel"] for order in orders} == {"https://e.test"}
    assert asked == [[(ids[1], 1), (ids[2], 1)], executor]  # one read of the older versions, one of the channel


def test_the_channel_is_the_newest_address_the_executor_reported(desk: Desk) -> None:
    executor, other = desk.fleet.platform_device()[0], desk.fleet.platform_device()[0]
    with desk.hub.pool.connection() as connection, connection.transaction():
        channel.record(connection, UUID(executor.id), "https://executor.test:8443", AT)
        channel.record(connection, UUID(executor.id), "https://executor.test:9443", AT)
    with desk.hub.pool.connection() as connection:
        assert seams.channel(connection, UUID(executor.id)) == "https://executor.test:9443"
        assert seams.channel(connection, UUID(other.id)) is None
