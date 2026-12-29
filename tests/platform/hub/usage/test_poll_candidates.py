"""U-HUB-usage (`agent_hub.usage.polling.poll_owners`, ADR-1191): a device reads the election of the owners it can poll
for (`_CANDIDATES`: the owner's own access to a workgroup the device is assigned to, and a subscription login) and
nothing without one; its answer is that of the former statement, which elected a device for every owner of every
device - with every device online and offline, unassigned, and with central executors that take the measurement."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.usage import polling
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.usage.support import PROGRAMS, Meter, window

FORMER = polling._POLL.format(eligible=polling._ELIGIBLE_OWNERS.format(owner="%(owner)s::uuid IS NULL"))
"""The statement `poll_owners` ran before (every owner of every device)."""


def _former(connection: Any, device: str, central: list[str], now: Any) -> list[UUID]:
    params = {**polling._params(now, 30, None, central), "device": str(UUID(device))}
    return [UUID(str(row[0])) for row in connection.execute(FORMER, params).fetchall()]


def _both(meter: Meter, central: list[str]) -> None:
    now = meter.hub.clock()
    with meter.hub.pool.connection() as connection:
        for device in (meter.low, meter.high):
            found = polling.poll_owners(connection, device.id, now, 30, central=central)
            assert found == _former(connection, device.id, central, now), device


@pytest.mark.parametrize("kind", polling.SUBSCRIPTION_KINDS)
def test_the_election_of_the_candidate_owners_is_the_election_of_every_owner(meter: Meter, kind: str) -> None:
    scene = meter.scene
    _both(meter, [])  # no subscription: no candidate, no election
    for owner in (scene.writer, scene.reader, scene.stranger):
        meter.login(owner, kind)
    _both(meter, [])
    _runners(meter, 20, 21)
    _both(meter, [])  # the high device has the newer runner
    _runners(meter, 20, 20)
    _both(meter, [meter.high.id])  # a central executor takes the measurement
    _both(meter, [meter.low.id, meter.high.id])
    meter.desk.online(meter.low, seen=meter.hub.clock() - timedelta(seconds=30))  # the low device went offline
    _both(meter, [])
    _both(meter, [meter.low.id])
    meter.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE device_id = %s", meter.low.id)
    _both(meter, [])
    _both(meter, [meter.high.id])


def test_a_device_without_a_candidate_owner_runs_no_election(meter: Meter) -> None:
    """The stranger's subscription gives no device of the scene a candidate (no access to their workgroup)."""
    meter.subscribe(meter.scene.stranger)
    now = meter.hub.clock()
    with meter.hub.pool.connection() as connection:
        params = {**polling._params(now, 30, None, []), "device": meter.low.id}
        assert connection.execute(polling._CANDIDATES, params).fetchall() == []
        assert polling.poll_owners(connection, meter.low.id, now, 30) == []


def _runners(meter: Meter, low: int | None, high: int | None) -> None:
    """The runner versions of the two devices, None for a runner that names none."""
    for device, version in ((meter.low, low), (meter.high, high)):
        meter.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, device.id)


@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_the_newest_runner_is_elected_before_an_older_one(meter: Meter, kind: str, family: str | None) -> None:
    """An older runner reads the first program alone: it would leave the second one unread for as long as it held the
    duty, so it holds it only while no online device of the owner has a newer one - by one election for either program,
    whose device alone may report. A central executor stays first, whatever its version."""
    writer = meter.scene.writer
    meter.login(writer, kind)

    def elected(central: list[str]) -> list[str]:
        now = meter.hub.clock()
        with meter.hub.pool.connection() as connection:
            return [
                device.id
                for device in (meter.low, meter.high)
                if polling.polls_for(connection, device.id, writer.id, now, 30, central=central)
            ]

    for low, high, first in ((20, 20, meter.low), (None, None, meter.low), (21, 20, meter.low), (20, None, meter.low)):
        _runners(meter, low, high)
        assert elected([]) == [first.id], (low, high)
    for low, high in ((20, 21), (None, 20)):
        _runners(meter, low, high)
        assert elected([]) == [meter.high.id], (low, high)
        assert elected([meter.low.id]) == [meter.low.id]
    refused = ("rejected", "forbidden")
    assert meter.quota(writer.id, window("five_hour", 10), device=meter.low, family=family) == refused
    assert meter.quota(writer.id, window("five_hour", 10), device=meter.high, family=family) == ("ok", None)
    meter.desk.offline(meter.high)  # the newer runner is offline: the older one measures what it can
    assert elected([]) == [meter.low.id]
    assert meter.quota(writer.id, window("five_hour", 20), device=meter.low, family=family) == ("ok", None)


