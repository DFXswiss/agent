"""U-HUB-usage (ADR-788): one rule decides which subscriptions of other owners the list `GET /v1/me/subscriptions`
`shared` shows - every one, never cut (section 2 l) - and which the hub releases to the placement (`GET
/v1/device/state` `subscriptions.shared`, the model picker `GET /v1/orgs/{org}/models`) -
`agent_hub.subscriptions.shared.released_in`.

For every difference the two had before (ADR-788 section 2) one subscription is neither listed nor placed, and a still
released one is both: for a session of the organization the set the device state releases equals the set its members
see listed through it."""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.log.platform import PlatformState
from agent_hub.models.choice import shared_with
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import accounts, shared, store
from tests.platform.hub.orgs.support import Actor, PlatformLog, insert_platform_entries, new_id
from tests.platform.hub.usage.support import Meter
from tests.platform.hub.usage.test_subscription_usage import _record, _use


def _platform(meter: Meter, *, operator: Actor, granted: bool) -> PlatformState | None:
    """The verified platform log: `operator` holds the platform role, the scene's organization is granted the
    operator's subscriptions (or not); answers the hub's verified state."""
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    log.add("role_grant", subject=operator.id, role="operator")
    log.add("org_operator_subscriptions", org=meter.desk.org, granted=granted)
    insert_platform_entries(meter.hub.pool, log.entries, meter.hub.clock())
    with meter.hub.pool.connection() as connection:
        return platform_state(connection, meter.hub.config.platform_root_key)


def _second_org(meter: Meter, owner: Actor) -> str:
    """Another organization the scene's device is assigned in and `owner` is an active member of with write access to
    its workgroup: the device is eligible for the owner's `CK` through it (`credentials.eligibility`)."""
    org, wg, device = new_id(), new_id(), meter.desk.scene.device
    meter.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'h')",
        org,
        wg,
        owner.id,
        meter.hub.clock(),
    )
    meter.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    member = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"
    meter.execute(member, org, device.id, "device", "device")
    meter.execute(member, org, owner.id, "user", "member")
    meter.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device.id)
    meter.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, owner.id
    )
    return org


def _left(meter: Meter, owner: Actor) -> None:
    """`owner` was an active member of the scene's organization and left it."""
    meter.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, removed_seq)"
        " VALUES (%s, %s, 'user', 'member', 0, 1)",
        meter.desk.org,
        owner.id,
    )


def _listed(actor: Actor) -> set[str]:
    response = actor.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return {row["id"] for row in response.json()["shared"]}


def _released(meter: Meter, orgs: list[str], platform: PlatformState | None) -> dict[str, list[str]]:
    """What the scene's device is told for `orgs` (record -> the organizations it is released for)."""
    with meter.hub.pool.connection() as connection:
        rows = store.shared_for(connection, UUID(meter.desk.scene.device.id), orgs, platform)
    return {row["subscription_id"]: row["orgs"] for row in rows}


def _placed(meter: Meter, orgs: list[str], platform: PlatformState | None, org: str) -> set[str]:
    """The subscriptions a session of `org` may be placed on: the rows that name `org`."""
    return {record for record, named in _released(meter, orgs, platform).items() if org in named}


def _other_kind(meter: Meter, owner: Actor, org: str) -> str:
    """A further record of another kind (a GitHub identity: not primary, as a further subscription) with a use mirror -
    no endpoint writes one; only the rule's kind check leaves it out."""
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'github', 1, 1, 'h', %s, %s, %s, %s, false)",
        record,
        owner.id,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
    )
    _use(meter, record, owner, orgs=[org])
    return record


