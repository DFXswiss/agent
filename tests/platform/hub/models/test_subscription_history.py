"""U-HUB-subscriptions (history, SUB-HISTORY, ADR-091 section 3c): the samples of the course of "net free" - kept from
the `quota` items of a further subscription and of the owner's primary record and from the `operator_quota` snapshots
of a platform device, one per subscription and 5-minute bucket (the newest measurement wins) -, their retention of 90
days (job `subscriptions.prune_history`) and which of them the course of `GET /v1/me/subscriptions/summary` counts
through the rows prepared with them (`agent_hub.subscriptions.stepcourse`): the caller's own records and the token files
the current snapshots of an organization's devices list."""

from __future__ import annotations

import secrets
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.models import quotas
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import history, jobs, stepcourse, summary
from tests.platform.hub.events.support import Json
from tests.platform.hub.kept import history as kept_history
from tests.platform.hub.models.steps_support import drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions, _subscription
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions.outcome_support import all_measured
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
    all_measured(meter.execute)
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
    keys: Keys, user: str, rows: list[summary.Row], orgs: list[str], query: dict[str, str]
) -> tuple[stepcourse.Read, dict[str, list[float | None]]]:
    """What the course reads for `rows`, and per row its figures with the switch "Fable" off."""
    now = keys.hub.clock()
    span = stepcourse.held(_query(query, now), now)
    with keys.hub.pool.connection() as connection:
        found = stepcourse.read(connection, UUID(user), rows, [UUID(org) for org in orgs], span=span, now=now)
    cells = stepcourse.row_cells(found, rows)
    return found, {row.key: cell.general for row, cell in zip(rows, cells, strict=True)}


def _own(keys: Keys, owner: Actor, query: dict[str, str]) -> dict[str, list[float | None]]:
    """Per own record of the caller the figures of the course of `query`; the records of these tests carry no signature
    of their owner, so they are counted as verified ones here."""
    now = keys.hub.clock()
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        rows = summary.read(connection, UUID(owner.id), summary.Query({}, None), platform, now).rows
    own = [replace(row, verdict=summary.VERIFIED) for row in rows if row.source == "record"]
    return _course(keys, owner.id, own, [], query)[1]


def _files(keys: Keys, query: dict[str, str]) -> dict[str, list[float | None]]:
    """Per token file of the organization of the scene that counts, by its label, the figures of the course of `query`;
    a file no device's current snapshot lists has none, whatever samples are kept of it."""
    labels = [str(row[0]) for row in keys.rows("SELECT DISTINCT label FROM hub.operator_sample ORDER BY label")]
    entries = [quotas.operator_entry(_subscription(label, "usable"), keys.hub.clock()) for label in labels]
    rows = [summary.file_row(entry) for entry in entries]
    found, figures = _course(keys, keys.bill.meter.scene.writer.id, rows, [keys.org], query)
    return {label: figures[f"operator:{label}"] for label in found.label_order}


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
        # what is left and the time the page names, by the hub (owner rule 2026-12-10); without a release of the
        # device (`until`) the reset of the fullest window
        "free_percent": 0.0,
        "release_at": soon,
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
    keys.bill.platform(keys.issuer)
    old = format_time(meter.hub.clock() - history.RETENTION - timedelta(minutes=10))
    kept = meter.time(-60)
    for fetched in (old, kept):
        _reading(meter, writer, record, fetched, window("seven_day", 5))
        _snapshot(keys, fetched, _subscription("seat-a", "usable", fetched_at=fetched))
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
    assert jobs.prune_history(keys.hub) == 2
    assert [row[1] for row in _samples(meter, record)] == [parse_time(kept)]
    assert keys.rows("SELECT at FROM hub.operator_sample") == [(parse_time(kept),)]
    assert jobs.prune_history(keys.hub) == 0
    # rule E-66: the pruned samples are kept in row_history (by owner and by device), the reads no longer see them
    [(op, key, _old, kind, sel)] = kept_history(keys.hub.pool, "subscription_sample", "delete")
    assert (op, key["credential_id"], kind, sel) == ("delete", record, "user", writer.id)
    [pruned] = kept_history(keys.hub.pool, "operator_sample", "delete")
    assert (pruned[1]["label"], pruned[3], pruned[4]) == ("seat-a", "device", keys.issuer.id)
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
    newest = "SELECT label FROM hub.operator_newest ORDER BY label"
    assert keys.rows("SELECT label FROM hub.operator_sample ORDER BY label") == [("seat-a",), ("seat-b",)]
    assert keys.rows(newest) == [("seat-a",), ("seat-b",)]
    _snapshot(keys, meter.time(-30), seat_a)
    assert jobs.prune_history(keys.hub) == 1
    assert keys.rows("SELECT label FROM hub.operator_sample ORDER BY label") == [("seat-a",)]
    assert keys.rows(newest) == [("seat-a",)]  # the figures of the sample go with it
    # so do those of a former owner's newest sample, which its record's newer one lets go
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