def _elected(meter: Meter, central: tuple[Actor, ...] = ()) -> list[str]:
    """The device that polls for the writer."""
    now, writer = meter.hub.clock(), meter.scene.writer
    named = [device.id for device in central]
    with meter.hub.pool.connection() as connection:
        return [
            device.id
            for device in (meter.low, meter.high)
            if polling.polls_for(connection, device.id, writer.id, now, 30, central=named)
        ]


def _record(meter: Meter, owner: Actor) -> str:
    return str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s", owner.id)[0][0])


def _unopened(
    meter: Meter, device: Actor, record: str, version: int = 1, *, at: str | None = None
) -> tuple[str, str | None]:
    """The device says (`at`: said, now without it) that it cannot open the writer's record at `version`."""
    writer = meter.scene.writer.id
    said = at or meter.outbox.now()
    body = {"owner_id": writer, "subscription_id": record, "unopened": version, "fetched_at": said}
    return meter.status("quota", body, device)


def _later(meter: Meter, seconds: float) -> None:
    """Time passes, and both devices stay online."""
    meter.hub.clock.advance(seconds)
    for device in (meter.low, meter.high):
        meter.desk.online(device, seen=meter.hub.clock())


@pytest.mark.parametrize(("kind", "family"), PROGRAMS)
def test_a_device_that_cannot_open_a_record_gives_the_duty_up_and_gets_it_back(
    meter: Meter, kind: str, family: str | None
) -> None:
    """The device with the newest runner keeps its heartbeat but cannot open the login: the other one reads it. The duty
    returns with a new version of the login, or after `UNOPENED_S`."""
    writer = meter.scene.writer
    meter.login(writer, kind)
    record = _record(meter, writer)
    _runners(meter, 21, 20)
    assert _elected(meter) == [meter.low.id]
    assert _unopened(meter, meter.low, record) == ("ok", None)
    assert _elected(meter) == [meter.high.id]
    assert meter.poll_owners(meter.high) == [writer.id]
    assert meter.quota(writer.id, window("five_hour", 10), device=meter.high, family=family) == ("ok", None)
    assert meter.quota(writer.id, window("five_hour", 10), device=meter.low, family=family) == ("rejected", "forbidden")
    # the time is over: the newest runner tries again, and says so again
    _later(meter, polling.UNOPENED_S - 1)
    assert _elected(meter) == [meter.high.id]
    _later(meter, 1)
    assert _elected(meter) == [meter.low.id]
    assert _unopened(meter, meter.low, record) == ("ok", None)
    assert _elected(meter) == [meter.high.id]
    # a new version: whoever could not open the former one may open this one
    meter.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", record)
    assert _elected(meter) == [meter.low.id]
    assert _unopened(meter, meter.low, record) == ("ok", None)  # a late word about the former version
    assert _elected(meter) == [meter.low.id]


@pytest.mark.parametrize(("kind", "_family"), PROGRAMS)
def test_a_late_word_about_a_record_removed_since_says_nothing_of_the_login_stored_in_its_place(
    meter: Meter, kind: str, _family: str | None
) -> None:
    """The login stored again under the same ID has the version the device named: only the time tells the two apart."""
    writer = meter.scene.writer
    meter.login(writer, kind)
    record, before = _record(meter, writer), meter.outbox.now()
    _runners(meter, 21, 20)
    meter.hub.clock.advance(1)
    meter.execute("UPDATE hub.credential SET created_at = %s WHERE id = %s", meter.hub.clock(), record)
    assert _unopened(meter, meter.low, record, at=before) == ("ok", None)
    assert meter.rows("SELECT 1 FROM hub.quota_unopened") == []
    assert _elected(meter) == [meter.low.id]
    assert _unopened(meter, meter.low, record) == ("ok", None)
    assert _elected(meter) == [meter.high.id]


