"""U-HUB-subscriptions (history, SUB-HISTORY, ADR-091 section 3c): the samples of the course of "net free" - kept from
the `quota` items of a further subscription and of the owner's primary record and from the `operator_quota` snapshots
of a platform device, one per subscription and 5-minute bucket (the newest measurement wins) -, their retention of 90
days (job `subscriptions.prune_history`) and `GET /v1/me/subscriptions/history` (the caller's own records; the token
files of the organizations the caller is a member of and the platform log grants)."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history, jobs
from agent_runner.sync.http import MAX_RESPONSE_BYTES
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions, _subscription
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import audit_rows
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


def _history(actor: Actor, **query: str) -> Any:
    return actor.browser.get("/v1/me/subscriptions/history", params=query)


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
        # an owner without a primary record: nothing for the primary form
        history.record_reading(connection, UUID(writer.id), None)
    # a record that does not exist (the writer is measured for a further one): no reading, no sample
    _further(meter, writer)
    _reading(meter, writer, new_id(), fetched, window("seven_day", 1))
    # the primary record named as a further one: dropped like its reading
    primary = _primary(meter, writer)
    _reading(meter, writer, primary, fetched, window("seven_day", 1))
    assert meter.rows("SELECT count(*) FROM hub.subscription_sample") == [(0,)]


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


def _snapshot(keys: Keys, at: str, *entries: Json, device: Actor | None = None) -> None:
    assert keys.status("operator_quota", {"at": at, "subscriptions": list(entries)}, device) == ("ok", None)


def test_every_token_file_of_a_snapshot_keeps_its_sample(keys: Keys) -> None:
    keys.bill.platform(keys.issuer)
    clock = keys.hub.clock()
    soon = format_time(clock + timedelta(hours=1))
    read = keys.bill.meter.time(-120)
    at = keys.bill.meter.time(-60)
    seat_a = _subscription("seat-a", "exhausted", windows=[window("five_hour", 100, soon)], fetched_at=read)
    _snapshot(keys, at, seat_a, _subscription("seat-b", "blocked"))  # seat-b never read: at the time of the snapshot
    rows = keys.rows("SELECT label, bucket, at, entry FROM hub.operator_sample ORDER BY label")
    assert [(row[0], row[2]) for row in rows] == [("seat-a", parse_time(read)), ("seat-b", parse_time(at))]
    assert rows[0][1] == bucket_start(parse_time(read))
    # the snapshot entry with its windows: the answer computes the entry of `GET /v1/orgs/{org}/quotas` from it
    assert rows[0][3] == seat_a
    assert history.file_sample(parse_time(read), rows[0][3], parse_time(read))["entry"] == {
        "label": "seat-a",
        "state": "exhausted",
        "readable": True,
        "used_percent": 100,
        "resets_at": soon,
        "limited_at": None,
        "until": None,
        "fetched_at": read,
        "fable": {"used_percent": 100, "resets_at": soon, "release": soon},
    }
    # the same read again changes nothing; a newer read of the bucket replaces it
    _snapshot(keys, at, _subscription("seat-a", "usable", fetched_at=read))
    assert keys.rows("SELECT entry->>'state' FROM hub.operator_sample WHERE label = 'seat-a'") == [("usable",)]
    _snapshot(keys, keys.bill.meter.time(), _subscription("seat-a", "exhausted", fetched_at=keys.bill.meter.time(-90)))
    assert keys.rows("SELECT entry->>'state' FROM hub.operator_sample WHERE label = 'seat-a'") == [("exhausted",)]
    # a snapshot older than the stored one, with the same read, changes no sample (nor the stored snapshot)
    late = _subscription("seat-a", "usable", fetched_at=keys.bill.meter.time(-90))
    _snapshot(keys, keys.bill.meter.time(-30), late)
    assert keys.rows("SELECT entry->>'state' FROM hub.operator_sample WHERE label = 'seat-a'") == [("exhausted",)]


def test_a_token_file_sample_names_its_entry_after_each_later_reset() -> None:
    """`GET /v1/orgs/{org}/quotas` computes a file's entry at the time of the request: its fullest window and the
    release for Fable change when a window resets, so the sample gives the entry from each later reset on."""
    at = parse_time("2026-12-02T12:00:00.000Z")
    later = {minutes: format_time(at + timedelta(minutes=minutes)) for minutes in (5, 10, 30, 90)}
    entry = _subscription(
        "seat-a",
        "usable",
        fetched_at=format_time(at),
        windows=[
            window("five_hour", 80, later[5]),
            window("seven_day", 60, later[90]),
            window("weekly:Fable", 100, later[10]),
            # a week of another model that resets in between: the entry stays as it is, no further variant
            window("weekly:opus", 10, later[30]),
        ],
    )
    sample = history.file_sample(at, entry, at + timedelta(hours=1))
    assert sample["at"] == format_time(at)
    assert (sample["entry"]["used_percent"], sample["entry"]["fable"]["release"]) == (80, later[10])
    # 12:05 the 5 hours reset: the week binds (60 %), Fable still used up; 12:10 the week of Fable resets: released;
    # the reset of the week at 13:30 lies after `until`
    assert [
        (item["from"], item["entry"]["used_percent"], item["entry"]["fable"]["release"]) for item in sample["later"]
    ] == [
        (later[5], 60, later[10]),
        (later[10], 60, None),
    ]
    # nothing resets before `until`: no `later`
    assert "later" not in history.file_sample(at, entry, at + timedelta(minutes=5))
    # a sample written before the snapshot entry was kept (the computed entry): given as it is
    computed = sample["entry"]
    assert history.file_sample(at, computed, at + timedelta(hours=1)) == {"at": format_time(at), "entry": computed}
    # ... stored before 2026-12-02 with the Fable value of the old rule (freer than the general one): lifted (#445)
    stale = {**computed, "fable": {**computed["fable"], "used_percent": 30}}
    lifted = history.file_sample(at, stale, at + timedelta(hours=1))["entry"]
    assert lifted["fable"]["used_percent"] == computed["used_percent"] == 80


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


def test_samples_older_than_the_retention_are_pruned(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    keys.bill.platform(keys.issuer)
    old = format_time(meter.hub.clock() - history.RETENTION - timedelta(minutes=10))
    kept = meter.time(-60)
    for fetched in (old, kept):
        _reading(meter, writer, record, fetched, window("seven_day", 5))
        _snapshot(keys, fetched, _subscription("seat-a", "usable", fetched_at=fetched))
    assert [job.name for job in jobs.JOBS] == ["subscriptions.prune_history"]
    assert jobs.JOBS[0].interval_seconds == history.SAMPLE_SECONDS
    assert jobs.prune_history(keys.hub) == 2
    assert [row[1] for row in _samples(meter, record)] == [parse_time(kept)]
    assert keys.rows("SELECT at FROM hub.operator_sample") == [(parse_time(kept),)]
    assert jobs.prune_history(keys.hub) == 0
    # the newest sample of a subscription stays whatever its age (the page counts its newest reading): a record and a
    # file measured only before the retention keep that one sample; a file no device lists any more loses it
    lonely = _further(meter, writer)
    older = format_time(meter.hub.clock() - history.RETENTION - timedelta(minutes=40))
    _reading(meter, writer, lonely, older, window("seven_day", 7))
    # the device lists seat-b with its read of back then (its only sample)
    seat_a = _subscription("seat-a", "usable", fetched_at=kept)
    _snapshot(keys, meter.time(-45), seat_a, _subscription("seat-b", "usable", fetched_at=older))
    assert jobs.prune_history(keys.hub) == 0
    assert [row[1] for row in _samples(meter, lonely)] == [parse_time(older)]
    assert keys.rows("SELECT label FROM hub.operator_sample ORDER BY label") == [("seat-a",), ("seat-b",)]
    _snapshot(keys, meter.time(-30), seat_a)
    assert jobs.prune_history(keys.hub) == 1
    assert keys.rows("SELECT label FROM hub.operator_sample ORDER BY label") == [("seat-a",)]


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


def test_a_stored_token_file_sample_reads_with_the_fable_value_of_todays_rule() -> None:
    """2026-12-02: a sample stored by the old rule (5 hours and week of Fable only) reads with the fuller of its Fable
    value and its general value - what `operator_entry` gives now - so Fable is never freer than the general view."""
    week, fable_reset = "2026-11-26T12:00:00.000Z", "2026-11-26T14:00:00.000Z"

    def entry(used: float | None, fable: object) -> Json:
        return {"label": "max-01", "used_percent": used, "resets_at": week, "fable": fable}

    def stored(used: float | None) -> Json:
        return {"used_percent": used, "resets_at": fable_reset, "release": None}

    # the week fuller than the week of Fable: the week's value and reset
    floored = history.fable_floor(entry(90, stored(10)))["fable"]
    assert floored == {"used_percent": 90, "resets_at": week, "release": None}
    # a file without a week of Fable stored no Fable value: the general one
    assert history.fable_floor(entry(60, stored(None)))["fable"]["used_percent"] == 60
    # the stored Fable value fuller or equal, with a reset no earlier (none: never): unchanged
    for fable in (stored(95), stored(90), {**stored(90), "resets_at": week}, {**stored(90), "resets_at": None}):
        assert history.fable_floor(entry(90, fable)) == entry(90, fable)
    # fuller or equal with an earlier reset - the old rule's 5 hours as full as the week, or a week of Fable that resets
    # first: its value with the week's reset, or Fable would read 100 % free after it while the general view is still
    # bound by the week
    early = "2026-11-26T09:00:00.000Z"
    for used in (30, 60):
        floored = history.fable_floor(entry(30, {**stored(used), "resets_at": early}))["fable"]
        assert floored == {"used_percent": used, "resets_at": week, "release": None}
    assert history.fable_floor({**entry(30, {**stored(60), "resets_at": early}), "resets_at": None})["fable"] == {
        "used_percent": 60,
        "resets_at": None,
        "release": None,
    }
    # nothing measured, or an older hub without a Fable part: unchanged
    assert history.fable_floor(entry(None, stored(10))) == entry(None, stored(10))
    assert history.fable_floor(entry(90, None)) == entry(90, None)


def test_the_history_lists_the_own_records_and_the_granted_token_files(keys: Keys) -> None:
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    primary, further = _primary(meter, writer), _further(meter, writer)
    theirs = _further(meter, reader)
    keys.bill.platform(keys.issuer)
    clock = meter.hub.clock()
    since = bucket_start(clock) - timedelta(hours=1)
    # two measurements in the first 30-minute step (the newer wins), one in the second; one before the span
    times = [since + timedelta(minutes=5), since + timedelta(minutes=20), since + timedelta(minutes=40)]
    for moment in [since - timedelta(minutes=5), *times]:
        _reading(meter, writer, further, format_time(moment), window("seven_day", moment.minute))
        _reading(meter, reader, theirs, format_time(moment), window("seven_day", 1))
    assert meter.quota(writer.id, window("five_hour", 7), fetched=format_time(times[0])) == ("ok", None)
    # a file only in an old snapshot of the device (no longer listed): no sample before the span
    old = since - timedelta(minutes=50)
    _snapshot(keys, format_time(old), _subscription("seat-old", "usable", fetched_at=format_time(old)))
    for moment in [since - timedelta(minutes=10), *times]:
        _snapshot(keys, format_time(moment), _subscription("seat-a", "usable", fetched_at=format_time(moment)))
    # a second platform device lists seat-a (read earlier) and seat-b (read only before the span)
    keys.bill.platform(keys.device)
    second = since - timedelta(minutes=20)
    _snapshot(
        keys,
        format_time(second),
        _subscription("seat-a", "exhausted", fetched_at=format_time(second)),
        _subscription("seat-b", "usable", fetched_at=format_time(since - timedelta(minutes=30))),
        device=keys.device,
    )
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1)), "step": "1800"}
    response = _history(writer, **query)
    assert response.status_code == 200, response.text
    found = response.json()
    assert (found["since"], found["until"], found["step"]) == (query["since"], query["until"], 1800)
    by_id = {item["id"]: item["samples"] for item in found["subscriptions"]}
    assert set(by_id) == {primary, further}  # never another person's record
    # first the newest sample before the span (the page counts the newest reading, also an older one), then per step
    before = since - timedelta(minutes=5)
    assert [sample["at"] for sample in by_id[further]] == [
        format_time(before),
        format_time(times[1]),
        format_time(times[2]),
    ]
    assert [sample["reading"]["windows"][0]["used_percent"] for sample in by_id[further]] == [
        before.minute,
        times[1].minute,
        times[2].minute,
    ]
    assert by_id[further][1]["state"] == {"usable": True, "binding": "seven_day", "release": None}
    assert [sample["at"] for sample in by_id[primary]] == [format_time(times[0])]
    assert [item["id"] for item in found["subscriptions"]] == sorted(by_id)
    # the token files only for an organization the platform log grants them
    assert found["operator"] == []
    _grant_operator_subscriptions(keys)
    found = _history(writer, **query).json()
    [org] = found["operator"]
    assert org["org_id"] == keys.org
    files = {item["label"]: [sample["at"] for sample in item["samples"]] for item in org["subscriptions"]}
    # before the span the newest of both devices (seat-a of 11:50 beats the second device's 11:40), then per step
    assert files == {
        "seat-a": [format_time(since - timedelta(minutes=10)), format_time(times[1]), format_time(times[2])],
        "seat-b": [format_time(since - timedelta(minutes=30))],
    }
    assert [item["label"] for item in org["subscriptions"]] == ["seat-a", "seat-b"]
    assert org["subscriptions"][0]["samples"][0]["entry"]["state"] == "usable"
    # a device that left the organization is no longer counted
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 100 WHERE org_id = %s AND principal_id = %s",
        keys.org,
        keys.issuer.id,
    )
    [left] = _history(writer, **query).json()["operator"]
    assert {item["label"]: [sample["at"] for sample in item["samples"]] for item in left["subscriptions"]} == {
        "seat-a": [format_time(second)],
        "seat-b": [format_time(since - timedelta(minutes=30))],
    }
    # a person outside the organization sees no token files and none of the writer's records
    stranger = meter.scene.stranger
    assert _history(stranger, **query).json() == {
        **query,
        "step": 1800,
        "subscriptions": [],
        "shared": [],
        "operator": [],
    }
    assert audit_rows(meter.desk, "read.me.subscriptions.history")
    refused = writer.browser.get(
        "/v1/me/subscriptions/history", params={"since": query["since"], "step": "60"}, extensions={"contract": False}
    )
    assert refused.status_code == 400
    assert refused.json()["error"] == "request_invalid"


FOUR_WINDOWS = [
    window("five_hour", 12.5, "2026-12-04T15:00:00.000Z"),
    window("seven_day", 40, "2026-12-08T09:00:00.000Z"),
    window("weekly:opus", 3, "2026-12-08T09:00:00.000Z"),
    window("weekly:claude-fable-5-2", 61, "2026-12-08T09:00:00.000Z"),
]


def _pages(actor: Actor, query: dict[str, str]) -> list[Any]:
    """Every page of a paged read, from `start` to the page without `next_cursor`."""
    pages: list[Any] = []
    cursor: str | None = history.FIRST
    while cursor is not None:
        response = _history(actor, **query, cursor=cursor)
        assert response.status_code == 200, response.text
        pages.append(response)
        cursor = response.json()["next_cursor"]
    return pages


def test_two_hundred_subscriptions_over_90_days_come_in_pages_the_signed_clients_accept(keys: Keys) -> None:
    """2026-12-04: a user with 200 subscriptions measured for 90 days (the longest range of the web, 6-hour steps:
    the newest sample before the span and 360 in it, 361 per subscription) - far more than the 8 MiB a signed client
    accepts in one answer. Read with `cursor`, every page stays below it and together the pages hold every
    subscription with every sample exactly once, by ID."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    ids = sorted(_further(meter, writer) for _ in range(200))
    step = 21600
    until = datetime.fromtimestamp((int(meter.hub.clock().timestamp()) // step + 1) * step, UTC)
    since = until - timedelta(days=90)
    reading = {
        "fetched_at": format_time(since),
        "device_id": meter.low.id,
        "unreadable": False,
        "windows": FOUR_WINDOWS,
    }
    state = {"usable": True, "binding": "seven_day", "release": None}
    meter.execute(
        "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
        " SELECT c.id, c.owner_id, b, b, %s, %s, %s FROM hub.credential c CROSS JOIN generate_series(%s::timestamptz,"
        " %s::timestamptz, interval '6 hours') b WHERE c.owner_id = %s AND c.kind = 'claude_subscription'",
        Jsonb(reading),
        Jsonb(state),
        Jsonb(state),
        since - timedelta(hours=6),
        until - timedelta(hours=6),
        writer.id,
    )
    query = {"since": format_time(since), "until": format_time(until), "step": str(step)}
    pages = _pages(writer, query)
    assert len(pages) > 1
    assert all(len(page.content) < MAX_RESPONSE_BYTES for page in pages)
    assert sum(len(page.content) for page in pages) > MAX_RESPONSE_BYTES  # one answer would not be accepted
    entries = [entry for page in pages for entry in page.json()["subscriptions"]]
    assert [entry["id"] for entry in entries] == ids
    assert {len(entry["samples"]) for entry in entries} == {361}
    assert all(page.json()["operator"] == [] for page in pages)


def test_a_page_holds_at_least_one_subscription_and_the_token_files_come_first(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pages of `cursor`: a record larger than the room of a page still comes (one per page), the token files of
    the granted organizations only on the first page, a record without a sample in no page; a malformed cursor is
    refused with its pointer."""
    monkeypatch.setattr(history, "PAGE_BYTES", 1)
    meter = keys.bill.meter
    writer = meter.scene.writer
    measured = sorted(_further(meter, writer) for _ in range(3))
    _further(meter, writer)  # never measured: no entry
    keys.bill.platform(keys.issuer)
    _grant_operator_subscriptions(keys)
    since = bucket_start(meter.hub.clock()) - timedelta(hours=1)
    fetched = format_time(since + timedelta(minutes=5))
    for record in measured:
        _reading(meter, writer, record, fetched, window("seven_day", 10))
    _snapshot(keys, fetched, _subscription("seat-a", "usable", fetched_at=fetched))
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1)), "step": "1800"}
    pages = [page.json() for page in _pages(writer, query)]
    assert [[entry["id"] for entry in page["subscriptions"]] for page in pages] == [[record] for record in measured]
    assert [page["next_cursor"] for page in pages] == [*measured[:2], None]
    [org] = pages[0]["operator"]
    assert [item["label"] for item in org["subscriptions"]] == ["seat-a"]
    assert [page["operator"] for page in pages[1:]] == [[], []]
    # after the last measured record: an empty last page
    after = _history(writer, **query, cursor=measured[-1]).json()
    assert (after["subscriptions"], after["next_cursor"], after["operator"]) == ([], None, [])
    # the whole answer without a cursor, as before
    whole = _history(writer, **query).json()
    assert [entry["id"] for entry in whole["subscriptions"]] == measured
    assert "next_cursor" not in whole
    refused = writer.browser.get(
        "/v1/me/subscriptions/history", params={**query, "cursor": "next"}, extensions={"contract": False}
    )
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    with pytest.raises(HubError) as raised:
        history.checked(query["since"], query["until"], "1800", meter.hub.clock(), "NOT-A-UUID")
    assert raised.value.detail == {"pointers": ["/cursor"]}


def test_a_token_file_the_devices_no_longer_list_counts_in_no_point(keys: Keys) -> None:
    """The page lists only the files of the devices' current snapshots: a file measured in the span and then dropped
    from the snapshot is no longer in the answer, so the web and the CLI count the same files."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    keys.bill.platform(keys.issuer)
    _grant_operator_subscriptions(keys)
    since = bucket_start(meter.hub.clock()) - timedelta(hours=1)
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1)), "step": "1800"}
    seat_a = _subscription("seat-a", "usable", fetched_at=format_time(since + timedelta(minutes=5)))
    measured = since + timedelta(minutes=10)
    seat_c = _subscription("seat-c", "usable", fetched_at=format_time(measured))
    _snapshot(keys, format_time(measured), seat_a, seat_c)

    def labels() -> list[str]:
        [org] = _history(writer, **query).json()["operator"]
        return [item["label"] for item in org["subscriptions"]]

    assert labels() == ["seat-a", "seat-c"]
    _snapshot(keys, format_time(since + timedelta(minutes=20)), seat_a)
    assert labels() == ["seat-a"]
    # two devices: B still lists seat-a (read at +5 min), A read it later (+12 min) and then dropped it - the page
    # shows B's read, so A's sample counts no more
    keys.bill.platform(keys.device)
    _snapshot(keys, format_time(since + timedelta(minutes=21)), seat_a, device=keys.device)
    late = _subscription("seat-a", "usable", fetched_at=format_time(since + timedelta(minutes=12)))
    _snapshot(keys, format_time(since + timedelta(minutes=22)), late)

    def reads() -> list[str]:
        [org] = _history(writer, **query).json()["operator"]
        seat = {item["label"]: item for item in org["subscriptions"]}["seat-a"]
        return [sample["entry"]["fetched_at"] for sample in seat["samples"]]

    assert reads() == [late["fetched_at"]]
    _snapshot(keys, format_time(since + timedelta(minutes=23)), seat_c)
    assert reads() == [seat_a["fetched_at"]]