def test_the_set_placed_equals_the_set_listed_for_every_difference(meter: Meter) -> None:
    writer, reader, admin, stranger = meter.scene.writer, meter.scene.reader, meter.scene.admin, meter.scene.stranger
    org = meter.desk.org
    second = _second_org(meter, stranger)
    _left(meter, stranger)
    # still released: shared with the organization by an active member, the operator's pool by the operator
    named = _record(meter, reader, primary=False)
    _use(meter, named, reader, orgs=[org])
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    # (a) its owner left the organization its use names; the device still holds the owner's key through another one
    left = _record(meter, stranger, primary=False)
    _use(meter, left, stranger, orgs=[org])
    # (b) released for the other organization only, while its use names both
    elsewhere = _record(meter, stranger, primary=False)
    _use(meter, elsewhere, stranger, orgs=[org, second])
    # (c) the pool flag of somebody who is no operator
    not_operator = _record(meter, reader, primary=False)
    _use(meter, not_operator, reader, pool=True)
    # (d) another kind and a primary record with a use mirror; a record "measure only"
    other_kind = _other_kind(meter, reader, org)
    primary = _record(meter, reader, primary=True)
    _use(meter, primary, reader, orgs=[org])
    _record(meter, reader, primary=False)
    platform = _platform(meter, operator=admin, granted=True)

    listed = _listed(writer)
    placed = _placed(meter, [org, second], platform, org)
    assert listed == placed == {named, pooled}
    # the model picker of the organization counts the same ones
    with meter.hub.pool.connection() as connection:
        assert len(shared_with(connection, UUID(org), platform, meter.hub.clock())) == len(placed)
    # (b) the other organization keeps its own release; the device is told for which organization each row counts
    assert _released(meter, [org, second], platform) == {named: [org], pooled: [org], elsewhere: [second]}
    for record in (left, not_operator, other_kind, primary):
        assert record not in _released(meter, [org, second], platform)
    # a device of an organization is never told the operator's pool: where, not whether (ADR-788 section 2 g)
    assert _placed(meter, [org, second], None, org) == {named}
    # the owner withdraws the release: neither any more; it shares it again: both
    with meter.hub.pool.connection() as connection:
        store.set_use(connection, UUID(named), UUID(reader.id), pool=False, orgs=[], now=meter.hub.clock())
    assert _listed(writer) == _placed(meter, [org], platform, org) == {pooled}
    with meter.hub.pool.connection() as connection:
        store.set_use(connection, UUID(named), UUID(reader.id), pool=False, orgs=[org], now=meter.hub.clock())
    assert _listed(writer) == _placed(meter, [org], platform, org) == {named, pooled}
    # the owner leaves the organization: neither (ADR-754's known limit, resolved)
    meter.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE principal_id = %s AND org_id = %s", reader.id, org
    )
    assert _listed(writer) == _placed(meter, [org], platform, org) == {pooled}


def test_more_than_a_hundred_are_all_listed_and_all_placeable(meter: Meter) -> None:
    """ADR-788 section 2 l (the owner's decision of 2026-12-08): the list is never cut - more than the former bound of
    100 are all listed, newest change first, and all of them are released to the placement; the summary counts them
    all as well."""
    writer, reader, admin, org = meter.scene.writer, meter.scene.reader, meter.scene.admin, meter.desk.org
    records = []
    for index in range(130):
        record = _record(meter, reader if index % 2 else admin, primary=False)
        _use(meter, record, reader if index % 2 else admin, orgs=[org])
        meter.execute(
            "UPDATE hub.credential SET updated_at = %s WHERE id = %s",
            meter.hub.clock() + timedelta(seconds=index),
            record,
        )
        records.append(record)
    answer = writer.browser.get("/v1/me/subscriptions").json()
    assert "shared_truncated" not in answer
    assert [row["id"] for row in answer["shared"]] == records[::-1]
    assert _listed(writer) == _placed(meter, [org], None, org) == set(records)
    summary = writer.browser.get("/v1/me/subscriptions/summary").json()
    counted = {item["key"] for item in summary["general"]["subscriptions"] if item["source"] == "shared"}
    assert counted == set(records)


