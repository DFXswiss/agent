"""U-HUB-centralbuilds (ADR-538 section 4c points 1 and 9): the inputs of the build loop from the stored records
(`agent_hub.centralbuilds.seams`) with a real PostgreSQL - the build rules the root signed (`hub.build_rule`) and the
executors' archive channel addresses (`hub.central_channel`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.central import build_rules, channel
from agent_hub.centralbuilds import loop, seams, store
from tests.platform.hub.central.test_build_rules import RULE, RULE_ID, TASK_ID, _store, signed
from tests.platform.hub.central.test_central import root_public
from tests.platform.hub.centralbuilds import test_store as built
from tests.platform.hub.centralbuilds.test_store import CHANNEL, HEAD, ONLINE_SECONDS
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

AT = datetime(2026, 12, 16, 11, 0, tzinfo=UTC)
SESSION_ID = "01a27e33-0000-7000-8000-0000000000f3"
MAIN_SESSION = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
    " created_at) SELECT %s, id, org_id, wg_id, owner_id, NULL, NULL, 0, 'stopped', now() FROM hub.task WHERE id = %s"
)
"""The main session of the rule's fixed task, so a build of it has owners and is placed (`store.with_owners`)."""
executor, runner, records = built.executor, built.runner, built.records  # the fixtures of the build loop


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


def test_the_check_for_kept_builds_runs_two_statements_that_both_read_through_an_index(
    desk: Desk, executor: Actor, records: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`store.unfinished` with no seam replaced: the read of the rules goes once through the primary key of
    `hub.build_rule`, whose order makes the newest version of each rule, and the read of the builds probes
    `central_build_rule` with that rule - no other statement, however many rules there are."""
    assert _store(desk, signed())["result"] == "stored"
    ran: list[tuple[Any, Any]] = []
    execute = psycopg.Connection.execute

    def seen(self: psycopg.Connection[Any], query: Any, params: Any = None, **options: Any) -> Any:
        ran.append((query, params))
        return execute(self, query, params, **options)

    with records(executor) as connection:
        build = built._build_in(loop.JUDGE, executor, rule_id=RULE_ID)
        store.append(connection, build, desk.hub.clock())
        with monkeypatch.context() as patched:
            patched.setattr(psycopg.Connection, "execute", seen)
            assert store.unfinished(connection, ordering=False)
        assert ran == [(build_rules.NEWEST, None), (store.NEWEST, ([RULE_ID],))]
        for setting in ("enable_seqscan", "enable_bitmapscan"):  # the tables of this test are small
            connection.execute(f"SET LOCAL {setting} = off")
        rules, builds = (
            "\n".join(row[0] for row in connection.execute(f"EXPLAIN {query}", params).fetchall())
            for query, params in ran
        )
        assert rules.count("Scan") == rules.count("Index Scan using build_rule_pkey on build_rule") == 1, rules
        assert "Index Scan using central_build_rule on central_build" in builds, builds
        assert "Sort" not in builds, builds


def test_the_orders_carry_the_stored_version_and_the_recorded_channel(
    desk: Desk, executor: Actor, *, runner: Actor, records: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wiring end to end, no seam replaced: a build of version 1 runs at the executor and is placed on a device,
    then the operator stores version 2; both orders carry the stored signed item of version 1, the device's with the
    channel the executor recorded."""
    first = signed()
    second = signed({**RULE, "cpus": 8, "timeout_seconds": 5280}, version=2, created_at="2026-12-16T10:05:00.000Z")
    assert _store(desk, first)["result"] == "stored"
    monkeypatch.setattr(store, "device_for", lambda connection, rule, now, seconds, placed, **_: runner.id)
    kinds = (("registry_token", str(RULE["registry"])), ("github_app", str(RULE["app"])))
    with records(executor, *kinds) as connection:
        connection.execute("SET TIME ZONE 'UTC'")  # as every session of the hub (`agent_hub.db.pool.SESSION`)
        me, now = UUID(executor.id), desk.hub.clock()
        connection.execute(MAIN_SESSION, (SESSION_ID, TASK_ID))
        channel.record(connection, me, CHANNEL, AT)
        store.decide(connection, root_public(), {RULE_ID: store.Read(HEAD)}, now, ONLINE_SECONDS)
        [build] = [order["build_id"] for order in store.executor_orders(connection, me)]
        store.step_report(connection, me, build, step="judge", outcome="build", reason=None, now=now)
        store.step_report(connection, me, build, step="fetch", outcome="fetched", reason=None, now=now)
        store.decide(connection, root_public(), {}, now, ONLINE_SECONDS)  # placed on the runner device
        assert build_rules.store(connection, root_public(), second, AT)["result"] == "stored"  # in this transaction
        assert seams.rules(connection) == [second]
        [order] = store.executor_orders(connection, me)
        assert (order["build_id"], order["state"], order["device"]) == (build, loop.BUILDING, runner.id)
        assert order["rule"] == first  # the stored signed item of version 1, read through the seam
        [placed] = store.device_orders(connection, UUID(runner.id))
        assert placed["build_id"] == build
        assert (placed["executor"], placed["channel"]) == (executor.id, CHANNEL)  # the channel the executor recorded
        assert (placed["task_id"], placed["cpus"], placed["timeout_seconds"]) == (TASK_ID, 4, 3600)  # version 1
        assert placed["session_id"] == SESSION_ID  # the fixed task's main session bears the build's VM


def test_a_device_state_reads_each_executors_channel_once_and_older_versions_in_one_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`store.device_orders` without a database, for the one-read property only (the wiring itself:
    `test_the_orders_carry_the_stored_version_and_the_recorded_channel`): three builds placed on the device by one
    executor, one of them of a version the hub no longer holds, which is left out."""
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
    owned = {"org_id": TASK_ID, "wg_id": TASK_ID, "session_id": SESSION_ID}
    monkeypatch.setattr(store, "owners", lambda connection, tasks: dict.fromkeys(tasks, owned))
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
