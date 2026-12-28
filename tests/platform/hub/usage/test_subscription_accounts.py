"""U-HUB-usage (HOT-39, ADR-081 section 8): a windows `quota` item may name the account behind the measured token
(`account_ref`). An own subscription whose account is a subscription of one of the owner's organizations is thereby
recognised at the next measurement: `GET /v1/me/subscriptions` marks it `duplicate`, the device state lists its owner
in `subscriptions.duplicates` (the runner skips it) and announces `subscriptions.api` 3. The newer naming wins,
except that a measurement of the account an upload already named leaves the upload's naming (`accounts.NAME`)."""

from __future__ import annotations

import secrets
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from agent_hub.outbox.bodies import QuotaBody
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import Meter, window

REF, OTHER = "c" * 64, "d" * 64


def _further(meter: Meter, owner: Actor, orgs: list[str]) -> str:
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, %s, %s, false)",
        record,
        owner.id,
        secrets.token_bytes(32),
        secrets.token_bytes(64),
        meter.hub.clock(),
        meter.hub.clock(),
    )
    seen(meter.hub)
    if orgs:
        meter.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " VALUES (%s, %s, false, %s, %s)",
            record,
            owner.id,
            Jsonb(orgs),
            meter.hub.clock(),
        )
    return record


def _measure(
    meter: Meter,
    owner: Actor,
    ref: str,
    subscription: str | None = None,
    seconds: float = -1,
    *,
    version: int | None = None,
) -> Any:
    body = {**meter.quota_body(owner.id, window("seven_day", 10), fetched=meter.time(seconds)), "account_ref": ref}
    if subscription is not None:
        body["subscription_id"] = subscription
    if version is not None:
        body["record_version"] = version
    return meter.status("quota", body, meter.low)


def _rows(owner: Actor) -> dict[str, tuple[bool, bool]]:
    response = owner.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    return {item["id"]: (item["primary"], item["duplicate"]) for item in response.json()["subscriptions"]}


def _primary(meter: Meter, owner: Actor) -> str:
    rows = meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s AND is_primary", owner.id)
    return str(rows[0][0])


def test_a_duplicate_is_recognised_at_the_next_measurement(meter: Meter) -> None:
    admin, writer = meter.scene.reader, meter.scene.writer
    meter.subscribe(writer)
    shared = _further(meter, admin, [meter.desk.org])
    own = _primary(meter, writer)
    found = meter.state(meter.low)["subscriptions"]
    assert (found["api"], found["duplicates"]) == (11, [])  # 11: the test hub has the switch multi_agent on
    # the copy is measured first: nothing to compare yet
    assert _measure(meter, writer, REF) == ("ok", None)
    assert _rows(writer) == {own: (True, False)}
    # the organization's subscription of the same account is measured: the copy is a duplicate
    assert _measure(meter, admin, REF, shared) == ("ok", None)
    assert _rows(writer) == {own: (True, True)}
    assert all(not duplicate for _primary_flag, duplicate in _rows(admin).values())
    assert meter.state(meter.low)["subscriptions"]["duplicates"] == [writer.id]
    # an older reading of another account changes nothing; a newer one (another login) ends the duplicate
    assert _measure(meter, writer, OTHER, seconds=-30) == ("ok", None)
    assert _rows(writer) == {own: (True, True)}
    assert _measure(meter, writer, OTHER) == ("ok", None)
    assert _rows(writer) == {own: (True, False)}
    # rule E-66: the replaced account of the copy is kept in row_history (by its owner)
    replaced = [row for row in history(meter.hub.pool, "subscription_account") if row[4] == writer.id]
    assert [(row[0], row[1], row[2].get("account_ref")) for row in replaced] == [
        ("update", {"credential_id": own}, REF)
    ]
    assert meter.state(meter.low)["subscriptions"]["duplicates"] == []


def test_only_an_organization_of_the_owner_and_an_existing_record_count(meter: Meter) -> None:
    admin, writer = meter.scene.reader, meter.scene.writer
    meter.subscribe(writer)
    measured_only = _further(meter, admin, [])
    elsewhere = _further(meter, admin, [new_id()])
    assert _measure(meter, admin, REF, measured_only) == ("ok", None)
    assert _measure(meter, admin, REF, elsewhere) == ("ok", None)
    assert _measure(meter, writer, REF) == ("ok", None)
    assert set(_rows(writer).values()) == {(True, False)}
    # a naming for a record that is gone or not the owner's is dropped
    assert _measure(meter, writer, REF, new_id()) == ("ok", None)
    assert _measure(meter, writer, REF, elsewhere) == ("ok", None)
    assert meter.rows("SELECT count(*) FROM hub.subscription_account") == [(3,)]


def test_an_unavailable_quota_names_no_account() -> None:
    body = {"owner_id": new_id(), "unavailable": True, "fetched_at": "2026-11-30T12:00:00.000Z", "account_ref": REF}
    with pytest.raises(ValidationError, match="names no account"):
        QuotaBody.model_validate(body)


def test_a_version_is_named_only_beside_an_account(meter: Meter) -> None:
    body = {**meter.quota_body(new_id(), window("seven_day", 10), fetched=meter.time(-1)), "record_version": 2}
    with pytest.raises(ValidationError, match="record_version names the record version of account_ref"):
        QuotaBody.model_validate(body)
    assert QuotaBody.model_validate({**body, "account_ref": REF}).record_version == 2
    for version in (0, "2", True):
        with pytest.raises(ValidationError):
            QuotaBody.model_validate({**body, "account_ref": REF, "record_version": version})


def test_a_reading_names_the_account_of_the_version_it_measured_alone(meter: Meter) -> None:
    """`quota.record_version`: a reading of a version the record does not have names nothing; one of the current version
    names a record without a naming whatever the device's clock says, with the hub's time of the version."""
    admin = meter.scene.reader
    shared = _further(meter, admin, [meter.desk.org])
    named = "SELECT a.account_ref, a.seen_at = c.updated_at FROM hub.subscription_account a JOIN hub.credential c"
    named += " ON c.id = a.credential_id WHERE c.id = %s"
    assert meter.state(meter.low)["subscriptions"]["quota_version"] is True
    assert _measure(meter, admin, REF, shared, version=2) == ("ok", None)
    assert meter.rows(named, shared) == []
    assert _measure(meter, admin, REF, shared, seconds=-600, version=1) == ("ok", None)
    assert meter.rows(named, shared) == [(REF, True)]