def test_above_one_answer_the_hub_logs_and_still_lists_every_one(
    meter: Meter, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-788 consequences: more subscriptions of other owners than one answer carries within 8 MiB
    (`shared.SHARED_ANSWER`, here lowered to 2) are still all listed and counted; the hub logs the caller."""
    writer, reader, org = meter.scene.writer, meter.scene.reader, meter.desk.org
    records = {_record(meter, reader, primary=False) for _ in range(3)}
    for record in records:
        _use(meter, record, reader, orgs=[org])
    monkeypatch.setattr(shared, "SHARED_ANSWER", 2)
    with caplog.at_level(logging.WARNING, logger="agent_hub.subscriptions"):
        assert _listed(writer) == records
    assert f"subscriptions_shared_over_answer user={writer.id} count=3 bound=2" in caplog.text
    caplog.clear()
    monkeypatch.setattr(shared, "SHARED_ANSWER", 3)
    with caplog.at_level(logging.WARNING, logger="agent_hub.subscriptions"):
        assert _listed(writer) == records
    assert "subscriptions_shared_over_answer" not in caplog.text


def test_a_device_that_loses_the_owners_key_gets_no_row(meter: Meter) -> None:
    """ADR-788 section 2 h: the device's key eligibility decides which device carries a released subscription. The
    owner loses write access to the device's workgroups: the list still shows the subscription, but this device's row
    is gone - for its sessions the release has ended on this device (section 4)."""
    writer, reader, org = meter.scene.writer, meter.scene.reader, meter.desk.org
    named = _record(meter, reader, primary=False)
    _use(meter, named, reader, orgs=[org])
    assert _listed(writer) == _placed(meter, [org], None, org) == {named}
    meter.execute("UPDATE hub.wg_access SET revoked_seq = granted_seq + 1000 WHERE user_id = %s", reader.id)
    assert _listed(writer) == {named}
    assert _released(meter, [org], None) == {}


def test_an_organization_the_log_does_not_grant_gets_no_pool(meter: Meter) -> None:
    writer, admin, org = meter.scene.writer, meter.scene.admin, meter.desk.org
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    platform = _platform(meter, operator=admin, granted=False)
    assert _listed(writer) == _placed(meter, [org], platform, org) == set()
    with meter.hub.pool.connection() as connection:
        assert shared_with(connection, UUID(org), platform, meter.hub.clock()) == []
        assert shared.released_in(connection, [], platform) == []


def test_a_platform_device_is_told_the_pool_by_the_rule(meter: Meter) -> None:
    """`GET /v1/device/state` of a platform device: the operator's pool by the verified platform log, each row with the
    organizations of the device it is released for."""
    writer, admin, org, device = meter.scene.writer, meter.scene.admin, meter.desk.org, meter.desk.scene.device
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True)
    _platform(meter, operator=admin, granted=True)
    told = meter.state(device)["subscriptions"]
    assert (told["api"], told["shared"]) == (8, [])  # a device of an organization: no pool (8: multi_agent on)
    meter.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", device.id)
    told = meter.state(device)["subscriptions"]
    assert told["shared"] == [{"subscription_id": pooled, "owner_id": admin.id, "orgs": [org]}]
    assert _listed(writer) == {pooled}


def _account(meter: Meter, owner: Actor, record: str | None, ref: str) -> None:
    with meter.hub.pool.connection() as connection:
        if record is None:
            accounts.uploaded(connection, UUID(owner.id), ref, meter.hub.clock())
        else:
            accounts.measured(connection, UUID(owner.id), UUID(record), ref, meter.hub.clock())


def _duplicates(meter: Meter) -> list[UUID]:
    with meter.hub.pool.connection() as connection:
        return accounts.duplicate_owners(connection)


def test_a_subscription_no_session_may_use_makes_no_duplicate(meter: Meter) -> None:
    """ADR-788 section 2 f (ADR-081 section 8): the own subscription of a member is a duplicate only of an
    organization's subscription the rule releases for one of the member's organizations."""
    writer, reader, stranger, org = meter.scene.writer, meter.scene.reader, meter.scene.stranger, meter.desk.org
    ref = "a" * 64
    _record(meter, writer, primary=True)
    _account(meter, writer, None, ref)
    _left(meter, stranger)
    gone = _record(meter, stranger, primary=False)
    _use(meter, gone, stranger, orgs=[org])
    _account(meter, stranger, gone, ref)
    assert UUID(writer.id) not in _duplicates(meter)  # its owner left the organization: never placed, no duplicate
    with meter.hub.pool.connection() as connection:
        assert not accounts.org_holds(connection, UUID(writer.id), ref)
    released = _record(meter, reader, primary=False)
    meter.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, false, %s, %s)",
        released,
        reader.id,
        Jsonb([org]),
        meter.hub.clock(),
    )
    _account(meter, reader, released, ref)
    assert UUID(writer.id) in _duplicates(meter)
    with meter.hub.pool.connection() as connection:
        assert accounts.org_holds(connection, UUID(writer.id), ref)


FORMER = (
    "SELECT c.id, c.owner_id, u.pool, ARRAY(SELECT o.value FROM jsonb_array_elements_text(u.orgs) o(value)"
    " WHERE o.value = ANY(%(orgs)s::text[]) AND "
    + shared.OWNER_IN_ORG.format(owner="c.owner_id", org="o.value")
    + ") FROM hub.subscription_use u"
    " JOIN hub.credential c ON c.id = u.credential_id AND c.kind = 'claude_subscription' AND NOT c.is_primary"
    " WHERE u.orgs ?| %(orgs)s::text[] OR (u.pool AND %(pooled)s)"
    " ORDER BY c.updated_at DESC, c.id DESC"
)
"""The statement of the rule before it walked the asked organizations (`shared.RELEASED`): the reference its answer
is compared with."""


def test_the_release_statement_answers_as_the_former_one(meter: Meter) -> None:
    """`shared.RELEASED` walks the asked organizations instead of each record's use (below the JIT thresholds): the
    same rows in the same order, and per row the same organizations, for every case the rule tells apart - named by
    one or several asked organizations, by an organization not asked, by an organization its owner left, the pool, an
    organization the record itself owns (ADR-1892), another kind and a primary record."""
    reader, admin, stranger, org = meter.scene.reader, meter.scene.admin, meter.scene.stranger, meter.desk.org
    second = _second_org(meter, stranger)
    _left(meter, stranger)
    other = new_id()
    named = _record(meter, reader, primary=False)
    _use(meter, named, reader, orgs=[org, other])
    both = _record(meter, stranger, primary=False)
    _use(meter, both, stranger, orgs=[second, org])
    pooled = _record(meter, admin, primary=False)
    _use(meter, pooled, admin, pool=True, orgs=[org])
    _use(meter, _record(meter, reader, primary=True), reader, orgs=[org])
    _other_kind(meter, reader, org)
    owned = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " owner_kind, created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, %s, 'org', %s,"
        " false)",
        owned,
        org,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
    )
    _use(meter, owned, admin, orgs=[org])
    for index, record in enumerate((named, both, pooled, owned)):
        meter.execute(
            "UPDATE hub.credential SET updated_at = %s WHERE id = %s",
            meter.hub.clock() + timedelta(seconds=index),
            record,
        )
    with meter.hub.pool.connection() as connection:
        for asked in ([org], [org, second], [second], [other, org, second], []):
            for pooled_too in (False, True):
                params = {"orgs": sorted(set(asked)), "pooled": pooled_too}

                def rows(statement: str, values: dict[str, Any] = params) -> list[tuple[Any, ...]]:
                    found = connection.execute(statement, values).fetchall()
                    return [(row[0], row[1], row[2], sorted(row[3])) for row in found]

                assert rows(shared.RELEASED) == rows(FORMER), (asked, pooled_too)


def test_the_rule_answers_each_organization_it_is_asked_for() -> None:
    """`Release.orgs`: the named organizations and those of the pool, once each, sorted."""
    first, second = "01930001-0000-7000-8000-000000000001", "01930001-0000-7000-8000-000000000002"
    release = shared.Release(UUID(int=1), UUID(int=2), (second,), (first, second))
    assert release.orgs() == [first, second]
    found: Any = shared.Release(UUID(int=1), UUID(int=2), (), ())
    assert found.orgs() == []
