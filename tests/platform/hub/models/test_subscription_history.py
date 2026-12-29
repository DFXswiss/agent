"""U-HUB-subscriptions (history, SUB-HISTORY, ADR-091 section 3c): the samples of the course of "net free" - kept from
the `quota` items of a further subscription and of the owner's primary record, one per subscription and 5-minute bucket
(the newest measurement wins) -, their retention of 90 days (job `subscriptions.prune_history`; the samples of the
former token files, `hub.operator_sample`, run out with it) and which of them the course of
`GET /v1/me/subscriptions/summary` counts through the rows prepared with them (`agent_hub.subscriptions.stepcourse`):
the caller's own records."""

from __future__ import annotations

import secrets
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import history, jobs, stepcourse, summary
from tests.platform.hub.events.support import Json
from tests.platform.hub.kept import history as kept_history
from tests.platform.hub.models.steps_support import drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.usage.support import Meter, window


def _further(meter: Meter, owner: Actor) -> str:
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
    return record


def _primary(meter: Meter, owner: Actor) -> str:
    meter.subscribe(owner)
    return str(meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s AND is_primary", owner.id)[0][0])


def _reading(meter: Meter, owner: Actor, subscription: str, fetched: str, *windows: Json) -> None:
    body = {**meter.quota_body(owner.id, *windows, fetched=fetched), "subscription_id": subscription}
    assert meter.status("quota", body, meter.low) == ("ok", None)


def _samples(meter: Meter, record: str) -> list[tuple[Any, ...]]:
    """`(bucket, at, reading, state, fable_state)` of a record, oldest first."""
    return meter.rows(
        "SELECT bucket, at, reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s"
        " ORDER BY bucket",
        record,
    )


def _query(query: dict[str, str], now: Any) -> history.Query:
    return history.checked(query["since"], query.get("until"), query["step"], now)


def _course(
    keys: Keys, user: str, rows: list[summary.Row], query: dict[str, str]
) -> tuple[stepcourse.Read, dict[str, list[float | None]]]:
    """What the course reads for `rows`, and per row its figures with the switch "Fable" off."""
    now = keys.hub.clock()
    span = stepcourse.held(_query(query, now), now)
    with keys.hub.pool.connection() as connection:
        found = stepcourse.read(connection, UUID(user), rows, span=span, now=now)
    cells = stepcourse.row_cells(found, rows)
    return found, {row.key: cell.general for row, cell in zip(rows, cells, strict=True)}


def _own(keys: Keys, owner: Actor, query: dict[str, str]) -> dict[str, list[float | None]]:
    """Per own record of the caller the figures of the course of `query`; the records of these tests carry no signature
    of their owner, so they are counted as verified ones here."""
    now = keys.hub.clock()
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        rows = summary.read(connection, UUID(owner.id), summary.Query(None), platform, now).rows
    own = [replace(row, verdict=summary.VERIFIED) for row in rows if row.source == "record"]
    return _course(keys, owner.id, own, query)[1]


def test_a_further_subscription_keeps_one_sample_per_bucket_with_its_states(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    clock = meter.hub.clock()
    resets = format_time(clock + timedelta(hours=1))
    week = format_time(clock + timedelta(days=3))
    first = format_time(bucket_start(clock) - timedelta(minutes=10))
    five = window("five_hour", 100, resets)
    _reading(meter, writer, record, first, five, window("seven_day", 10, week), window("weekly:Fable", 30, week))
    [(bucket, at, reading, state, fable)] = _samples(meter, record)
    assert (bucket, at) == (bucket_start(parse_time(first)), parse_time(first))
    assert reading == {
        "fetched_at": first,
        "device_id": meter.low.id,
        "unreadable": False,
        "windows": [five, window("seven_day", 10, week), window("weekly:Fable", 30, week)],
    }
    # the states as `GET /v1/me/subscriptions` gave them at the time of the reading
    assert state == {"usable": False, "binding": "five_hour", "release": resets}
    assert fable == {"usable": False, "binding": "five_hour", "release": resets}
    # a newer measurement of the same bucket replaces the sample, an older one does not; a later bucket adds one
    newer = format_time(parse_time(first) + timedelta(seconds=30))
    _reading(meter, writer, record, newer, window("five_hour", 20, resets))
    older = format_time(parse_time(first) + timedelta(seconds=10))
    _reading(meter, writer, record, older, window("five_hour", 90, resets))
    later = format_time(parse_time(first) + timedelta(minutes=15))
    _reading(meter, writer, record, later, window("five_hour", 30, resets))
    rows = _samples(meter, record)
    assert [(row[1], row[2]["windows"][0]["used_percent"]) for row in rows] == [
        (parse_time(newer), 20),
        (parse_time(later), 30),
    ]
    assert rows[0][3] == {"usable": True, "binding": "five_hour", "release": None}
    # an unreadable reading is a sample too (the browser counts it in no total)
    gone = format_time(parse_time(first) + timedelta(minutes=30))
    unreadable = {"owner_id": writer.id, "subscription_id": record, "unavailable": True, "fetched_at": gone}
    assert meter.status("quota", unreadable, meter.low) == ("ok", None)
    assert _samples(meter, record)[-1][2]["unreadable"] is True
    # the samples go with their record
    meter.execute("DELETE FROM hub.credential WHERE id = %s", record)
    assert _samples(meter, record) == []


def test_no_sample_without_a_record_of_the_owner_or_a_reading(keys: Keys) -> None:
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    fetched = meter.time(-60)
    # another owner's record with a reading of its own: the writer's report keeps nothing for it
    theirs = _further(meter, reader)
    meter.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, '[]', false, %s, %s)",
        theirs,
        reader.id,
        meter.hub.clock(),
        meter.low.id,
    )
    with meter.hub.pool.connection() as connection:
        history.record_reading(connection, UUID(writer.id), UUID(theirs))
        history.record_reading(connection, UUID(writer.id), UUID(new_id()))  # nor for a record nobody holds
    # a record that does not exist (the writer is measured for a further one): no reading, no sample
    _further(meter, writer)
    _reading(meter, writer, new_id(), fetched, window("seven_day", 1))
    assert meter.rows("SELECT count(*) FROM hub.subscription_sample") == [(0,)]
    # the primary record named by its ID keeps its sample like every other one
    primary = _primary(meter, writer)
    _reading(meter, writer, primary, fetched, window("seven_day", 1))
    assert meter.rows("SELECT credential_id::text FROM hub.subscription_sample") == [(primary,)]