def _further(meter: Meter, owner: Actor) -> str:
    """Another record like the owner's stored one."""
    record = new_id()
    meter.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) SELECT %s, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at, false"
        " FROM hub.credential WHERE owner_id = %s AND is_primary",
        record,
        owner.id,
    )
    return record


@pytest.mark.parametrize(("kind", "_family"), PROGRAMS)
def test_every_failure_of_a_round_counts_although_the_first_one_moves_the_duty(
    meter: Meter, kind: str, _family: str | None
) -> None:
    """The elected device opens none of three records and says so one after the other; the next one opens two of them.
    Were the later words of the first device refused, one failure would stand against one, and the duty would go back
    to the device that opens fewer."""
    writer = meter.scene.writer
    meter.login(writer, kind)
    records = [_record(meter, writer), _further(meter, writer), _further(meter, writer)]
    _runners(meter, 21, 20)
    assert _elected(meter) == [meter.low.id]
    assert [_unopened(meter, meter.low, record) for record in records] == [("ok", None)] * 3
    assert _elected(meter) == [meter.high.id]
    assert _unopened(meter, meter.high, records[0]) == ("ok", None)
    assert _elected(meter) == [meter.high.id]


def test_a_device_that_cannot_serve_the_owner_says_nothing_of_the_records(meter: Meter) -> None:
    stranger = meter.scene.stranger
    meter.subscribe(stranger)
    record = _record(meter, stranger)
    body = {"owner_id": stranger.id, "subscription_id": record, "unopened": 1, "fetched_at": meter.outbox.now(-1)}
    for device in (meter.low, meter.high):
        assert meter.status("quota", body, device) == ("rejected", "forbidden")
    assert meter.rows("SELECT 1 FROM hub.quota_unopened") == []


@pytest.mark.parametrize(("kind", "_family"), PROGRAMS)
def test_an_owner_is_measured_also_when_no_device_opens_the_record(
    meter: Meter, kind: str, _family: str | None
) -> None:
    """A failure changes the order of the candidates, never who is one: the only device keeps the duty, and of two that
    both fail the order of before decides."""
    writer = meter.scene.writer
    meter.login(writer, kind)
    record = _record(meter, writer)
    _runners(meter, 21, 20)
    assert _unopened(meter, meter.low, record) == ("ok", None)
    assert _unopened(meter, meter.high, record) == ("ok", None)
    assert _elected(meter) == [meter.low.id]
    meter.desk.offline(meter.high)
    assert _elected(meter) == [meter.low.id]


@pytest.mark.parametrize(("kind", "_family"), PROGRAMS)
def test_a_central_executor_that_cannot_open_a_record_yields_to_another_central_executor_alone(
    meter: Meter, kind: str, _family: str | None
) -> None:
    writer = meter.scene.writer
    meter.login(writer, kind)
    record = _record(meter, writer)
    _runners(meter, 20, 21)
    now = meter.hub.clock()
    with meter.hub.pool.connection() as connection, connection.transaction():
        polling.opened_failed(
            connection,
            record=UUID(record),
            owner=UUID(writer.id),
            device=UUID(meter.low.id),
            version=1,
            at=now,
            now=now,
        )
    assert _elected(meter, (meter.low,)) == [meter.low.id]  # the other device is no central executor
    assert _elected(meter, (meter.low, meter.high)) == [meter.high.id]
    assert _elected(meter, (meter.high,)) == [meter.high.id]


def test_a_failure_counts_only_for_a_record_of_the_named_owner(meter: Meter) -> None:
    writer, reader = meter.scene.writer, meter.scene.reader
    meter.subscribe(writer)
    meter.subscribe(reader)
    assert _elected(meter) == [meter.low.id]
    assert _unopened(meter, meter.low, _record(meter, reader)) == ("ok", None)
    assert meter.rows("SELECT 1 FROM hub.quota_unopened") == []
    assert _elected(meter) == [meter.low.id]