def test_a_read_sample_beats_a_newer_one_never_read_and_the_span_may_end_in_the_future(keys: Keys) -> None:
    """The page keeps the newest read of a label: in a step a sample of a device that never read the file counts only
    without a read one, also before the span. The web and the CLI read up to the end of the step that holds now."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    keys.bill.platform(keys.issuer)
    keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    since = bucket_start(meter.hub.clock()) - timedelta(minutes=30)
    resets = format_time(since + timedelta(minutes=45))
    for start in (since - timedelta(minutes=30), since):
        read = format_time(start + timedelta(minutes=5))
        windows = [window("five_hour", 70, resets)]
        _snapshot(keys, read, _subscription("seat-a", "usable", fetched_at=read, windows=windows))
        # the other device lists the file without having read it, later in the same step
        _snapshot(
            keys, format_time(start + timedelta(minutes=10)), _subscription("seat-a", "usable"), device=keys.device
        )
    until = since + timedelta(hours=1)  # half an hour in the future
    query = {"since": format_time(since), "until": format_time(until), "step": "1800"}
    response = _history(writer, **query)
    assert response.status_code == 200, response.text
    [org] = response.json()["operator"]
    [seat] = org["subscriptions"]
    before, inside = seat["samples"]
    assert [before["at"], inside["at"]] == [
        format_time(since - timedelta(minutes=25)),
        format_time(since + timedelta(minutes=5)),
    ]
    assert inside["entry"]["used_percent"] == 70
    # the 5 hours reset within the span: from then on the entry has no window left that binds
    assert inside["later"] == [
        {
            "from": resets,
            "entry": {**inside["entry"], "used_percent": 0, "fable": {**inside["entry"]["fable"], "used_percent": 0}},
        }
    ]