def test_the_primary_record_keeps_its_samples_with_its_limit(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    primary = _primary(meter, writer)
    clock = meter.hub.clock()
    soon = clock + timedelta(hours=2)
    meter.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, %s, true, %s, %s)",
        writer.id,
        clock - timedelta(hours=1),
        soon,
        meter.low.id,
        clock - timedelta(hours=1),
    )
    first = meter.time(-600)
    windows = (window("five_hour", 40, format_time(soon)), window("weekly:Fable", 60, format_time(soon)))
    body = meter.quota_body(writer.id, *windows, fetched=first)
    body["limited"] = {"at": format_time(clock - timedelta(hours=1)), "until": format_time(soon), "readable": True}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    [(_bucket, at, reading, state, fable)] = _samples(meter, primary)
    assert at == parse_time(first)
    assert [item["window"] for item in reading["windows"]] == ["five_hour", "weekly:Fable"]
    # the latest limit counts, as on `GET /v1/me/subscriptions`
    assert state == {"usable": False, "binding": "five_hour", "release": format_time(soon)}
    assert fable == {"usable": False, "binding": "weekly:Fable", "release": format_time(soon)}
    gone = meter.time(-1)
    assert meter.status("quota", {"owner_id": writer.id, "unavailable": True, "fetched_at": gone}, meter.low) == (
        "ok",
        None,
    )
    assert _samples(meter, primary)[-1][2] == {
        "fetched_at": gone,
        "device_id": meter.low.id,
        "unreadable": True,
        "windows": [],
    }


