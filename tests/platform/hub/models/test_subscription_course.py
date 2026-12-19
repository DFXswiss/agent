"""U-HUB-subscriptions (the stored course, ADR-091 section 3c as amended 2026-12-19; `agent_hub.subscriptions.course`,
job `subscriptions.courses`): the course of "net free" leaves the request of `GET /v1/me/subscriptions/summary`. The job
keeps the course of every range for each user who read the page lately (the read log's rows), computes it with the rule
of the page and stores it with normal, durable commits; the route only reads it and gives it as it is with its time and
whether it is current - it writes nothing.

The stored course is the course the code before this change computed inside the request for the same inputs: the same
rows, the same samples, the same time (`_reference`: the reads of the base - the samples of all the caller's records
in one statement, those of the subscriptions of other owners in one, the token files of an organization in one - and
the same `summary.course_charts`), for every range of the page, with the caller's own records, the token files of a
granted organization, a subscription of another owner the caller's sessions may use and the caller's own login of the
second agent program; and for a read with the keys of the names, whose record named like a token file takes the file's
measurements and whose file leaves the course, the course the base computed with those keys (`course.fold`)."""

from __future__ import annotations

import json
import math
import zlib
from array import array
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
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

SUMMARY_ROUTE = "/v1/me/subscriptions/summary"
EVERY = len(course.RANGES)
"""A pass computes every range of a reader without a course."""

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
SELECT c.id, c.owner_id, to_timestamp(floor(extract(epoch FROM b) / 300) * 300), b,
  jsonb_build_object('fetched_at', to_char(b AT TIME ZONE 'UTC',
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
FROM hub.credential c CROSS JOIN LATERAL (SELECT to_timestamp(floor(extract(epoch FROM g) / 300) * 300)
  + %(into)s::interval AS b FROM generate_series(%(start)s::timestamptz, %(end)s::timestamptz, %(every)s::interval) g) t
WHERE c.id = ANY(%(ids)s::uuid[])
ON CONFLICT DO NOTHING
"""
"""Samples of the records `ids` every `every` from `start` to `end`, each `into` after the start of its 5-minute bucket,
with windows, resets and releases that change; each in the bucket of its time (`bucket_start`), as the hub writes
them."""
_SERIES = (
    # (from now, every, into): 90 days every 2 hours 7 s into their bucket; an hour later at 299.9 s, the end of their
    # bucket; 30 minutes later 0.1 s before the next bucket, so also just before every step boundary; the last day every
    # 15 minutes at the start of the bucket
    (timedelta(days=95), "2 hours", "7 seconds"),
    (timedelta(days=95, hours=-1), "2 hours", "299.9 seconds"),
    (timedelta(days=95, minutes=-30), "2 hours", "-0.1 seconds"),
    (timedelta(days=1), "15 minutes", "0 seconds"),
)


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the outbox handlers of the readings need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _reference(keys: Keys, user: UUID, names: dict[str, str], found: course.Range) -> dict[bool, Any]:
    """The course the code before this change computed inside the request (module docstring), at the hub's time, with
    the keys of the names `names`."""
    now = keys.hub.clock()
    span = course.window(found, now)
    programs = keys.hub.config.features.enabled(MULTI_AGENT)
    with keys.hub.pool.connection() as connection, connection.transaction():
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        read = summary.rows_of(connection, user, names, platform, now, programs=programs)
        usable = usable_by(connection, user, platform)
        files = []
        for org in read.orgs:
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
    rows = read.named
    at = summary.ms_of(now)
    countable = [row for row in rows if not summary.unverifiable(row)]
    charts = summary.course_charts(
        summary.course_of(records, files, span), countable, summary.lines_of(rows, at), span, at
    )
    # as the hub stores them: JSON
    return {fable: json.loads(json.dumps(chart)) for fable, chart in charts.items()}


def _align(keys: Keys) -> None:
    """The hub's clock 1 s after the start of a step of every range (a multiple of 6 hours), so a test knows which
    windows move when."""
    seconds = (keys.hub.clock() - summary.EPOCH).total_seconds()
    keys.hub.clock.advance(21_600 - seconds % 21_600 + 1)


def _stored(keys: Keys, user: str, range_id: str) -> tuple[Any, ...]:
    [found] = keys.rows(
        "SELECT since, until, step, computed_at, rows_digest, general, fable, parts IS NOT NULL"
        " FROM hub.subscription_course WHERE user_id = %s AND range_id = %s",
        user,
        range_id,
    )
    return tuple(found)


def _failures(keys: Keys, user: str, range_id: str) -> list[tuple[Any, ...]]:
    return keys.rows(
        "SELECT failures, failed_at FROM hub.subscription_course_failure WHERE user_id = %s AND range_id = %s",
        user,
        range_id,
    )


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
    variants; the answer gives it as it is, with its time, as current. A read with the keys of the names gets the
    base's course with those keys: the record named like a token file takes the file's measurements and the file
    leaves the course (`course.fold`)."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    query = _scene(keys)
    _operator(keys, writer.id)
    _program_record(keys)
    later = format_time(keys.hub.clock() + timedelta(hours=2))
    _program_reading(keys, window("five_hour", 40, later), window("seven_day", 20, later))
    shared = _shared(keys)
    clock = keys.hub.clock()
    # 90 days of samples of the caller's records but the one named like a token file, the second program's login and
    # the shared one (`_SERIES`), the newest before the span of each range too
    ids = [PRIMARY, POOL, VIEW, PROGRAM, shared]
    with keys.hub.pool.connection() as connection:
        for back, every, into in _SERIES:
            params = {"ids": ids, "start": clock - back, "end": clock - timedelta(minutes=20), "every": every}
            connection.execute(_SAMPLES, {**params, "into": into, "device": meter.low.id})
        # the record named like a token file has samples of its own only in the last 12 hours: before them it takes the
        # file's with the keys of the names
        params = {"ids": [NAMED], "start": clock - timedelta(hours=12), "end": clock - timedelta(minutes=20)}
        connection.execute(_SAMPLES, {**params, "every": "15 minutes", "into": "3 seconds", "device": meter.low.id})
    # every sample lies in the bucket of its time (`bucket_start`), many at its very end
    [(late, inside)] = keys.rows(
        "SELECT count(*) FILTER (WHERE at - bucket >= interval '299 seconds'),"
        " bool_and(at >= bucket AND at < bucket + interval '5 minutes') FROM hub.subscription_sample"
        " WHERE credential_id = %s",
        PRIMARY,
    )
    assert (late > 1000, inside) == (True, True)
    names = dict(item.split(":") for item in query["names"].split(","))
    user = UUID(writer.id)
    first = _summary(writer, **query).json()
    assert first["course"] == {"range": "1h", "as_of": None, "current": False, "failed": False}
    # the read is the job's reason: one pass computes every range of the reader
    assert jobs.courses(keys.hub) == EVERY
    folded = 0
    for range_id, found in course.RANGES.items():
        plain = _reference(keys, user, {}, found)
        since, until, step, computed_at, _digest, general, fable, has_parts = _stored(keys, writer.id, range_id)
        span = course.window(found, clock)
        assert (since, until, step, computed_at, has_parts) == (span.since, span.until, found.step, clock, True)
        assert (general, fable) == (plain[False], plain[True]), range_id
        lines = {(line["category"], line["provider"]) for line in general["lines"]}
        assert lines >= {("workspace", "claude"), ("view", "claude")}, lines
        assert any(value is not None for line in general["lines"] for value in line["values"])
        unnamed = _summary(writer, range=range_id).json()
        assert unnamed["course"] == {"range": range_id, "as_of": format_time(clock), "current": True, "failed": False}
        assert (unnamed["general"]["history"], unnamed["fable"]["history"]) == (plain[False], plain[True])
        expected = _reference(keys, user, names, found)
        answer = _summary(writer, **{**query, "range": range_id, "ahead": str(found.seconds)}).json()
        assert answer["course"] == unnamed["course"]
        assert (answer["general"]["history"], answer["fable"]["history"]) == (expected[False], expected[True]), range_id
        # the keys fold, from the parts: the file leaves and the record takes the file's samples before its own
        [(parts,)] = keys.rows(
            "SELECT parts FROM hub.subscription_course WHERE user_id = %s AND range_id = %s", writer.id, range_id
        )
        assert course.fold(course.unpack(bytes(parts)), names, general, summary.CATEGORIES) is not None
        folded += expected != plain
    # the folded course is another one than the course without the keys: at least where the record's own samples are
    assert folded >= 3


def test_the_route_writes_nothing(keys: Keys) -> None:
    """The read of the route - with or without a stored course, current or not, with the keys of the names - assigns
    no transaction ID: it writes nothing, so its commit waits for no flush. The course's commits are normal, durable
    ones: no transaction of the route or the job changes `synchronous_commit`."""

    def setting(connection: Any) -> str:
        return str(connection.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()[0])

    meter = keys.bill.meter
    writer = meter.scene.writer
    query = _scene(keys)
    _operator(keys, writer.id)
    user, found = UUID(writer.id), course.RANGES["1h"]
    asked = summary.checked({**query, "range": found.id}, keys.hub.clock())

    def read() -> summary.Inputs:
        with keys.hub.pool.connection() as connection, connection.transaction():
            platform = platform_state(connection, keys.hub.config.platform_root_key)
            inputs = summary.read(connection, user, asked, platform, keys.hub.clock())
            [(assigned,)] = connection.execute("SELECT pg_catalog.txid_current_if_assigned()").fetchall()
            assert (assigned, setting(connection)) == (None, "on")
            return inputs

    assert read().course == course.Status(found, None, False, failed=False)
    _summary(writer, **query)
    assert jobs.courses(keys.hub) == EVERY
    current = read().course
    assert current is not None
    assert (current.current, current.stored is not None and current.stored.parts is not None) == (True, True)
    # not current: a new record
    _record(meter, writer, new_id())
    stale = read().course
    assert (stale is not None and stale.current, stale is not None and stale.stored) == (False, current.stored)
    # the job's store keeps the setting too
    with keys.hub.pool.connection() as connection, connection.transaction():
        charts = {False: course.empty(found, keys.hub.clock()), True: course.empty(found, keys.hub.clock())}
        course.store(
            connection,
            user,
            found,
            course.window(found, keys.hub.clock()),
            computed_at=keys.hub.clock(),
            rows_digest="0" * 64,
            charts=charts,
            parts=None,
        )
        assert setting(connection) == "on"
    source = "\n".join(Path(str(module.__file__)).read_text() for module in (summary, course, jobs))
    assert "synchronous_commit" not in source


def test_the_job_keeps_the_course_of_every_recent_reader(keys: Keys) -> None:
    """The job decides from the database alone: every user with a read of the page in the last `READ_SECONDS`. A range
    is due when its course is missing or its window moved, or when the reader's rows changed and the course is at
    least `REFRESH_SECONDS` old; a course is current only for the window that holds now and the rows it was computed
    from. A reader whose last read is older is not kept any more; a read of another user changes nothing of it."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    _align(keys)
    _record(meter, writer, PRIMARY, primary=True)
    assert jobs.courses(keys.hub) == 0  # nobody read the page
    _summary(writer, range="1h")
    assert jobs.courses(keys.hub) == EVERY
    assert jobs.courses(keys.hub) == 0  # all current
    assert keys.rows("SELECT count(*) FROM hub.subscription_course WHERE user_id = %s", reader.id) == [(0,)]
    current = _summary(writer, range="7d").json()
    assert current["course"]["current"] is True
    # a new record: other rows, not current; the stored course stays what it is until it is old enough
    _record(meter, writer, new_id())
    stale = _summary(writer, range="7d").json()
    assert stale["course"] == {**current["course"], "current": False}
    assert stale["general"]["history"] == current["general"]["history"]
    # the next step of the ranges in 5-minute steps: they are due by their window; the others are too young
    keys.hub.clock.advance(course.REFRESH_SECONDS - 1)
    assert jobs.courses(keys.hub) == 3
    # old enough: the others are due by their rows
    keys.hub.clock.advance(1)
    assert jobs.courses(keys.hub) == 3
    assert jobs.courses(keys.hub) == 0
    assert _summary(writer, range="7d", variant="general").json()["course"]["current"] is True
    # the next step of the ranges of 5 minutes: only they are due
    keys.hub.clock.advance(300)
    assert _summary(writer, range="30d").json()["course"]["current"] is True
    assert _summary(writer, range="1h", variant="general").json()["course"]["current"] is False
    assert jobs.courses(keys.hub) == 3
    # the last read is older than `READ_SECONDS`: the job keeps the course no longer
    keys.hub.clock.advance(course.READ_SECONDS + 1)
    assert jobs.courses(keys.hub) == 0
    assert keys.rows("SELECT count(*) FROM hub.subscription_course WHERE user_id = %s", writer.id) == [(EVERY,)]


def test_a_pass_serves_the_readers_without_a_course_first_and_stops_in_time(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass serves the readers without a course first, then by their oldest course, and starts none after
    `PASS_SECONDS`: the rest waits for the next pass."""
    meter = keys.bill.meter
    writer, reader, stranger = meter.scene.writer, meter.scene.reader, meter.scene.stranger
    _align(keys)
    _summary(writer, range="5h")
    assert jobs.courses(keys.hub) == EVERY
    keys.hub.clock.advance(300)
    for actor in (reader, stranger):
        _summary(actor, range="5h")
    served: list[str] = []
    real = jobs.keep

    def keep(context: Any, found: course.Reader, platform: Any) -> int:
        served.append(str(found.user))
        return real(context, found, platform)

    monkeypatch.setattr(jobs, "keep", keep)
    ticks = iter([0.0, 0.0, 0.0, jobs.PASS_SECONDS])
    monkeypatch.setattr(jobs, "monotonic", lambda: next(ticks))
    # the pass's time is up before the third reader
    assert jobs.courses(keys.hub) == 2 * EVERY
    assert sorted(served) == sorted([reader.id, stranger.id])
    monkeypatch.setattr(jobs, "monotonic", lambda: 0.0)
    served.clear()
    assert jobs.courses(keys.hub) == 3  # the writer's courses of 5-minute steps
    assert (served[0], sorted(served)) == (writer.id, sorted([writer.id, reader.id, stranger.id]))
    assert [job.name for job in jobs.JOBS] == ["subscriptions.prune_history", "subscriptions.courses"]
    assert (jobs.JOBS[1].interval_seconds, jobs.JOBS[1].initial_delay_seconds) == (jobs.COURSE_SECONDS, 5.0)


def test_a_client_of_an_older_release_asks_with_its_span_and_always_gets_a_course(keys: Keys) -> None:
    """The web client and the agent tool of an older release ask with the window of a range (the web with its lead step,
    the tool without): they get the stored course of that range - and while none is stored the steps of its window
    without a line, since that tool refused an answer without a course."""
    writer = keys.bill.meter.scene.writer
    _record(keys.bill.meter, writer, PRIMARY, primary=True)
    now = keys.hub.clock()
    span = course.window(course.RANGES["90d"], now)
    tool = {
        "since": format_time(span.since + timedelta(hours=6)),
        "until": format_time(span.until),
        "step": "21600",
    }
    web = {**tool, "since": format_time(span.since), "ahead": "7776000"}
    for query in (tool, web):
        answer = _summary(writer, **query).json()
        assert answer["course"] == {"range": "90d", "as_of": None, "current": False, "failed": False}
        for variant in ("general", "fable"):
            empty = answer[variant]["history"]
            assert (empty["since"], empty["until"], empty["step"], empty["lines"]) == (
                format_time(span.since),
                format_time(span.until),
                21600,
                [],
            )
            assert len(empty["x"]) == 361
            assert empty["x"][:2] == [format_time(span.since), format_time(span.since + timedelta(hours=6))]
    assert jobs.courses(keys.hub) == EVERY
    stored = _summary(writer, **tool).json()
    assert stored["course"]["current"] is True
    assert stored["general"]["history"] == _summary(writer, range="90d").json()["general"]["history"]
    # a range and a span at once, or a span of no range, are refused
    for refused in ({**tool, "range": "90d"}, {**tool, "step": "7200"}):
        response = writer.browser.get(SUMMARY_ROUTE, params=refused, extensions={"contract": False})
        assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_a_removed_account_gets_no_course_and_no_failure(keys: Keys) -> None:
    """The job stores a course or a failure only while the user is there (`course.STORE`, `course.FAILED`); the key to
    the principal deletes them with it."""
    found = course.RANGES["24h"]
    now = keys.hub.clock()
    gone = UUID(new_id())
    charts = {False: course.empty(found, now), True: course.empty(found, now)}
    with keys.hub.pool.connection() as connection, connection.transaction():
        course.store(
            connection,
            gone,
            found,
            course.window(found, now),
            computed_at=now,
            rows_digest="0" * 64,
            charts=charts,
            parts=None,
        )
        course.failed(connection, gone, found, now)
    assert keys.rows("SELECT count(*) FROM hub.subscription_course WHERE user_id = %s", str(gone)) == [(0,)]
    assert keys.rows("SELECT count(*) FROM hub.subscription_course_failure WHERE user_id = %s", str(gone)) == [(0,)]
    [(rule,)] = keys.rows(
        "SELECT string_agg(confdeltype::text, '' ORDER BY conrelid::regclass::text) FROM pg_catalog.pg_constraint"
        " WHERE contype = 'f' AND conrelid IN ('hub.subscription_course'::regclass,"
        " 'hub.subscription_course_failure'::regclass)"
    )
    assert rule == "cc"


def test_a_course_that_fails_waits_and_holds_up_no_other(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A computation that fails is logged and counted, and the other ranges and readers are computed in the same pass.
    The failed range waits `RETRY_SECONDS` before the next try, twice as long after each further failure, at most
    `RETRY_MAX_SECONDS`; the answer says so; its course sets the failures back to 0."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    _align(keys)
    _summary(writer, range="7d")
    _summary(reader, range="7d")
    real = jobs.compute
    tried: list[tuple[str, str]] = []

    def failing(context: Any, user: UUID, found: course.Range, rows: summary.Rows) -> None:
        tried.append((str(user), found.id))
        if str(user) == writer.id and found.id == "7d":
            raise RuntimeError("the database went away")
        real(context, user, found, rows)

    monkeypatch.setattr(jobs, "compute", failing)
    assert jobs.courses(keys.hub) == 2 * EVERY - 1
    assert "the course of a range failed" in caplog.text
    assert [failures for failures, _at in _failures(keys, writer.id, "7d")] == [1]
    assert _failures(keys, reader.id, "7d") == []
    # the answer says so: no course and its computation failed (the page stops reading every 15 s)
    assert _summary(writer, range="7d", variant="general").json()["course"] == {
        "range": "7d",
        "as_of": None,
        "current": False,
        "failed": True,
    }
    # within its wait the failed range is not tried
    keys.hub.clock.advance(course.RETRY_SECONDS - 1)
    tried.clear()
    assert jobs.courses(keys.hub) == 0
    assert tried == []
    # after its wait it is tried again; the next wait is twice as long
    keys.hub.clock.advance(1)
    assert jobs.courses(keys.hub) == 0
    assert tried == [(writer.id, "7d")]
    assert [failures for failures, _at in _failures(keys, writer.id, "7d")] == [2]
    keys.hub.clock.advance(2 * course.RETRY_SECONDS - 1)
    assert jobs.courses(keys.hub) == 0
    keys.hub.clock.advance(1)
    monkeypatch.undo()
    assert jobs.courses(keys.hub) == 1
    assert _failures(keys, writer.id, "7d") == [(0, keys.hub.clock() - timedelta(seconds=2 * course.RETRY_SECONDS))]
    assert _summary(writer, range="7d", variant="fable").json()["course"]["failed"] is False
    # a range that failed very often waits `RETRY_MAX_SECONDS` (the power never overflows)
    assert course.RETRY_SECONDS * 2 ** (course.DOUBLINGS - 1) >= course.RETRY_MAX_SECONDS
    now = keys.hub.clock()
    often = course.Failure(now - timedelta(seconds=course.RETRY_MAX_SECONDS - 1), 5000)
    assert course.waited(often, now) is False
    assert course.waited(often, now + timedelta(seconds=1)) is True
    assert course.waited(None, now) is True
    assert course.waited(course.Failure(now, 0), now) is True


def test_a_reader_whose_rows_cannot_be_read_holds_up_no_other(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed read of a reader's rows is logged, and the other readers of the pass are computed; the reader is tried
    again in the next pass."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    _summary(writer, range="1h")
    _summary(reader, range="1h")
    real = summary.rows_of

    def failing(connection: Any, user: UUID, *args: Any, **kwargs: Any) -> summary.Rows:
        if str(user) == writer.id:
            raise RuntimeError("the database went away")
        return real(connection, user, *args, **kwargs)

    monkeypatch.setattr(summary, "rows_of", failing)
    assert jobs.courses(keys.hub) == EVERY
    assert "the rows of a reader could not be read" in caplog.text
    assert keys.rows("SELECT DISTINCT user_id::text FROM hub.subscription_course") == [(reader.id,)]
    monkeypatch.undo()
    assert jobs.courses(keys.hub) == EVERY


def test_the_job_rests_after_each_bit_of_work() -> None:
    """`Pace`: after `WORK_SECONDS` of work the job sleeps `REST_SECONDS`, and counts its work anew from then on."""
    clock = iter([0.0, 0.001, 0.002, 0.012, 0.013, 0.0145, 0.0245])
    slept: list[float] = []
    pace = jobs.Pace(clock=lambda: next(clock), sleep=slept.append)
    pace()  # 1 ms of work: no rest
    assert slept == []
    pace()  # 2 ms: rest, then the work counts from 12 ms on
    assert slept == [jobs.REST_SECONDS]
    pace()  # 1 ms since then
    assert slept == [jobs.REST_SECONDS]
    pace()  # 2.5 ms
    assert slept == [jobs.REST_SECONDS, jobs.REST_SECONDS]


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
    assert (
        history.aligned(hour),
        history.aligned(odd),
        history.aligned(history.Query(hour.since, hour.until, 450)),
    ) == (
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
    """`digest` changes with every row that counts, its key, source, category, provider, verdict and the time of its
    newest reading, and with their order; a row that does not verify is in no figure and changes nothing, and the key
    of a name (never in the rows the job reads) changes nothing either."""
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
        {"reading": summary.Reading(2_000, False, ())},
        {"reading": None},
        {"usage": summary.Usage("usable", None, None)},
        {"name": "0123456789abcdef"},
    )
    found = [course.digest([summary.Row(**{**base.__dict__, **change}), other]) for change in changes]
    # every change but the state (the course takes the states of the samples) and the name makes another digest
    assert all(item != digest for item in found[:-2])
    assert found[-2:] == [digest, digest]


def _parts(rows: list[course.PartRow], labels: list[str], steps: int, values: list[float], flags: list[int]) -> Any:
    return course.Parts(
        tuple(rows),
        tuple(labels),
        steps,
        {False: array("d", values), True: array("d", [value * 2 for value in values])},
        bytes(flags),
    )


def test_the_parts_keep_every_figure_and_fold_as_the_rows_fold() -> None:
    """`pack` and `unpack` keep every figure bit for bit (NaN for none) and every flag; `fold` folds nothing without a
    record named like a token file of the parts (None: the stored chart is the read's), drops a named file's row and
    lets the record take the file's figure and flag in each step without a sample of its own; a line is null in a step
    none of its rows was measured fresh in, and a line left without rows leaves the chart."""
    fresh, sampled = course.FRESH, course.SAMPLED
    record = course.PartRow(course.RECORD, "r1", "view", "claude")
    file = course.PartRow(course.FILE, "k1", "workspace", "claude")
    other = course.PartRow(course.OTHER, None, "workspace", "openai")
    nan = math.nan
    # two steps; per step the record, the file, the other row, then the label `k1`
    parts = _parts(
        [record, file, other],
        ["k1"],
        2,
        [nan, 40.0, 0.1, 40.0, 10.0, 50.0, nan, 50.0],
        [0, fresh | sampled, fresh | sampled, fresh | sampled, fresh | sampled, sampled, 0, sampled],
    )
    back = course.unpack(course.pack(parts))
    assert (back.rows, back.labels, back.steps, back.flags) == (parts.rows, parts.labels, 2, parts.flags)
    for fable in (False, True):
        assert [
            (math.isnan(a) and math.isnan(b)) or a == b
            for a, b in zip(back.values[fable], parts.values[fable], strict=True)
        ] == [True] * 8
    chart = {"since": "s", "until": "u", "step": 300, "x": ["a", "b"]}
    assert course.fold(back, {}, chart, ("workspace", "view")) is None
    assert course.fold(back, {"r1": "other-key"}, chart, ("workspace", "view")) is None
    folded = course.fold(back, {"r1": "k1"}, chart, ("workspace", "view"))
    assert folded is not None
    # the file left, and its line with it; the record took the file's figure and flag in the first step (no sample of
    # its own) and kept its own in the second
    assert folded[False]["lines"] == [
        {"category": "workspace", "provider": "openai", "values": [0.1, None]},
        {"category": "view", "provider": "claude", "values": [40.0, 10.0]},
    ]
    assert folded[True]["lines"][1]["values"] == [80.0, 20.0]
    assert (folded[False]["since"], folded[False]["x"]) == ("s", ["a", "b"])
    unfolded = course.combine(back, range(3), {}, chart, ("workspace", "view"))
    assert unfolded[False]["lines"] == [
        {"category": "workspace", "provider": "claude", "values": [40.0, None]},
        {"category": "workspace", "provider": "openai", "values": [0.1, None]},
        {"category": "view", "provider": "claude", "values": [None, 10.0]},
    ]
    with pytest.raises(ValueError, match="the figures do not fit"):
        course.pack(_parts([record], [], 2, [1.0], [0, 0]))
    with pytest.raises(ValueError, match="the flags do not fit"):
        course.pack(_parts([record], [], 2, [1.0, 2.0], [0]))
    # parts cut short (a stored value that lost its tail) are refused, never read as fewer steps
    whole = zlib.decompress(course.pack(parts))
    with pytest.raises(ValueError, match="cut short"):
        course.unpack(zlib.compress(whole[:-3]))


def test_the_parts_are_stored_little_endian_on_every_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """The figures of the parts are little-endian doubles whatever the byte order of the host (`course._little`): on a
    big-endian host they are swapped, in a copy, and swapped back when read."""
    values = array("d", [1.5, -2.25, math.nan])
    assert course._little(values) is values  # a little-endian host stores them as they are
    monkeypatch.setattr(course, "sys", SimpleNamespace(byteorder="big"))
    swapped = course._little(values)
    assert swapped is not values
    assert swapped.tobytes() == b"".join(value.to_bytes(8, "big") for value in _words(values))
    assert values.tobytes() == b"".join(value.to_bytes(8, "little") for value in _words(values))
    assert course._little(swapped).tobytes() == values.tobytes()


def _words(values: array[float]) -> list[int]:
    """Each double of `values` as the integer of its eight bytes in little-endian order."""
    raw = values.tobytes()
    return [int.from_bytes(raw[index : index + 8], "little") for index in range(0, len(raw), 8)]


def test_a_course_is_the_callers_own_and_the_table_takes_only_a_range_of_the_page(keys: Keys) -> None:
    """A stored course of another user is never read: the caller without one has none. The table takes only a range of
    the page."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    _summary(writer, range="24h")
    assert jobs.courses(keys.hub) == EVERY
    answer = _summary(reader, range="24h").json()
    assert (answer["course"], answer["general"]["history"]) == (
        {"range": "24h", "as_of": None, "current": False, "failed": False},
        None,
    )
    with keys.hub.pool.connection() as connection:
        rows = summary.rows_of(connection, UUID(reader.id), {}, None, keys.hub.clock())
        status = course.status(connection, UUID(reader.id), course.RANGES["24h"], rows=rows.plain, now=keys.hub.clock())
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
