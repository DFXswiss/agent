"""U-HUB-models (ADR-1892 section 6h): a limit the hub keeps under an owner's key names the record it holds for, so
everything asked of the record finds it - for both programs, a person's record and an organization's - and it is never
another record's. The database keeps the name, also for a limit the previous hub code writes."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials.records import load_identity
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.models import access, limits, occasions, quotas
from agent_hub.scheduler import settings
from agent_hub.subscription_kinds import SUBSCRIPTIONS
from agent_hub.subscriptions import refusals, store
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import LATER, T0, _decide, _further, _limit, _session, _settings

BOTH = pytest.mark.parametrize("kind", [entry.kind for entry in SUBSCRIPTIONS])
OF_ORGS = pytest.mark.parametrize("kind", [kind for kind, family in limits.OWN_FAMILIES.items() if family is not None])
"""The kinds of which an organization holds a primary record (the check `credential_org_check`)."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _stored(keys: Keys, owner: str, kind: str, owner_kind: str = "user") -> str:
    """The record of `kind` an order of `owner` without an ID means."""
    record = str(uuid7())
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s, true)",
        *(record, owner, kind, bytes(28), bytes(64), T0 - timedelta(hours=2), owner_kind, T0 - timedelta(hours=2)),
    )
    return record


def _key(owner: str, kind: str) -> str:
    return limits.own_key(owner, limits.OWN_FAMILIES[kind])


def _kinds(keys: Keys, *asked: str) -> dict[str, list[str]]:
    """The kinds of the limits that hold for each of `asked`, sorted."""
    with keys.hub.pool.connection() as connection:
        found = limits.active(connection, asked, T0)
    return {key: sorted(limit.kind for limit in held) for key, held in found.items()}


def _names(keys: Keys) -> list[tuple[Any, ...]]:
    return keys.rows("SELECT kind, credential_id::text FROM hub.access_limit ORDER BY kind, at")


@BOTH
def test_a_limit_under_an_owners_key_is_found_by_its_record_alone(keys: Keys, kind: str) -> None:
    writer, session = keys.bill.scene.writer.id, _session(keys)
    records = {entry.kind: _stored(keys, writer, entry.kind) for entry in SUBSCRIPTIONS}
    mine, key, further = records[kind], _key(writer, kind), _further(keys, writer, 10, kind=kind)
    _limit(keys, key, "exhausted", session, until=LATER)
    _limit(keys, key, "blocked", session)
    assert _names(keys) == [("blocked", mine), ("exhausted", mine)]
    assert _kinds(keys, *records.values(), key, further) == {
        mine: ["blocked", "exhausted"],
        key: ["blocked", "exhausted"],
    }
    # a limit of the further record is that one's alone, and names no other record beside its key
    _limit(keys, further, "deferred", session, until=LATER, identity="1")
    assert _kinds(keys, further) == {further: ["deferred"]}
    assert ("deferred", None) in _names(keys)


@OF_ORGS
def test_an_organizations_limit_under_its_key_is_its_records(keys: Keys, kind: str) -> None:
    session, record = _session(keys), _stored(keys, keys.org, kind, "org")
    _limit(keys, _key(keys.org, kind), "exhausted", session, until=LATER)
    _limit(keys, record, "blocked", session, identity="1")
    assert _kinds(keys, record) == {record: ["blocked", "exhausted"]}
    _limit(keys, record, "refused_model", session, identity="7", model="m", until=LATER)  # of a version not held
    assert _kinds(keys, record) == {record: ["blocked", "exhausted"]}


@BOTH
def test_a_reading_by_the_id_ends_what_is_kept_under_the_owners_key(keys: Keys, kind: str) -> None:
    writer, session = keys.bill.scene.writer.id, _session(keys)
    record, key = _stored(keys, writer, kind), _key(writer, kind)
    _limit(keys, key, "blocked", session)
    _limit(keys, key, "exhausted", session, until=LATER)
    with keys.hub.pool.connection() as connection:
        assert limits.read(connection, record, T0 - timedelta(hours=1), full=True) == 0  # not made before the reading
        assert limits.read(connection, record, T0, full=False) == 1  # its login works; the streak keeps its time
        assert limits.read(connection, record, T0, full=True) == 1
    assert _kinds(keys, record, key) == {}
    assert keys.rows("SELECT DISTINCT ended_by, ended_at FROM hub.access_limit") == [("reading", T0)]


@BOTH
def test_another_use_and_another_login_never_share_a_limit(keys: Keys, kind: str) -> None:
    """The record an order without an ID meant gets a use of its own: what `limits.carry` keeps goes with it. The next
    record the key means takes over what still stands under the key, until its login ends it (`limits.renewed`)."""
    writer, session = keys.bill.scene.writer.id, _session(keys)
    first, key = _stored(keys, writer, kind), _key(writer, kind)
    _limit(keys, key, "exhausted", session, until=LATER)
    _limit(keys, key, "blocked", session)
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", (first,))
        store.carry(connection, UUID(first), UUID(writer), kind, T0)
    assert _kinds(keys, first) == {first: ["exhausted"]}
    second = _stored(keys, writer, kind)
    assert _kinds(keys, first, second) == {first: ["exhausted"], second: ["blocked", "exhausted"]}
    family = limits.OWN_FAMILIES[kind]
    with keys.hub.pool.connection() as connection, connection.transaction():
        limits.renewed(connection, writer, T0, family)
        limits.renewed_marks(connection, writer, T0, family)
    assert _kinds(keys, first, second, key) == {first: ["exhausted"]}


