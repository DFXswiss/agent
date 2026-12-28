"""U-HUB-usage, ADR-1892 section 6e (addition of 2026-12-27): a record whose login never completed is no subscription,
and one from before whose account nobody names is shown to nobody (`agent_hub.subscriptions.unfinished`). Both are out
of every list at once; the job `subscriptions.unfinished` removes the first, the second waits for its owner's login."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest
from pydantic import ValidationError

from agent_hub.outbox.bodies import QuotaNeed
from agent_hub.subscriptions import need, outcomes
from agent_hub.subscriptions.jobs import name_unaddressed
from agent_hub.subscriptions.unfinished import LOGIN, remove
from tests.platform.hub import subscription_addresses as scenes
from tests.platform.hub.usage.support import Meter, window
from tests.platform.hub.usage.test_subscription_outcomes import CLAUDE, PROGRAM, _listed, _pending, _record

INCOMPLETE = {"cause": outcomes.INCOMPLETE, "blocker": "manual", "version": 1}
UNKNOWN = {"cause": outcomes.ADDRESS_UNKNOWN, "blocker": "manual"}
EXPIRED = {"cause": "token_expired", "blocker": "manual"}


def _report(meter: Meter, wanted: dict[str, Any] | None, record: str | None, *, at: str, read: bool = False) -> None:
    """The report of the measuring device about a record of the writer (None: the own one)."""
    body: dict[str, Any] = {"owner_id": meter.scene.writer.id, "unavailable": True, "fetched_at": at}
    if read:
        body = meter.quota_body(meter.scene.writer.id, window("seven_day", 12), fetched=at)
    named = {} if record is None else {"subscription_id": record}
    wants = {} if wanted is None else {"need": wanted}
    assert meter.status("quota", {**body, **named, **wants}, meter.low) == ("ok", None)


def _told(meter: Meter) -> list[str]:
    found = meter.rows("SELECT ref FROM hub.notification WHERE kind = 'subscription.attention' ORDER BY ref")
    return [str(row[0]) for row in found]


def _aged(meter: Meter, record: str) -> None:
    """No login can fill the record any more: it was stored `LOGIN` ago by the hub's time."""
    at = meter.hub.clock() - LOGIN
    meter.execute("UPDATE hub.credential SET created_at = %s, updated_at = %s WHERE id = %s", at, at, record)


def _stored(meter: Meter, record: str) -> bool:
    return bool(meter.rows("SELECT 1 FROM hub.credential WHERE id = %s", record))


@pytest.mark.parametrize(("kind", "primary"), [(CLAUDE, True), (CLAUDE, False), (PROGRAM, True)])
def test_a_login_that_never_completed_is_in_no_list_and_is_removed(meter: Meter, kind: str, primary: bool) -> None:
    writer, context = meter.scene.writer, meter.hub.app.state.hub
    record, other = _record(meter, writer, kind, primary=primary), _record(meter, writer)
    _report(meter, None, other, at=meter.time(-4), read=True)
    _report(meter, INCOMPLETE, record, at=meter.time())
    assert _pending(meter, record, other) == {record}
    assert set(_listed(writer)) == {other}
    summary = writer.browser.get("/v1/me/subscriptions/summary")
    assert summary.status_code == 200, summary.text
    assert record not in summary.text
    assert _told(meter) == []  # nobody has to act on a record that goes
    # a client from before writes the record first, so its login may still run: the hub's own time decides
    assert (remove(context), _stored(meter, record)) == (0, True)
    _aged(meter, record)
    assert remove(context) == 1
    assert (_stored(meter, record), _stored(meter, other)) == (False, True)
    assert remove(context) == 0
    rows = meter.rows(
        "SELECT actor_kind, actor_id, detail ->> 'kind' FROM hub.audit WHERE action = 'credential.delete'"
        " AND target_id = %s",
        record,
    )
    assert rows == [("hub", None, kind)]