def test_a_primary_record_limited_without_an_end_names_no_release(keys: Keys) -> None:
    """A latest limit without `until` keeps the primary record used up for an unknown time: its sample names no
    release, so the chart keeps it used up after a window's reset, as the list does."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    primary = _primary(meter, writer)
    clock = meter.hub.clock()
    meter.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, NULL, true, %s, %s)",
        writer.id,
        clock - timedelta(hours=1),
        meter.low.id,
        clock - timedelta(hours=1),
    )
    first = meter.time(-600)
    resets = format_time(clock + timedelta(hours=1))
    body = meter.quota_body(writer.id, window("five_hour", 100, resets), fetched=first)
    body["limited"] = {"at": format_time(clock - timedelta(hours=1)), "until": None, "readable": True}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    [(_bucket, _at, _reading, state, fable)] = _samples(meter, primary)
    assert state == {"usable": False, "binding": "five_hour", "release": None}
    assert fable == {"usable": False, "binding": "five_hour", "release": None}


def test_a_newer_reading_of_the_same_bucket_keeps_the_one_it_replaces(keys: Keys) -> None:
    """Rule E-66: within a 5-minute bucket the newest reading wins the live row, the replaced one is kept."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    first, second = meter.time(-120), meter.time(-60)
    assert bucket_start(parse_time(first)) == bucket_start(parse_time(second))
    _reading(meter, writer, record, first, window("seven_day", 5))
    _reading(meter, writer, record, second, window("seven_day", 9))
    assert [row[1] for row in _samples(meter, record)] == [parse_time(second)]
    [(op, key, old, kind, sel)] = kept_history(keys.hub.pool, "subscription_sample")
    assert (op, key["credential_id"], kind, sel) == ("update", record, "user", writer.id)
    assert set(old) >= {"at", "reading"}
    assert old["reading"] != _samples(meter, record)[0][2]


