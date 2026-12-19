"""U-HUB-subscriptions (the stored course, ADR-091 section 3c as amended 2026-12-19; `agent_hub.subscriptions.course`,
job `subscriptions.courses`): the course of "net free" leaves the request of `GET /v1/me/subscriptions/summary`. A read
of a range asks the job for its course, the job computes it with the rule of the page and stores it, and the route
gives the stored course as it is with its time and whether it is current.

The stored course is the course the code before this change computed inside the request for the same inputs: the same
rows, the same samples, the same time (`_reference`: the reads of the base - the samples of all the caller's records
in one statement, those of the subscriptions of other owners in one, the token files of an organization in one - and
the same `summary.course_charts`), for every range of the page, with the caller's own records, a record named like a
token file, the token files of a granted organization, a subscription of another owner the caller's sessions may use
and the caller's own login of the second agent program."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import MULTI_AGENT
from agent_hub.models.quotas import OPERATOR_DEVICES
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from agent_hub.subscriptions import course, history, jobs, summary
from agent_hub.subscriptions.shared import usable_by
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_summary import (
    NAMED,
    POOL,
    PRIMARY,
    VIEW,
    _operator,
    _record,
    _scene,
    _summary,
    _use,
)
from tests.platform.hub.models.test_subscription_summary_program import PROGRAM, _program_reading, _program_record
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import window

# --- the reads of the base (develop 23f7b0cd), for the reference ---

_FIRST_RECORDS = "SELECT r.id FROM hub.credential r WHERE {which} AND r.kind = 'claude_subscription'"
_FAMILY_LOGINS = (
    "SELECT r.id FROM hub.credential r WHERE r.owner_id = %(user)s AND r.kind = ANY(%(kinds)s) AND r.is_primary"
)
BASE_OWN_SAMPLES = history.RECORD_SAMPLES.replace("{which}", "p.owner_id = %(user)s")
BASE_SHARED_SAMPLES = history.RECORD_SAMPLES.replace("{which}", "p.credential_id = ANY(%(ids)s::uuid[])")
BASE_OWN_BEFORE = history.RECORD_BEFORE.replace("{records}", _FIRST_RECORDS.replace("{which}", "r.owner_id = %(user)s"))
BASE_OWN_BEFORE_FAMILIES = history.RECORD_BEFORE.replace(
    "{records}", _FIRST_RECORDS.replace("{which}", "r.owner_id = %(user)s") + f" UNION ALL {_FAMILY_LOGINS}"
)
BASE_SHARED_BEFORE = history.RECORD_BEFORE.replace(
    "{records}", _FIRST_RECORDS.replace("{which}", "r.id = ANY(%(ids)s::uuid[])")
)
_STEP = history.STEP_OF.format(table="p")
_DEVICES = OPERATOR_DEVICES.replace("%s", "%(org)s")
BASE_OPERATOR_SAMPLES = (
    "SELECT o.label, o.at, o.entry FROM hub.operator_sample o JOIN ("
    f"SELECT DISTINCT ON (p.label, {_STEP}) p.device_id, p.label, p.bucket"
    f" FROM hub.operator_sample p WHERE p.device_id IN ({_DEVICES})"
    f" AND{history.IN_SPAN.format(table='p')}"
    f" AND (p.device_id, p.label) IN (SELECT c.device_id, c.label FROM ({history.CURRENT_FILES}) c)"
    f" ORDER BY p.label, {_STEP}, {history.UNREAD.format(table='p')}, p.at DESC) n"
    " ON o.device_id = n.device_id AND o.label = n.label AND o.bucket = n.bucket ORDER BY o.label, o.at"
)
BASE_OPERATOR_BEFORE = (
    f"SELECT DISTINCT ON (f.label) f.label, b.at, b.entry FROM ({history.CURRENT_FILES}) f"
    " CROSS JOIN LATERAL (SELECT o.at, o.entry FROM hub.operator_sample o WHERE o.device_id = f.device_id"
    " AND o.label = f.label AND o.bucket <= %(since)s AND o.at < %(since)s ORDER BY o.bucket DESC LIMIT 1) b"
    f" ORDER BY f.label, {history.UNREAD.format(table='b')}, b.at DESC"
)

_SAMPLES = """
INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)
SELECT c.id, c.owner_id, b, b, jsonb_build_object('fetched_at', to_char(b AT TIME ZONE 'UTC',
  'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'), 'device_id', %(device)s::text, 'unreadable', false, 'windows', jsonb_build_array(
  jsonb_build_object('window', 'five_hour', 'used_percent', (extract(epoch FROM b)::bigint / 60) %% 97,
  'resets_at', to_char((b + interval '3 hours') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')),
  jsonb_build_object('window', 'seven_day', 'used_percent', (extract(epoch FROM b)::bigint / 600) %% 89,
  'resets_at', to_char((b + interval '5 days') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')))),
  CASE WHEN (extract(epoch FROM b)::bigint / 3600) %% 11 = 0
    THEN jsonb_build_object('usable', false, 'binding', 'five_hour', 'release',
      to_char((b + interval '2 hours') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'))
    ELSE '{"usable": true, "binding": "five_hour", "release": null}'::jsonb END,
  '{"usable": true, "binding": "seven_day", "release": null}'::jsonb
FROM hub.credential c CROSS JOIN generate_series(%(start)s::timestamptz, %(end)s::timestamptz, %(every)s::interval) b
WHERE c.id = ANY(%(ids)s::uuid[])
ON CONFLICT DO NOTHING
"""
"""Samples of the records `ids` every `every` from `start` to `end`, with windows, resets and releases that change."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the outbox handlers of the readings need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _reference(keys: Keys, user: UUID, names: dict[str, str], found: course.Range) -> dict[bool, Any]:
    """The course the code before this change computed inside the request (module docstring), at the hub's time."""
    now = keys.hub.clock()
    span = course.window(found, now)
    programs = keys.hub.config.features.enabled(MULTI_AGENT)
    with keys.hub.pool.connection() as connection, connection.transaction():
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        rows, orgs = summary.rows_of(connection, user, names, platform, now, programs=programs)
        usable = usable_by(connection, user, platform)
        files = []
        for org in orgs:
            params = history._params(span, org=org)
            files.append(
                [
                    row
                    for text in (BASE_OPERATOR_BEFORE, BASE_OPERATOR_SAMPLES)
                    for row in connection.execute(text, params)
                ]
            )
        params = history._params(span, user=user)
        before = BASE_OWN_BEFORE_FAMILIES if programs else BASE_OWN_BEFORE
        records = [row for text in (before, BASE_OWN_SAMPLES) for row in connection.execute(text, params)]
        if usable:
            params = history._params(span, ids=[shared.id for shared in usable])
            records += [
                row for text in (BASE_SHARED_BEFORE, BASE_SHARED_SAMPLES) for row in connection.execute(text, params)
            ]
    at = summary.ms_of(now)
    countable = [row for row in rows if not summary.unverifiable(row)]
    charts = summary.course_charts(
        summary.course_of(records, files, span), countable, summary.lines_of(rows, at), span, at
    )
    # as the hub stores them: JSON
    return {fable: json.loads(json.dumps(chart)) for fable, chart in charts.items()}


def _stored(keys: Keys, user: str, range_id: str) -> tuple[Any, ...]:
    [found] = keys.rows(
        "SELECT since, until, step, computed_at, rows_digest, general, fable FROM hub.subscription_course"
        " WHERE user_id = %s AND range_id = %s",
        user,
        range_id,
    )
    return tuple(found)


def _ask(keys: Keys, user: str, range_id: str) -> tuple[Any, ...] | None:
    found = keys.rows(
        "SELECT names, asked_at, handled_at FROM hub.subscription_course_ask WHERE user_id = %s AND range_id = %s",
        user,
        range_id,
    )
    return tuple(found[0]) if found else None


def _shared(keys: Keys) -> str:
    """A subscription of the reader the writer's sessions may use (ADR-703: released to the scene's organization), with
    its reading and samples."""
    meter = keys.bill.meter
    reader = meter.scene.reader
    record = new_id()
    _record(meter, reader, record)
    _use(meter, reader, record, pool=False, orgs=[keys.org])
    body = {
        **meter.quota_body(reader.id, window("five_hour", 25, meter.time(3600)), fetched=meter.time(-90)),
        "subscription_id": record,
    }
    assert meter.status("quota", body, meter.low) == ("ok", None)
    return record


def test_the_stored_course_is_the_course_of_the_base_for_every_range(keys: Keys) -> None:
    """The job's course of each range equals the base's course of the same rows, samples and time, bit for bit, in both
    variants; the answer gives it as it is, with its time, as current."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    query = _scene(keys)
    _operator(keys, writer.id)
    _program_record(keys)
    later = format_time(keys.hub.clock() + timedelta(hours=2))
    _program_reading(keys, window("five_hour", 40, later), window("seven_day", 20, later))
    shared = _shared(keys)
    clock = keys.hub.clock()
    # 90 days of samples of the caller's records, the second program's login and the shared one (every 2 hours, and
    # every 15 minutes in the last day), the newest before the span of each range too
    ids = [PRIMARY, POOL, NAMED, VIEW, PROGRAM, shared]
    with keys.hub.pool.connection() as connection:
        for start, every in ((clock - timedelta(days=95), "2 hours"), (clock - timedelta(days=1), "15 minutes")):
            params = {"ids": ids, "start": start, "end": clock - timedelta(minutes=20), "every": every}
            connection.execute(_SAMPLES, {**params, "device": meter.low.id})
    names = dict(item.split(":") for item in query["names"].split(","))
    user = UUID(writer.id)
    for range_id, found in course.RANGES.items():
        asked = {**query, "range": range_id, "ahead": str(found.seconds)}
        first = _summary(writer, **asked).json()
        assert first["course"] == {"range": range_id, "as_of": None, "current": False}
        expected = _reference(keys, user, names, found)
        assert jobs.courses(keys.hub) == 1
        since, until, step, computed_at, _digest, general, fable = _stored(keys, writer.id, range_id)
        span = course.window(found, clock)
        assert (since, until, step, computed_at) == (span.since, span.until, found.step, clock)
        assert (general, fable) == (expected[False], expected[True]), range_id
        lines = {(line["category"], line["provider"]) for line in general["lines"]}
        assert lines >= {("workspace", "claude"), ("view", "claude")}, lines
        assert any(value is not None for line in general["lines"] for value in line["values"])
        answer = _summary(writer, **asked).json()
        assert answer["course"] == {"range": range_id, "as_of": format_time(clock), "current": True}
        assert (answer["general"]["history"], answer["fable"]["history"]) == (expected[False], expected[True])


def test_a_read_asks_once_and_the_job_answers_every_ask(keys: Keys) -> None:
    """A read whose course is missing or not current asks the job for it with the keys of its names; another read
    while that ask waits writes nothing, one with other keys asks again. The job handles the asks oldest first and marks
    each handled at the time of its course; an ask made after that time stays due. A course is current only for the
    window that holds now and the rows it was computed from: a new reading, the next step or other keys make it old,
    and the read asks again."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    query = _scene(keys)
    _operator(keys, writer.id)
    asked = {**query, "range": "1h"}
    assert _ask(keys, writer.id, "1h") is None
    _summary(writer, **asked)
    names, at, handled = _ask(keys, writer.id, "1h") or ()
    assert (names, at, handled) == (dict(item.split(":") for item in query["names"].split(",")), keys.hub.clock(), None)
    # a second read while the ask waits writes nothing
    keys.hub.clock.advance(1)
    _summary(writer, **asked)
    assert _ask(keys, writer.id, "1h") == (names, at, None)
    # other keys of the names: a new ask with them
    _summary(writer, range="1h")
    other = _ask(keys, writer.id, "1h")
    assert other is not None
    assert (other[0], other[1]) == ({}, keys.hub.clock())
    _summary(writer, **asked)
    assert jobs.courses(keys.hub) == 1
    assert jobs.courses(keys.hub) == 0  # handled: nothing due
    [(handled_at,)] = keys.rows("SELECT handled_at FROM hub.subscription_course_ask WHERE user_id = %s", writer.id)
    assert handled_at == keys.hub.clock()
    current = _summary(writer, **asked).json()
    assert current["course"]["current"] is True
    # a read of the current course writes nothing
    before = _ask(keys, writer.id, "1h")
    keys.hub.clock.advance(1)
    assert _summary(writer, **asked).json()["course"]["current"] is True
    assert _ask(keys, writer.id, "1h") == before
    # a new record: other rows, not current, asked again; the stored course stays what it is until the job replaces it
    _record(meter, writer, new_id())
    stale = _summary(writer, **asked).json()
    assert stale["course"] == {**current["course"], "current": False}
    assert stale["general"]["history"] == current["general"]["history"]
    assert jobs.courses(keys.hub) == 1
    assert _summary(writer, **asked).json()["course"]["current"] is True
    # the next step of the range: not current
    keys.hub.clock.advance(300)
    assert _summary(writer, **asked).json()["course"]["current"] is False
    # an ask made after the time of the course stays due (the job's time is that of its start)
    keys.execute(
        "UPDATE hub.subscription_course_ask SET asked_at = %s WHERE user_id = %s",
        keys.hub.clock() + timedelta(seconds=5),
        writer.id,
    )
    assert jobs.courses(keys.hub) == 1
    assert jobs.courses(keys.hub) == 1
    keys.hub.clock.advance(10)
    assert jobs.courses(keys.hub) == 1
    assert jobs.courses(keys.hub) == 0


def test_a_pass_takes_the_oldest_asks_and_stops_in_time(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass takes at most `ASKS_PER_PASS` asks, oldest first, and starts none after `PASS_SECONDS`: the rest waits
    for the next pass. Without an ask a pass reads nothing else."""
    meter = keys.bill.meter
    assert jobs.courses(keys.hub) == 0
    for actor in (meter.scene.writer, meter.scene.reader, meter.scene.stranger):
        _summary(actor, range="5h")
        keys.hub.clock.advance(1)
    monkeypatch.setattr(jobs, "ASKS_PER_PASS", 2)
    assert jobs.courses(keys.hub) == 2
    assert keys.rows("SELECT count(*) FROM hub.subscription_course") == [(2,)]
    # the third ask is the newest: it was left for the next pass
    assert keys.rows("SELECT user_id::text FROM hub.subscription_course ORDER BY 1") == sorted(
        [(meter.scene.writer.id,), (meter.scene.reader.id,)]
    )
    ticks = iter([0.0, jobs.PASS_SECONDS])
    monkeypatch.setattr(jobs, "monotonic", lambda: next(ticks))
    keys.hub.clock.advance(300)
    for actor in (meter.scene.writer, meter.scene.reader):
        _summary(actor, range="5h")
    # the pass's time is up before its first ask
    assert jobs.courses(keys.hub) == 0
    monkeypatch.undo()
    assert jobs.courses(keys.hub) == 3
    assert [job.name for job in jobs.JOBS] == ["subscriptions.prune_history", "subscriptions.courses"]
    assert (jobs.JOBS[1].interval_seconds, jobs.JOBS[1].initial_delay_seconds) == (jobs.COURSE_SECONDS, 5.0)


def test_the_ranges_their_windows_and_the_spans_of_older_clients() -> None:
    now = summary.EPOCH + timedelta(milliseconds=1_764_331_627_123)  # 2025-11-28T12:07:07.123Z
    hour = course.window(course.RANGES["1h"], now)
    # it ends with the step that holds now and starts one step before the range
    assert (format_time(hour.since), format_time(hour.until), hour.step) == (
        "2025-11-28T11:05:00.000Z",
        "2025-11-28T12:10:00.000Z",
        300,
    )
    days = course.window(course.RANGES["90d"], now)
    assert (days.until - days.since, days.step) == (timedelta(days=90, hours=6), 21_600)
    assert format_time(days.until) == "2025-11-28T18:00:00.000Z"
    for found in course.RANGES.values():
        span = course.window(found, now)
        assert course.matching(span) == found
        assert (
            course.matching(history.Query(span.since + timedelta(seconds=found.step), span.until, found.step)) == found
        )
        assert history.checked(format_time(span.since), format_time(span.until), str(found.step), span.until) == span
    # a record's samples are chosen by their buckets: only in a span that starts on a bucket and steps in whole ones
    odd = history.Query(hour.since + timedelta(milliseconds=1), hour.until, 300)
    assert (history.aligned(hour), history.aligned(odd), history.aligned(history.Query(hour.since, hour.until, 450))) == (
        True,
        False,
        False,
    )
    with pytest.raises(ValueError, match="5-minute bucket"):
        history.record_rows(cast(Any, None), "record", UUID(int=1), UUID(int=2), odd)
    with pytest.raises(HubError) as raised:
        course.matching(history.Query(hour.since, hour.until, 600))
    assert raised.value.detail == {"pointers": ["/step"]}
    with pytest.raises(HubError) as raised:
        course.by_id("2h")
    assert raised.value.detail == {"pointers": ["/range"]}


def test_the_digest_follows_what_the_course_depends_on() -> None:
    """`digest` changes with every row that counts, its key, source, category, provider, verdict, name key and the time
    of its newest reading, and with their order; a row that does not verify is in no figure and changes nothing."""
    reading = summary.Reading(1_000, False, ())
    base = summary.Row(
        key="a",
        source="record",
        category="workspace",
        verdict="verified",
        reading=reading,
        usage=None,
        fable_usage=None,
        fable_windows=None,
        name=None,
        entry=None,
    )
    other = summary.Row(**{**base.__dict__, "key": "b"})
    digest = course.digest([base, other])
    assert len(digest) == 64
    assert course.digest([base, other]) == digest
    assert course.digest([other, base]) != digest
    unverifiable = summary.Row(**{**base.__dict__, "key": "c", "verdict": "unverifiable"})
    assert course.digest([base, other, unverifiable]) == digest
    changes = (
        {"key": "z"},
        {"source": "shared"},
        {"category": "view"},
        {"provider": "openai"},
        {"name": "0123456789abcdef"},
        {"reading": summary.Reading(2_000, False, ())},
        {"reading": None},
        {"usage": summary.Usage("usable", None, None)},
    )
    found = [course.digest([summary.Row(**{**base.__dict__, **change}), other]) for change in changes]
    # every change but the state (the course takes the states of the samples) makes another digest
    assert all(item != digest for item in found[:-1])
    assert found[-1] == digest


def test_a_course_is_the_callers_own_and_the_table_takes_only_a_range_of_the_page(keys: Keys) -> None:
    """A stored course of another user is never read: the caller without one has none and asks for it. The table takes
    only a range of the page."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    _summary(writer, range="24h")
    assert jobs.courses(keys.hub) == 1
    answer = _summary(reader, range="24h").json()
    assert (answer["course"], answer["general"]["history"]) == ({"range": "24h", "as_of": None, "current": False}, None)
    with keys.hub.pool.connection() as connection:
        rows, _orgs = summary.rows_of(connection, UUID(reader.id), {}, None, keys.hub.clock())
        status = course.status(
            connection, UUID(reader.id), course.RANGES["24h"], names={}, rows=rows, now=keys.hub.clock()
        )
    assert (status.stored, status.current) == (None, False)
    # a stored course is what the job wrote: a malformed one is refused by the table
    with pytest.raises(Exception, match="subscription_course"):
        keys.execute(
            "INSERT INTO hub.subscription_course (user_id, range_id, since, until, step, computed_at, rows_digest,"
            " general, fable) VALUES (%s, '2h', now(), now() + interval '1 hour', 300, now(), %s, %s, %s)",
            reader.id,
            "0" * 64,
            Jsonb({}),
            Jsonb({}),
        )