@BOTH
def test_a_removed_login_leaves_its_ended_limits_and_no_open_one_is_lost(keys: Keys, kind: str) -> None:
    writer, session = keys.bill.scene.writer.id, _session(keys)
    first, key = _stored(keys, writer, kind), _key(writer, kind)
    _limit(keys, key, "blocked", session)
    keys.execute("UPDATE hub.access_limit SET ended_at = %s", T0)
    _limit(keys, key, "exhausted", session, until=LATER)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", first)
    assert _kinds(keys, key) == {key: ["exhausted"]}
    _limit(keys, key, "refused_model", session, model="m", until=LATER)  # a late one, while there is no record
    second = _stored(keys, writer, kind)
    assert _names(keys) == [("blocked", first), ("exhausted", second), ("refused_model", second)]
    assert _kinds(keys, second) == {second: ["exhausted", "refused_model"]}


def test_the_sessions_of_an_order_without_an_id_are_found_by_the_record(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    kind = next(kind for kind, family in limits.OWN_FAMILIES.items() if family is None)
    record = _stored(keys, writer, kind)
    _settings(keys, "subscription")
    session = _session(keys)
    order = _decide(keys, session, T0, applied=True)
    assert order is not None
    assert (order.source, order.key) == ("own", None)
    further = _further(keys, writer, 10)
    with keys.hub.pool.connection() as connection:
        assert limits.sessions_on(connection, [record]) == [UUID(session)]
        assert limits.sessions_on(connection, [_key(writer, kind)]) == [UUID(session)]
        assert limits.sessions_on(connection, [further]) == []


@BOTH
def test_every_reader_of_a_record_finds_what_is_kept_under_the_owners_key(keys: Keys, kind: str) -> None:
    """By the owner (`limits.of_own`, `quotas.own_release`) and by the ID (`access.own_record`) the same limits."""
    writer, session = keys.bill.scene.writer.id, _session(keys)
    family = limits.OWN_FAMILIES[kind]
    with keys.hub.pool.connection() as connection:
        assert limits.of_own(connection, writer, kind, T0) == []
    record = _stored(keys, writer, kind)
    _limit(keys, _key(writer, kind), "exhausted", session, until=LATER)
    _limit(keys, record, "blocked", session, identity="1")
    _limit(keys, record, "blocked", session, identity="7")  # of a version the record does not hold
    with keys.hub.pool.connection() as connection:
        assert access.own_record(connection, UUID(writer), kind) == UUID(record)
        held = limits.of_own(connection, writer, kind, T0)
        assert sorted(held, key=lambda limit: limit.kind) == sorted(
            limits.active(connection, [record], T0)[record], key=lambda limit: limit.kind
        )
        assert sorted(limit.kind for limit in held) == ["blocked", "exhausted"]
        release = quotas.own_release(connection, UUID(writer), [], T0, blocked=False, program=family)
        assert release == LATER


@BOTH
def test_the_history_of_a_record_names_its_limits_under_both_keys_and_no_others(keys: Keys, kind: str) -> None:
    writer, session = keys.bill.scene.writer.id, _session(keys)
    key = _key(writer, kind)
    _limit(keys, key, "blocked", session, at=T0 - timedelta(hours=5))
    keys.execute("UPDATE hub.access_limit SET ended_at = %s", T0 - timedelta(hours=4))  # of a login before the record
    record = _stored(keys, writer, kind)
    times = [T0 - timedelta(minutes=minutes) for minutes in (10, 20, 30)]
    for at, under in zip(times, (key, record, key), strict=True):
        _limit(keys, under, "exhausted", session, at=at, until=LATER)
    _limit(keys, _further(keys, writer, 10, kind=kind), "deferred", session, until=LATER, identity="1")

    with keys.hub.pool.connection() as connection:
        identity = load_identity(connection, UUID(record), kind)
        assert identity is not None
        first = refusals.answer(connection, identity, UUID(writer), None, T0, size=2)
        cursor = refusals.checked(first["next_cursor"])
        second = refusals.answer(connection, identity, UUID(writer), cursor, T0, size=2)
    assert (first["total"], second["total"], second["next_cursor"]) == (3, 3, None)
    assert [item["at"] for item in (*first["limits"], *second["limits"])] == [format_time(at) for at in times]


@BOTH
def test_a_reading_of_the_record_serves_the_owners_sessions_without_an_access(keys: Keys, kind: str) -> None:
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _settings(keys, "subscription")
    session = _session(keys)
    order = _decide(keys, session, T0, applied=True)
    assert order is not None
    assert order.kind is None  # nobody holds a subscription
    mine, theirs = _stored(keys, writer, kind), _stored(keys, reader, kind)
    with keys.hub.pool.connection() as connection:
        assert occasions.unserved(connection, [mine], keys.hub.config) == [UUID(session)]
        assert occasions.unserved(connection, [_key(writer, kind)], keys.hub.config) == [UUID(session)]
        assert occasions.unserved(connection, [theirs], keys.hub.config) == []