def test_samples_older_than_the_retention_are_pruned(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    old = format_time(meter.hub.clock() - history.RETENTION - timedelta(minutes=10))
    kept = meter.time(-60)
    for fetched in (old, kept):
        _reading(meter, writer, record, fetched, window("seven_day", 5))
    assert [job.name for job in jobs.JOBS] == [
        "subscriptions.addresses",
        "subscriptions.unfinished",
        "subscriptions.outcomes",
        "subscriptions.prune_history",
        "subscriptions.prune_steps",
        "subscriptions.fill_steps",
        "subscriptions.fill_gaps",
        "subscriptions.fill_usage_hours",
        "subscriptions.sum_usage_days",
        "subscriptions.warm_signatures",
        "subscriptions.prune_rotations",
        "subscriptions.check_newest",
    ]
    [pruning] = [job for job in jobs.JOBS if job.name == "subscriptions.prune_history"]
    assert pruning.interval_seconds == history.SAMPLE_SECONDS
    # the new samples came more than the retention after the old ones: their steps wait for the job
    # subscriptions.fill_gaps, which writes them from the old samples, so the pruning keeps those until its pass
    assert jobs.prune_history(keys.hub) == 0
    drained(keys.hub)
    # the samples of a token file of before 2026-12-27: the ones older than the retention go, the newest as well
    for label, fetched in (("seat-a", old), ("seat-a", kept), ("seat-b", old)):
        keys.execute(
            "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) VALUES (%s, %s, %s, %s, %s)",
            keys.issuer.id,
            label,
            bucket_start(parse_time(fetched)),
            parse_time(fetched),
            Jsonb({"label": label, "fetched_at": fetched}),
        )
    assert jobs.prune_history(keys.hub) == 3
    assert [row[1] for row in _samples(meter, record)] == [parse_time(kept)]
    assert keys.rows("SELECT label, at FROM hub.operator_sample") == [("seat-a", parse_time(kept))]
    assert jobs.prune_history(keys.hub) == 0
    # rule E-66: the pruned samples are kept in row_history (by owner and by device), the reads no longer see them
    [(op, key, _old, kind, sel)] = kept_history(keys.hub.pool, "subscription_sample", "delete")
    assert (op, key["credential_id"], kind, sel) == ("delete", record, "user", writer.id)
    pruned = kept_history(keys.hub.pool, "operator_sample", "delete")
    assert sorted(row[1]["label"] for row in pruned) == ["seat-a", "seat-b"]
    assert {(row[3], row[4]) for row in pruned} == {("device", keys.issuer.id)}
    # the newest sample of a record stays whatever its age (the page counts its newest reading): one measured only
    # before the retention keeps that one sample
    lonely = _further(meter, writer)
    older = format_time(meter.hub.clock() - history.RETENTION - timedelta(minutes=40))
    _reading(meter, writer, lonely, older, window("seven_day", 7))
    assert jobs.prune_history(keys.hub) == 0
    assert [row[1] for row in _samples(meter, lonely)] == [parse_time(older)]
    # the figures of a former owner's newest sample go with it, which its record's newer one lets go
    meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", meter.scene.reader.id, lonely)
    _reading(meter, meter.scene.reader, lonely, kept, window("seven_day", 9))
    owners = "SELECT owner_id::text FROM hub.subscription_newest WHERE credential_id = %s"
    assert len(keys.rows(owners, lonely)) == 2
    assert jobs.prune_history(keys.hub) == 1
    assert keys.rows(owners, lonely) == [(meter.scene.reader.id,)]


@pytest.mark.parametrize(
    ("since", "until", "step", "pointer"),
    [
        (None, None, "300", "/since"),
        ("2026-11-20T12:00:00.000Z", "2026-11-20T11:00:00.000Z", "300", "/since"),
        ("2026-11-20T12:00:00.000Z", None, None, "/step"),
        ("2026-11-20T12:00:00.000Z", None, "5m", "/step"),
        ("2026-11-20T12:00:00.000Z", None, "0300", "/step"),
        ("2026-11-20T12:00:00.000Z", None, "299", "/step"),
        # 24 hours in 216-second steps: 400 steps and a part of one
        ("2026-11-20T12:00:00.000Z", "2026-11-21T12:00:00.000Z", "215", "/step"),
        ("2026-08-21T12:00:00.000Z", "2026-11-21T12:00:00.000Z", "19000", "/step"),
    ],
)
def test_a_malformed_read_is_refused_with_its_pointer(
    since: str | None, until: str | None, step: str | None, pointer: str
) -> None:
    with pytest.raises(HubError) as raised:
        history.checked(since, until, step, parse_time("2026-11-21T12:00:00.000Z"))
    assert raised.value.code == "request_invalid"
    assert raised.value.detail == {"pointers": [pointer]}


def test_the_longest_range_of_the_web_is_allowed() -> None:
    now = parse_time("2026-11-21T12:00:00.000Z")
    found = history.checked("2026-08-23T12:00:00.000Z", "2026-11-21T12:00:00.000Z", "21600", now)
    assert (found.since, found.until, found.step) == (now - timedelta(days=90), now, 21600)
    assert history.checked("2026-11-21T11:00:00.000Z", None, "300", now).until == now


def test_the_course_counts_the_own_records(keys: Keys) -> None:
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    primary, further = _primary(meter, writer), _further(meter, writer)
    theirs = _further(meter, reader)
    since = bucket_start(meter.hub.clock()) - timedelta(hours=1)
    # two measurements in the first 30-minute step (the newer wins), one in the second; one before the span
    times = [since + timedelta(minutes=5), since + timedelta(minutes=20), since + timedelta(minutes=40)]
    for moment in [since - timedelta(minutes=5), *times]:
        _reading(meter, writer, further, format_time(moment), window("seven_day", moment.minute))
        _reading(meter, reader, theirs, format_time(moment), window("seven_day", 1))
    assert meter.quota(writer.id, window("five_hour", 7), fetched=format_time(times[0])) == ("ok", None)
    # one measured only before the span: its newest sample counts as well
    early = _further(meter, writer)
    _reading(meter, writer, early, format_time(since - timedelta(minutes=30)), window("seven_day", 33))
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1)), "step": "1800"}
    # never another person's record; the primary one keeps its one sample
    assert _own(keys, writer, query) == {primary: [93.0, 93.0], further: [80.0, 60.0], early: [67.0, 67.0]}
    # a person without records has no course
    assert _own(keys, meter.scene.stranger, query) == {}


def test_the_span_may_end_in_the_future_and_its_step_of_now_has_the_figure_of_now(keys: Keys) -> None:
    """The step that holds now has the figure of now, so a window that reset meanwhile no longer binds in it, without a
    new sample."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    since = bucket_start(meter.hub.clock()) - timedelta(minutes=30)
    resets = format_time(since + timedelta(minutes=45))
    for start in (since - timedelta(minutes=30), since):
        read = format_time(start + timedelta(minutes=5))
        _reading(meter, writer, record, read, window("five_hour", 70, resets))
    until = since + timedelta(hours=1)  # half an hour in the future
    query = {"since": format_time(since), "until": format_time(until), "step": "1800"}
    assert _own(keys, writer, query) == {record: [30.0, 30.0]}
    keys.hub.clock.advance(20 * 60)  # the 5 hours have reset: from then on no window is left that binds
    assert _own(keys, writer, query) == {record: [30.0, 100.0]}
