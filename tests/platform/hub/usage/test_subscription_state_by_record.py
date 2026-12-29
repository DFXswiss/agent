"""U-HUB-usage, ADR-1892 section 6g: what the hub knows of a subscription - its reading, its refusal, its observed limit
and its need - is kept with its record, for both programs, a person's record and an organization's, whether or not it is
the one a form without an ID means."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import parse_time
from agent_hub.subscriptions import store
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import PROGRAMS, Meter, window
from tests.platform.hub.usage.test_subscription_need import elect_for_the_organization

BOTH = pytest.mark.parametrize(("kind", "family"), PROGRAMS)
READINGS = (
    "SELECT credential_id::text, windows -> 0 ->> 'used_percent', unreadable_since FROM hub.subscription_quota"
    " WHERE owner_id = %s"
)
LIMITS = "SELECT credential_id::text, until FROM hub.subscription_limit WHERE owner_id = %s"
NEEDS = "SELECT credential_id::text, cause FROM hub.subscription_need WHERE owner_id = %s"
STATE = ("subscription_quota", "subscription_limit", "subscription_need", "subscription_failure")


def _record(meter: Meter, owner: str, kind: str, *, org: bool = False, primary: bool = False) -> str:
    record, now = new_id(), meter.hub.clock()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
        record, owner, "org" if org else "user", kind, secrets.token_bytes(32), secrets.token_bytes(64), now, now,
        primary,
    )  # fmt: skip
    return record


def _report(meter: Meter, owner: str, record: str, family: str | None, at: str, used: float | None) -> None:
    """The measuring device's report of the record: the use of its week, or that the provider refused it (None)."""
    said: dict[str, Any] = {"unavailable": True} if used is None else {"windows": [window("seven_day", used)]}
    named = {} if family is None else {"family": family}
    body = {"owner_id": owner, "subscription_id": record, "fetched_at": at, **said, **named}
    assert meter.status("quota", body, meter.low) == ("ok", None)


def _limited(meter: Meter, owner: str, record: str, family: str | None, observed: store.Observed | None) -> None:
    with meter.hub.pool.connection() as connection:
        store.store_limit(
            connection,
            observed,
            subscription=UUID(record),
            owner=UUID(owner),
            fetched_at=meter.hub.clock(),
            device=UUID(meter.low.id),
            family=family,
        )


def _readings(meter: Meter, owner: str) -> dict[str, tuple[float | None, Any]]:
    return {row[0]: (None if row[1] is None else float(row[1]), row[2]) for row in meter.rows(READINGS, owner)}


@BOTH
@pytest.mark.parametrize("holder", ["person", "organization"])
def test_two_records_of_an_owner_share_nothing_that_is_measured(
    meter: Meter, holder: str, kind: str, family: str | None
) -> None:
    org = holder == "organization"
    owner = elect_for_the_organization(meter) if org else str(meter.scene.writer.id)
    # an organization's records of the first program are all further ones (migration 20261221110000)
    first = _record(meter, owner, kind, org=org, primary=not (org and family is None))
    second = _record(meter, owner, kind, org=org)
    refused = meter.time(-10)
    _report(meter, owner, first, family, meter.time(-20), 10)
    _report(meter, owner, second, family, refused, None)
    assert _readings(meter, owner) == {first: (10.0, None), second: (None, parse_time(refused))}
    assert meter.rows(NEEDS, owner) == [(second, "unreadable")]
    # read again: since when it is refused stays, and the other record's reading too
    _report(meter, owner, second, family, meter.time(-5), None)
    assert _readings(meter, owner) == {first: (10.0, None), second: (None, parse_time(refused))}
    # a limit observed of one is none of the other, and a report that releases the one leaves the other's
    earlier = meter.hub.clock() - timedelta(minutes=1)
    for record in (first, second):
        _limited(meter, owner, record, family, store.Observed(earlier, None, True))
    _limited(meter, owner, first, family, None)
    held = {record: until for record, until in meter.rows(LIMITS, owner)}
    assert (held[first] is None, held[second]) == (False, None)
    # the refused one works again: its refusal and its need end, the first one's reading stays
    _report(meter, owner, second, family, meter.time(), 70)
    assert _readings(meter, owner) == {first: (10.0, None), second: (70.0, None)}
    assert meter.rows(NEEDS, owner) == []


@BOTH
def test_a_report_about_a_record_of_another_owner_or_program_keeps_nothing(
    meter: Meter, kind: str, family: str | None
) -> None:
    writer, reader = str(meter.scene.writer.id), str(meter.scene.reader.id)
    own = _record(meter, writer, kind, primary=True)
    other = _record(meter, writer, next(found for found, _ in PROGRAMS if found != kind), primary=True)
    theirs = _record(meter, reader, kind, primary=True)
    for record in (other, theirs, new_id()):
        _report(meter, writer, record, family, meter.time(), 5)
        _limited(meter, writer, record, family, store.Observed(meter.hub.clock(), None, True))
    assert meter.rows("SELECT 1 FROM hub.subscription_quota") == []
    assert meter.rows("SELECT 1 FROM hub.subscription_limit") == []
    _report(meter, writer, own, family, meter.time(), 5)
    assert _readings(meter, writer) == {own: (5.0, None)}


@BOTH
def test_another_use_of_a_record_moves_nothing_that_is_kept_of_it(meter: Meter, kind: str, family: str | None) -> None:
    """The record a form without an ID meant takes a use of its own: everything kept of it and of the others stays, and
    the record its owner logs in after it starts with nothing."""
    writer = str(meter.scene.writer.id)
    first, second = _record(meter, writer, kind, primary=True), _record(meter, writer, kind)
    _report(meter, writer, first, family, meter.time(-10), None)
    _report(meter, writer, second, family, meter.time(-10), 30)
    for record in (first, second):
        _limited(meter, writer, record, family, store.Observed(meter.hub.clock(), None, True))

    def kept() -> list[list[tuple[Any, ...]]]:
        return [meter.rows(f"SELECT * FROM hub.{table} ORDER BY credential_id") for table in STATE]

    before = kept()
    with meter.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", (first,))
        store.carry(connection, UUID(first), UUID(writer), kind, meter.hub.clock())
    assert kept() == before
    third = _record(meter, writer, kind, primary=True)
    assert kept() == before
    with meter.hub.pool.connection() as connection:
        assert store.reading_of(connection, UUID(third)) is None
        assert store.family_reading(connection, writer, family) is None
    # the report without an ID is about the record that is meant now
    meter.hub.clock.advance(1)
    named = {} if family is None else {"family": family}
    body = {**meter.quota_body(writer, window("seven_day", 55), fetched=meter.time()), **named}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    assert _readings(meter, writer)[third] == (55.0, None)
    assert set(_readings(meter, writer)) == {first, second, third}
    assert _readings(meter, writer)[second] == (30.0, None)