def test_a_login_stored_after_the_report_keeps_the_record(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    _report(meter, INCOMPLETE, record, at=meter.time())
    _aged(meter, record)
    meter.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", record)
    assert remove(meter.hub.app.state.hub) == 0
    # listed again, and the need of the version before is not named
    [entry] = _listed(writer).values()
    assert (entry["id"], entry["need"] is None or entry["need"]["cause"] == "unreadable") == (record, True)
    with meter.hub.pool.connection() as connection:
        assert need.of_owner(connection, UUID(writer.id)) == {}


def test_a_late_report_about_the_version_before_removes_nothing_whatever_its_clock_says(meter: Meter) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    _aged(meter, record)
    meter.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", record)
    _report(meter, INCOMPLETE, record, at=meter.time(3))
    assert meter.rows("SELECT 1 FROM hub.subscription_need WHERE credential_id = %s", record) == []
    assert remove(meter.hub.app.state.hub) == 0
    assert _stored(meter, record)


def test_a_report_without_the_id_of_the_record_removes_nothing(meter: Meter) -> None:
    """It may be about the record its owner replaced since, which had the same version."""
    record = _record(meter, meter.scene.writer, primary=True)
    _aged(meter, record)
    _report(meter, INCOMPLETE, None, at=meter.time())
    assert meter.rows("SELECT 1 FROM hub.subscription_need WHERE credential_id = %s", record) == []
    assert remove(meter.hub.app.state.hub) == 0
    assert _stored(meter, record)


@pytest.mark.parametrize("wanted", [{"cause": outcomes.INCOMPLETE, "blocker": "manual"}, {**EXPIRED, "version": 1}])
def test_the_version_belongs_to_the_removing_cause_alone(meter: Meter, wanted: dict[str, Any]) -> None:
    record = _record(meter, meter.scene.writer)
    body = {"owner_id": meter.scene.writer.id, "subscription_id": record, "unavailable": True}
    code, _ = meter.status("quota", {**body, "fetched_at": meter.time(), "need": wanted}, meter.low)
    assert code != "ok"
    assert _stored(meter, record)


def test_an_explicit_null_is_no_version() -> None:
    """The contract refuses it as well, so no request of the test client carries it."""
    known = {"cause": outcomes.INCOMPLETE, "blocker": "manual"}
    assert QuotaNeed.model_validate({**known, "version": 1}).version == 1
    for wanted in ({**known, "version": None}, {**EXPIRED, "version": None}):
        with pytest.raises(ValidationError):
            QuotaNeed.model_validate(wanted)


def test_a_record_from_before_without_an_address_that_needs_a_person_is_in_no_list(
    meter: Meter, owner: psycopg.Connection[Any]
) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer, primary=True)
    _report(meter, EXPIRED, None, at=meter.time())  # as an older runner reported it
    assert set(_listed(writer)) == {record}
    scenes.legacy(owner, record)
    assert _listed(writer) == {}
    assert remove(meter.hub.app.state.hub) == 0  # its body may name the address: only the device knows
    meter.execute("UPDATE hub.credential SET address = %s, address_epoch = 1 WHERE id = %s", scenes.SEALED, record)
    assert set(_listed(writer)) == {record}


def test_a_working_login_nobody_names_asks_its_owner_and_stays_stored(
    meter: Meter, owner: psycopg.Connection[Any]
) -> None:
    writer = meter.scene.writer
    record = _record(meter, writer)
    scenes.legacy(owner, record)
    _report(meter, UNKNOWN, record, at=meter.time(), read=True)
    assert _listed(writer) == {}
    assert _told(meter) == [f"manual:{record}:{outcomes.ADDRESS_UNKNOWN}"]
    assert remove(meter.hub.app.state.hub) == 0
    assert _stored(meter, record)


def test_the_owner_of_a_record_that_leaves_the_lists_is_told_once(meter: Meter, owner: psycopg.Connection[Any]) -> None:
    """Also when an older notification, long read, named the same blocker."""
    writer, context = meter.scene.writer, meter.hub.app.state.hub
    record, fine = _record(meter, writer), _record(meter, writer)
    _report(meter, EXPIRED, record, at=meter.time(-5))
    meter.execute("UPDATE hub.notification SET read_at = created_at")
    old = f"manual:{record}:token_expired"
    assert _told(meter) == [old]
    scenes.legacy(owner, record)
    scenes.legacy(owner, fine)  # needs nobody: its device stores the address
    _report(meter, EXPIRED, record, at=meter.time())
    assert _told(meter) == [old]
    assert name_unaddressed(context) == 2
    told = [f"manual:{record}:{outcomes.ADDRESS_UNKNOWN}", old]
    assert _told(meter) == told
    meter.execute("UPDATE hub.notification SET read_at = created_at")
    assert name_unaddressed(context) == 2
    assert _told(meter) == told