def test_the_course_counts_the_own_records_and_the_listed_token_files(keys: Keys) -> None:
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    primary, further = _primary(meter, writer), _further(meter, writer)
    theirs = _further(meter, reader)
    keys.bill.platform(keys.issuer)
    clock = meter.hub.clock()
    since = bucket_start(clock) - timedelta(hours=1)

    def seat(label: str, moment: Any, used: int) -> Json:
        return _subscription(label, "usable", fetched_at=format_time(moment), windows=[window("seven_day", used)])

    # two measurements in the first 30-minute step (the newer wins), one in the second; one before the span
    times = [since + timedelta(minutes=5), since + timedelta(minutes=20), since + timedelta(minutes=40)]
    for moment in [since - timedelta(minutes=5), *times]:
        _reading(meter, writer, further, format_time(moment), window("seven_day", moment.minute))
        _reading(meter, reader, theirs, format_time(moment), window("seven_day", 1))
    assert meter.quota(writer.id, window("five_hour", 7), fetched=format_time(times[0])) == ("ok", None)
    # a file only in an old snapshot of the device (no longer listed)
    old = since - timedelta(minutes=50)
    _snapshot(keys, format_time(old), seat("seat-old", old, 1))
    for moment in [since - timedelta(minutes=10), *times]:
        _snapshot(keys, format_time(moment), seat("seat-a", moment, moment.minute))
    # a second platform device lists seat-a (read earlier) and seat-b (read only before the span)
    keys.bill.platform(keys.device)
    second = since - timedelta(minutes=20)
    entries = (seat("seat-a", second, 77), seat("seat-b", since - timedelta(minutes=30), 33))
    _snapshot(keys, format_time(second), *entries, device=keys.device)
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1)), "step": "1800"}
    # never another person's record; the primary one keeps its one sample
    assert _own(keys, writer, query) == {primary: [93.0, 93.0], further: [80.0, 60.0]}
    # seat-a: per step the newest read of both devices; seat-b: the newest sample before the span counts as well
    assert _files(keys, query) == {"seat-a": [80.0, 60.0], "seat-b": [67.0, 67.0]}
    # a device that left the organization is no longer counted
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 100 WHERE org_id = %s AND principal_id = %s",
        keys.org,
        keys.issuer.id,
    )
    assert _files(keys, query) == {"seat-a": [23.0, 23.0], "seat-b": [67.0, 67.0]}
    # a person without records has no course
    assert _own(keys, meter.scene.stranger, query) == {}


def test_a_token_file_the_devices_no_longer_list_counts_in_no_point(keys: Keys) -> None:
    """The page lists only the files of the devices' current snapshots: a file measured in the span and then dropped
    from the snapshot is no longer read, so the course counts the files the page lists."""
    meter = keys.bill.meter
    keys.bill.platform(keys.issuer)
    _grant_operator_subscriptions(keys)
    since = bucket_start(meter.hub.clock()) - timedelta(hours=1)
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1)), "step": "1800"}

    def seat(label: str, minutes: int, used: int) -> Json:
        read = format_time(since + timedelta(minutes=minutes))
        return _subscription(label, "usable", fetched_at=read, windows=[window("seven_day", used)])

    seat_a, seat_c = seat("seat-a", 5, 10), seat("seat-c", 10, 20)
    _snapshot(keys, format_time(since + timedelta(minutes=10)), seat_a, seat_c)
    assert list(_files(keys, query)) == ["seat-a", "seat-c"]
    _snapshot(keys, format_time(since + timedelta(minutes=20)), seat_a)
    assert list(_files(keys, query)) == ["seat-a"]
    # two devices: B still lists seat-a (read at +5 min), A read it later (+12 min) and then dropped it - the page
    # shows B's read, so A's sample counts no more
    keys.bill.platform(keys.device)
    _snapshot(keys, format_time(since + timedelta(minutes=21)), seat_a, device=keys.device)
    _snapshot(keys, format_time(since + timedelta(minutes=22)), seat("seat-a", 12, 30))
    assert _files(keys, query)["seat-a"] == [70.0, 70.0]
    _snapshot(keys, format_time(since + timedelta(minutes=23)), seat_c)
    assert _files(keys, query)["seat-a"] == [90.0, 90.0]


def test_a_read_sample_beats_a_newer_one_never_read_and_the_span_may_end_in_the_future(keys: Keys) -> None:
    """The page keeps the newest read of a label: in a step a sample of a device that never read the file counts only
    without a read one. The step that holds now has the figure of now, so a window that reset meanwhile no longer
    binds in it, without a new sample."""
    meter = keys.bill.meter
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
    assert _files(keys, query) == {"seat-a": [30.0, 30.0]}
    keys.hub.clock.advance(20 * 60)  # the 5 hours have reset: from then on no window is left that binds
    assert _files(keys, query) == {"seat-a": [30.0, 100.0]}
    # what the sample keeps of that reset (`history.file_sample`), from which the prepared rows have it
    [(at, entry)] = keys.rows(
        "SELECT at, entry FROM hub.operator_sample WHERE entry->>'fetched_at' IS NOT NULL AND bucket >= %s", since
    )
    sample = history.file_sample(at, entry, until)
    assert sample["entry"]["used_percent"] == 70
    assert sample["later"] == [
        {
            "from": resets,
            "entry": {
                **sample["entry"],
                "used_percent": 0,
                # what is left, as the hub computes it (owner rule 2026-12-10)
                "free_percent": 100.0,
                "fable": {**sample["entry"]["fable"], "used_percent": 0},
            },
        }
    ]
