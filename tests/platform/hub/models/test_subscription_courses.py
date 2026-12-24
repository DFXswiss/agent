"""U-HUB-subscriptions (ADR-1191 section 4, migration `20261222130258_subscription_course`): the course of "net free" is
prepared by the job `subscriptions.prepare_courses` (`agent_hub.subscriptions.prepared`) as each series' part per step,
and the request of `GET /v1/me/subscriptions/summary` reads the series of its rows and computes the lines
(`agent_hub.subscriptions.courses`) - the same course as the request computed from the samples before, also for a
record named like a token file, at the time of the preparation."""

from __future__ import annotations

import dataclasses
import itertools
import json
import math
import random
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import courses, history, jobs, prepared, summary
from agent_platform import subsummary
from tests.platform.hub.credentials.support import Desk as CredentialDesk
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.github.support import Studio
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _subscription
from tests.platform.hub.models.test_subscription_history import _reading
from tests.platform.hub.models.test_subscription_summary import NAMED, VIEW, _operator, _record
from tests.platform.hub.models.test_subscription_summary import _scene as fixed_scene
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.subscriptions.courses_support import prepared as run_pass
from tests.platform.hub.subscriptions.test_org_owned import _first_key
from tests.platform.hub.subscriptions.test_org_program_subscription import _moved
from tests.platform.hub.usage.support import window

SUMMARY = "/v1/me/subscriptions/summary"


def _records(keys: Keys) -> tuple[str, list[str], dict[str, str]]:
    """The writer with two signed further records measured over the last two hours; their IDs and the page's query of
    24 hours (step 300, ending with the step that holds now)."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    records = [new_id(), new_id()]
    for record in records:
        _record(meter, writer, record)  # sealed and signed: the hub's verdict `verified`, so it counts
    for minutes in (120, 60, 5):
        for index, record in enumerate(records):
            used = 10 * index + minutes / 10
            _reading(meter, writer, record, meter.time(-60 * minutes), window("five_hour", used, meter.time(3600)))
    span = courses.window(300, keys.hub.clock())
    query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
    return writer.id, records, query


@dataclasses.dataclass(frozen=True)
class _Reference:
    """The rows of a request and each countable row's parts computed from every sample read at once, at the hub's
    now (`_reference`)."""

    rows: list[summary.Row]
    countable: list[summary.Row]
    columns: list[summary.Columns]
    span: history.Query
    at: int

    def by_key(self) -> dict[str, summary.Columns]:
        return {row.key: column for row, column in zip(self.countable, self.columns, strict=True)}


def _reference(keys: Keys, user: str, query: dict[str, str], names: dict[str, str] | None = None) -> _Reference:
    """The parts of the rows of `query` (with the request's `names`) computed from every sample read at once, at the
    hub's now: a token file by the decided rule of a token file before a time (`history.operator_rows`), every other
    row as the request computed it before #2028 (develop: `history.own_rows` of every record of the caller,
    `history.shared_rows` of the subscriptions of other owners, and the token files by develop's rule,
    `history.named_rows` of every file, which a record named like a file folds)."""
    now = keys.hub.clock()
    span = history.checked(query["since"], query["until"], query["step"], now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        found = summary.course_rows(connection, UUID(user), summary.Query(names or {}, None), platform, now)
        own = history.own_rows(connection, UUID(user), span)
        if found.usable:
            own += history.shared_rows(connection, [shared.id for shared in found.usable], span)
        develop = [history.named_rows(connection, org, found.labels, span) for org in found.orgs]
        files = [history.operator_rows(connection, org, span) for org in found.orgs]
    at = summary.ms_of(now)
    countable = [row for row in found.rows if not summary.unverifiable(row)]
    before = summary.series_steps(
        summary.course_of(summary.Inputs(found.rows, own, develop), span), countable, span, at
    )
    decided = summary.series_steps(summary.course_of(summary.Inputs(found.rows, [], files), span), countable, span, at)
    columns = [
        mine if row.source == "operator" else theirs
        for row, mine, theirs in zip(countable, decided, before, strict=True)
    ]
    return _Reference(found.rows, countable, columns, span, at)


def _computed(keys: Keys, user: str, query: dict[str, str], names: dict[str, str] | None = None) -> dict[bool, Any]:
    """The course of `query` computed from every sample read at once, at the hub's now (`_reference`)."""
    found = _reference(keys, user, query, names)
    return summary.course_values(found.countable, summary.lines_of(found.rows, found.at), found.columns, found.span)


def _course(keys: Keys, query: dict[str, str]) -> dict[str, Any]:
    answer = keys.bill.meter.scene.writer.browser.get(SUMMARY, params=query)
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def _without_time(chart: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in chart.items() if key != "prepared_at"}


def test_the_request_reads_the_course_it_computed_before(keys: Keys) -> None:
    """Before the first pass no own record has a series: the request computes each from its samples (the course of
    develop, without `prepared_at`); after it the request reads their series, the same course, with `prepared_at`."""
    user, records, query = _records(keys)
    expected = _computed(keys, user, query)
    before = _course(keys, query)
    assert "prepared_at" not in before["general"]["history"]
    assert [key for _row, _columns, key in _request(keys, user, query, {})[0]] == [None, None]
    for fable, key in ((False, "general"), (True, "fable")):
        assert before[key]["history"] == expected[fable]
    run_pass(keys.hub)
    answer = _course(keys, query)
    for fable, key in ((False, "general"), (True, "fable")):
        found = answer[key]["history"]
        assert found["prepared_at"] == format_time(keys.hub.clock())
        assert _without_time(found) == expected[fable]
    assert any(value is not None for line in answer["general"]["history"]["lines"] for value in line["values"])
    assert {key for _row, _columns, key in _request(keys, user, query, {})[0]} == {
        courses.record_series(record) for record in records
    }


def test_a_record_named_like_a_token_file_takes_its_course_as_before(keys: Keys) -> None:
    """The fixed scene's record NAMED has no reading of its own and the request names it like the token file seat-a
    (`names`): it is computed from its samples and the file's as the request computed it before #2028, the file's part
    by develop's rule (`history.named_rows`), never from a series (option 3 of #2028)."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    assert keys.rows("SELECT count(*) FROM hub.subscription_sample WHERE credential_id = %s", NAMED) == [(0,)]
    names = dict(item.split(":", 1) for item in query["names"].split(","))
    run_pass(keys.hub)
    answer = _course(keys, query)
    expected = _computed(keys, writer.id, query, names)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable]
    found, _prepared = _request(keys, writer.id, query, names)
    [(columns, series)] = [(columns, series) for row, columns, series in found if row.key == NAMED]
    assert series is None
    assert any(code != summary.NO_SAMPLE for code in columns.codes)


def _request(
    keys: Keys, user: str, query: dict[str, str], names: dict[str, str]
) -> tuple[list[tuple[summary.Row, summary.Columns, str | None]], summary.PreparedCourse]:
    """Each row that verifies with its parts as the request reads and computes them (`summary.read`,
    `summary.course_steps`) and the key of its series (None: computed from its samples), in the order of the rows, and
    the prepared course read."""
    now = keys.hub.clock()
    span = history.checked(query["since"], query["until"], query["step"], now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        inputs = summary.read(connection, UUID(user), summary.Query(names, span), platform, now)
    assert inputs.prepared is not None
    countable = [row for row in inputs.rows if not summary.unverifiable(row)]
    steps, _at = summary.course_steps(inputs, inputs.prepared, span, summary.ms_of(now))
    return list(zip(countable, steps, inputs.prepared.keys, strict=True)), inputs.prepared


def _columns(
    keys: Keys, user: str, query: dict[str, str], names: dict[str, str]
) -> tuple[dict[str, summary.Columns], summary.PreparedCourse]:
    """Each row's parts as the request reads and computes them (`_request`), by row key."""
    found, prepared_course = _request(keys, user, query, names)
    return {row.key: column for row, column, _key in found}, prepared_course


def _stale_file(keys: Keys, user: str, label: str, step: int) -> None:
    """A token file's series stored for `user` as a former pass left it (every step a fresh measurement of 50 %),
    which no file of the user's granted organizations lists now."""
    now = keys.hub.clock()
    window = courses.window(step, now)
    count = int((window.until - window.since).total_seconds()) // step
    codes, general, fable = courses.encode(bytes([summary.FRESH]) * count, [50.0] * count, [50.0] * count)
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            prepared.STORE, (courses.file_series(user, label), step, window.since, now, codes, general, fable, "former")
        )


def test_a_label_no_longer_listed_is_never_folded(keys: Keys) -> None:
    """The request names NAMED like a token file `Ghost` whose series a former pass stored but which the granted
    organization lists no more: no fold, as the request computed it from the files listed now."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    run_pass(keys.hub)
    _stale_file(keys, writer.id, "Ghost", int(query["step"]))
    names = {NAMED: summary.name_key("Ghost")}
    asked = {**query, "names": f"{NAMED}:{names[NAMED]}"}
    answer = _course(keys, asked)
    expected = _computed(keys, writer.id, asked, names)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable]
    columns, _prepared = _columns(keys, writer.id, asked, names)
    assert set(columns[NAMED].codes) == {summary.NO_SAMPLE}


def test_a_former_operator_folds_no_token_file(keys: Keys) -> None:
    """Without the role `operator` the writer is shown no token file: a file series stored for the writer before is
    never read, and NAMED, named like it, has no part, as the request computed it."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)  # no `_operator`: the writer holds no role
    run_pass(keys.hub)
    _stale_file(keys, writer.id, "Seat-A", int(query["step"]))
    names = dict(item.split(":", 1) for item in query["names"].split(","))
    answer = _course(keys, query)
    expected = _computed(keys, writer.id, query, names)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable]
    columns, prepared_course = _columns(keys, writer.id, query, names)
    assert courses.file_series(writer.id, "Seat-A") not in prepared_course.series
    assert set(columns[NAMED].codes) == {summary.NO_SAMPLE}


def test_a_record_named_like_a_token_file_is_computed_from_its_samples_with_or_without_its_series(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """VIEW has readings of its own and the request names it like the token file seat-b: its course is computed from
    its samples and the file's as before #2028 (develop's fold), whether the job holds a series of its samples or not;
    without the name it reads its series."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    run_pass(keys.hub)
    names = {NAMED: summary.name_key("seat-a"), VIEW: summary.name_key("seat-b")}
    asked = {**query, "names": ",".join(f"{record}:{key}" for record, key in names.items())}
    expected = _computed(keys, writer.id, asked, names)
    for held in (True, False):
        if not held:
            owner.execute(
                "DELETE FROM hub.subscription_course_series WHERE series = %s", (courses.record_series(VIEW),)
            )
        found, _prepared = _request(keys, writer.id, asked, names)
        assert [key for row, _columns, key in found if row.key == VIEW] == [None]
        answer = _course(keys, asked)
        for fable, key in ((False, "general"), (True, "fable")):
            assert _without_time(answer[key]["history"]) == expected[fable]
    run_pass(keys.hub)
    plain = {NAMED: names[NAMED]}
    found, _prepared = _request(keys, writer.id, {**query, "names": f"{NAMED}:{names[NAMED]}"}, plain)
    assert [key for row, _columns, key in found if row.key == VIEW] == [courses.record_series(VIEW)]


def test_a_course_without_any_sample_has_the_time_of_the_last_complete_pass(keys: Keys) -> None:
    """A caller whose subscription never had a sample: before the first pass that prepared every series with samples
    the course has no `prepared_at` (the tool's `not_prepared`), after it the time of that pass - also after a later
    pass that left fills to the next one - and no figure, as computed from every sample."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _record(meter, writer, new_id())  # no reading: no sample
    span = courses.window(300, keys.hub.clock())
    query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
    before = _answered(keys, writer.id, query)
    assert "prepared_at" not in before
    assert subsummary._not_prepared(before)
    run_pass(keys.hub)
    filled_at = keys.hub.clock()
    keys.hub.clock.advance(300)
    with keys.hub.pool.connection() as connection, connection.transaction():
        # a later pass that left fills (over its budget): `filled_at` stays the one of the complete pass
        connection.execute(prepared.PASSED, {"at": keys.hub.clock(), "seen": keys.hub.clock(), "discovered": False})
    assert keys.rows("SELECT discovered, filled_at FROM hub.subscription_course_pass") == [(False, filled_at)]
    found = _answered(keys, writer.id, query)
    assert found["prepared_at"] == format_time(filled_at)
    assert not subsummary._not_prepared(found)
    assert _without_time(found) == _computed(keys, writer.id, query)[False]
    assert all(value is None for line in found["lines"] for value in line["values"])


def test_a_piece_of_the_records_gives_the_rows_of_the_owners_read(keys: Keys) -> None:
    user, records, query = _records(keys)
    span = history.checked(query["since"], query["until"], query["step"], keys.hub.clock())
    with keys.hub.pool.connection() as connection:
        owners = {UUID(record): UUID(user) for record in sorted(records)}
        assert history.record_rows(connection, owners, span) == history.own_rows(connection, UUID(user), span)


def _foreign_samples(keys: Keys, record: str, minutes: tuple[int, ...], used: int = 90) -> UUID:
    """Samples of `record` stored under another owner (as a transfer of the record leaves them,
    `agent_hub.subscriptions.orgowned` moves the record, not its samples), `minutes` before now, each the newest of its
    step, at `used` % used; that owner."""
    meter = keys.bill.meter
    other = UUID(new_id())
    sample = keys.rows(
        "SELECT reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s"
        " ORDER BY bucket DESC LIMIT 1",
        record,
    )[0]
    for back in minutes:
        bucket = bucket_start(keys.hub.clock()) - timedelta(minutes=back)
        meter.execute(
            "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            record,
            other,
            bucket,
            bucket + timedelta(seconds=30),
            Jsonb({**sample[0], "windows": [window("five_hour", used, meter.time(3600))]}),
            Jsonb(sample[1]),
            Jsonb(sample[2]),
        )
    return other


def _scopes_of(keys: Keys, record: str) -> set[str]:
    """The scopes of the rows of `record`'s series of every step."""
    rows = keys.rows(
        "SELECT scope, octet_length(codes) FROM hub.subscription_course_series WHERE series = %s",
        courses.record_series(record),
    )
    assert len(rows) == len(courses.STEPS)
    # the rows of a record with a sample of another owner hold no step (`prepared._mark`)
    assert all(length == 0 for scope, length in rows if scope == courses.FOREIGN)
    return {str(scope) for scope, _length in rows}


def test_samples_of_another_owner_never_enter_the_callers_course(keys: Keys) -> None:
    """A record's samples stored under another owner (`subscription_sample.owner_id`) inside the span are not counted,
    as the request reads only the caller's own samples there (`history.OWN_SAMPLES`): the record has no series (the job
    prepares none of a record with a sample of another owner, `prepared.FOREIGN`), the request computes it from its
    samples, and the course equals the one computed from them and differs from the one that counted the other
    owner's."""
    user, records, query = _records(keys)
    _foreign_samples(keys, records[0], (40, 30, 20))
    run_pass(keys.hub)
    assert _scopes_of(keys, records[0]) == {courses.FOREIGN}
    found, _prepared = _request(keys, user, query, {})
    assert {row.key: key for row, _columns, key in found} == {
        records[0]: None,
        records[1]: courses.record_series(records[1]),
    }
    expected = _computed(keys, user, query)
    answer = _course(keys, query)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable]
    # the same span with every sample of the record, whoever stored it: another course
    now = keys.hub.clock()
    span = history.checked(query["since"], query["until"], query["step"], now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        rows = summary.course_rows(connection, UUID(user), summary.Query({}, None), platform, now).rows
        every = history.shared_rows(connection, [UUID(record) for record in records], span)
    course = summary.course_of(summary.Inputs(rows, every, []), span)
    at = summary.ms_of(now)
    counted = summary.course_charts(course, rows, summary.lines_of(rows, at), span, at)
    assert counted[False] != expected[False]


def test_a_record_series_of_another_owner_is_not_read_until_it_is_computed_again(keys: Keys) -> None:
    """A record's series stored for another owner (the record changed its owner since the pass, no sample marks it):
    the request reads no part of it but computes the record from its samples, and the next pass computes the series
    again over its whole window."""
    user, records, query = _records(keys)
    run_pass(keys.hub)
    keys.execute(
        "UPDATE hub.subscription_course_series SET scope = %s WHERE series = %s",
        new_id(),
        courses.record_series(records[0]),
    )
    found, _prepared = _request(keys, user, query, {})
    assert {row.key: key for row, _columns, key in found} == {
        records[0]: None,
        records[1]: courses.record_series(records[1]),
    }
    assert _without_time(_course(keys, query)["general"]["history"]) == _computed(keys, user, query)[False]
    keys.hub.clock.advance(300)
    again = run_pass(keys.hub)
    assert (again.filled, again.left) == (len(courses.STEPS), 0)
    assert _without_time(_course(keys, query)["general"]["history"]) == _computed(keys, user, query)[False]
    found, _prepared = _request(keys, user, query, {})
    assert {key for _row, _columns, key in found} == {courses.record_series(record) for record in records}


def test_a_record_that_came_back_keeps_the_rule_of_develop(keys: Keys) -> None:
    """Option 3 of #2028: the first record came back from another owner (`_foreign_samples`), and its only samples
    before its owner's first (two hours ago) are the former owner's: one before the span of 24 hours (25 hours ago, 90
    % used) and one inside it (5 hours ago, 40 % used). It has no series; the request computes it as develop does: the
    newest sample before the span counts whoever stored it (`history.OWN_BEFORE`), inside the span only the owner's
    (`history.OWN_SAMPLES`). So its steps before the owner's first sample hold the former owner's sample before the
    span, the second record's none."""
    user, records, query = _records(keys)
    _foreign_samples(keys, records[0], (25 * 60,))
    _foreign_samples(keys, records[0], (5 * 60,), used=40)
    run_pass(keys.hub)
    answer = _course(keys, query)
    expected = _computed(keys, user, query)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable]
    columns, prepared_course = _columns(keys, user, query, {})
    assert prepared_course.series[courses.record_series(records[0])].scope == courses.FOREIGN
    assert [key for row, _columns, key in _request(keys, user, query, {})[0] if row.key == records[0]] == [None]
    assert summary.NO_SAMPLE not in set(columns[records[0]].codes[: 21 * 12])
    assert set(columns[records[1]].codes[: 21 * 12]) == {summary.NO_SAMPLE}


def test_a_record_that_gets_a_sample_of_another_owner_loses_its_series(keys: Keys) -> None:
    """A record whose series a pass prepared gets a former owner's sample (stored late, as the outbox of a transfer
    may): until the next pass the request reads the series as that pass left it; the next pass marks its rows
    (`prepared._mark`: no step, the scope `courses.FOREIGN`), and the request computes the record from its samples, as
    develop."""
    user, records, query = _records(keys)
    run_pass(keys.hub)
    stored = _columns(keys, user, query, {})[0][records[0]]
    _foreign_samples(keys, records[0], (25 * 60,), used=10)
    assert _plain_columns(_columns(keys, user, query, {})[0][records[0]]) == _plain_columns(stored)
    keys.hub.clock.advance(300)
    run_pass(keys.hub)
    assert _scopes_of(keys, records[0]) == {courses.FOREIGN}
    found, _prepared = _request(keys, user, query, {})
    assert [key for row, _columns, key in found if row.key == records[0]] == [None]
    assert _without_time(_course(keys, query)["general"]["history"]) == _computed(keys, user, query)[False]


def _course_holds(keys: Keys, user: str, query: dict[str, str]) -> None:
    """The answered course of `query` equals the one computed from every sample (`_computed`), in both variants."""
    answer = _course(keys, query)
    expected = _computed(keys, user, query)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable]


def _sample(keys: Keys, record: str, owner: str, at: datetime, used: int) -> None:
    """A sample of `record` stored under `owner` at `at` (the reading and states of the newest sample of any record
    of `owner`), at `used` % of five hours that reset five hours after it."""
    reading, state, fable = keys.rows(
        "SELECT reading, state, fable_state FROM hub.subscription_sample WHERE owner_id = %s"
        " ORDER BY bucket DESC LIMIT 1",
        owner,
    )[0]
    keys.bill.meter.execute(
        "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        record,
        owner,
        bucket_start(at),
        at,
        Jsonb({**reading, "windows": [window("five_hour", used, format_time(at + timedelta(hours=5)))]}),
        Jsonb(state),
        Jsonb(fable),
    )


def test_a_span_that_ends_within_a_second_has_every_step_of_its_chart(keys: Keys) -> None:
    """Review 2 of #2028 at 46899235 (a): a span from 11:00 to 11:05:00.500 at step 300 has two steps, as the chart
    has two times (`summary.series_steps` counts milliseconds). `history.steps_of` counted whole seconds and gave one,
    so a prepared row had one part and a live one two, and their line raised `ValueError` (the default end now cuts a
    step the same way). A line of a prepared record and a record computed from its samples answers both steps."""
    user, records, _query = _records(keys)
    _foreign_samples(keys, records[0], (25 * 60,))  # computed from its samples by the request
    run_pass(keys.hub)
    since = courses.window(300, keys.hub.clock()).until - timedelta(hours=1)
    until = since + timedelta(seconds=300, milliseconds=500)
    assert history.steps_of(history.Query(since, until, 300)) == 2
    query = {"since": format_time(since), "until": format_time(until), "step": "300"}
    assert {row.key: key for row, _columns, key in _request(keys, user, query, {})[0]} == {
        records[0]: None,
        records[1]: courses.record_series(records[1]),
    }
    _course_holds(keys, user, query)
    assert len(_course(keys, query)["general"]["history"]["x"]) == 2


def test_a_last_step_the_end_cuts_counts_no_sample_after_the_end(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    """Review 2 of #2028 at 46899235 (b): the first record's first sample lies 4 minutes into a step, its series is
    prepared after it. The span of the step's first 2 minutes has no sample of it (develop: null); the prepared step
    holds the whole step with that sample, so the request computes a step the end cuts from the samples before the
    end. The whole step takes the sample."""
    user, records, _query = _records(keys)
    since = courses.window(300, keys.hub.clock()).until - timedelta(hours=1)
    owner.execute("DELETE FROM hub.subscription_sample WHERE credential_id = %s", (records[0],))
    _sample(keys, records[0], user, since + timedelta(minutes=4), 50)
    run_pass(keys.hub)
    cut = {"since": format_time(since), "until": format_time(since + timedelta(minutes=2)), "step": "300"}
    columns, course = _columns(keys, user, cut, {})
    assert set(course.keys) == {courses.record_series(record) for record in records}
    assert columns[records[0]].codes == bytes([summary.NO_SAMPLE])
    _course_holds(keys, user, cut)
    whole = {**cut, "until": format_time(since + timedelta(minutes=5))}
    assert _columns(keys, user, whole, {})[0][records[0]].codes != bytes([summary.NO_SAMPLE])
    _course_holds(keys, user, whole)


def test_a_series_of_a_pass_that_failed_before_its_row_takes_a_late_sample(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2028 at 46899235 (c): on empty tables the first pass writes the series and fails before its row
    (`prepared.PASSED`); a sample of a step before that pass's now arrives late; the next pass, 15 minutes later,
    succeeds. With no pass row it read nothing as stored since and advanced the series from their preparation, so the
    late sample stayed out for good; it computes every such series again over its whole window."""
    user, records, _query = _records(keys)

    def fails(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("the pass fails before its row")

    monkeypatch.setattr(prepared, "_forget", fails)
    with pytest.raises(RuntimeError):
        run_pass(keys.hub)
    monkeypatch.undo()
    assert keys.rows("SELECT count(*) FROM hub.subscription_course_pass") == [(0,)]
    assert keys.rows("SELECT count(*) FROM hub.subscription_course_series") == [(len(records) * len(courses.STEPS),)]
    failed = keys.hub.clock()
    keys.hub.clock.advance(900)
    _sample(keys, records[1], user, bucket_start(failed) - timedelta(minutes=15, seconds=-30), 3)
    run_pass(keys.hub)
    span = courses.window(300, keys.hub.clock())
    query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
    _course_holds(keys, user, query)


def test_a_record_whose_former_owners_sample_is_gone_gets_its_series_back(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """Review 2 of #2028 at 46899235 (d): a prepared record gets a former owner's sample and loses its series; the
    sample is then removed (`subscriptions.prune_history`, or a transfer back) and no new sample of the record comes.
    Its rows of the scope `courses.FOREIGN` keep it among the known series, so the next pass prepares it again
    (discovery ran once; a removed series was neither known nor stored since), and the course equals the computed
    one."""
    user, records, query = _records(keys)
    run_pass(keys.hub)
    other = _foreign_samples(keys, records[0], (25 * 60,), used=10)
    keys.hub.clock.advance(300)
    run_pass(keys.hub)
    assert [key for row, _columns, key in _request(keys, user, query, {})[0] if row.key == records[0]] == [None]
    owner.execute("DELETE FROM hub.subscription_sample WHERE credential_id = %s AND owner_id = %s", (records[0], other))
    keys.execute("UPDATE hub.subscription_sample SET stored_at = stored_at - interval '1 day'")
    keys.hub.clock.advance(300)
    done = run_pass(keys.hub)
    assert done.filled == len(courses.STEPS)
    assert keys.rows("SELECT discovered FROM hub.subscription_course_pass") == [(True,)]
    assert _scopes_of(keys, records[0]) == {courses.record_scope(user)}
    span = courses.window(300, keys.hub.clock())
    query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
    found, _prepared = _request(keys, user, query, {})
    assert {key for _row, _columns, key in found} == {courses.record_series(record) for record in records}
    _course_holds(keys, user, query)


def _samples_of(keys: Keys, record: str, owner: Any, moments: list[datetime], used: float) -> None:
    """Samples of `record` stored under `owner` at `moments`, each at `used` % of five hours that reset five hours
    after it (VIEW's reading and states otherwise), `stored_at` now; a sample of the same bucket is replaced."""
    reading, state, fable = keys.rows(
        "SELECT reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s"
        " ORDER BY bucket DESC LIMIT 1",
        VIEW if keys.rows("SELECT 1 FROM hub.subscription_sample WHERE credential_id = %s", VIEW) else record,
    )[0]
    for at in moments:
        keys.bill.meter.execute(
            "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (credential_id, bucket) DO UPDATE SET"
            " owner_id = EXCLUDED.owner_id, at = EXCLUDED.at, reading = EXCLUDED.reading, state = EXCLUDED.state,"
            " fable_state = EXCLUDED.fable_state, stored_at = now()",
            record,
            owner,
            bucket_start(at),
            at,
            Jsonb({**reading, "windows": [window("five_hour", used, format_time(at + timedelta(hours=5)))]}),
            Jsonb(state),
            Jsonb(fable),
        )


def test_a_record_that_came_back_is_computed_by_the_rule_of_develop_as_the_window_moves(keys: Keys) -> None:
    """The first record came back from another owner, whose samples lie 25 hours (90 %) and 23.5 hours (40 %) back;
    the second record has its owner's samples every 10 minutes. The first record has no series in any pass and is
    computed by the request as develop computes it, the second is prepared: the first pass equals the computation; the
    samples are then stored a day back, the clock moves an hour and the second pass only advances the second record's
    series (one per step), and equals the computation again."""
    user, records, _query = _records(keys)
    _foreign_samples(keys, records[0], (25 * 60,))
    _foreign_samples(keys, records[0], (int(23.5 * 60),), used=40)
    now = keys.hub.clock()
    _samples_of(keys, records[1], user, [now - timedelta(minutes=10 * back) for back in range(1, 145)], 45)
    for moved in (0, 3600):
        if moved:
            keys.execute("UPDATE hub.subscription_sample SET stored_at = stored_at - interval '1 day'")
            keys.hub.clock.advance(moved)
        found = run_pass(keys.hub)
        if moved:
            assert (found.advanced, found.filled, found.left) == (len(courses.STEPS), 0, 0)
        span = courses.window(300, keys.hub.clock())
        query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
        answer = _course(keys, query)
        expected = _computed(keys, user, query)
        for fable, key in ((False, "general"), (True, "fable")):
            assert _without_time(answer[key]["history"]) == expected[fable], moved
        rows, _prepared = _request(keys, user, query, {})
        assert {row.key: key for row, _columns, key in rows} == {
            records[0]: None,
            records[1]: courses.record_series(records[1]),
        }, moved


def test_a_row_takes_the_parts_of_its_own_series_only(keys: Keys) -> None:
    """A series a pass left over its budget holds the steps up to its last preparation only: the steps after them have
    no part, and no row takes a part of another series (option 3 of #2028; Review 2 of 9ebf9517 found a record named
    like a token file that took the file's part there, Review 1 pass 8 of c18aaa54 one that took it in the step that
    held its preparation). A subscription of another owner and a record named like a token file the caller's
    organizations list have no series (`summary.series_key`): the request computes them from their samples."""
    since = datetime(2026, 12, 24, tzinfo=UTC)
    span = history.Query(since, since + timedelta(seconds=4 * 300), 300)
    own_key = courses.record_series(VIEW)
    codes, general, fable = courses.encode(bytes([summary.FRESH]) * 3, [10.0] * 3, [10.0] * 3)
    series = courses.decoded((own_key, since, since, codes, general, fable, "scope"))[1]
    row = prepared._plain(VIEW)
    course = summary.PreparedCourse(
        series={own_key: series}, keys=[own_key], filled_at=since, scopes={own_key: "scope"}
    )
    [columns], at = summary.prepared_steps([row], course, span)
    assert columns is not None
    assert at == since
    assert columns.codes == bytes([summary.FRESH] * 3 + [summary.NO_SAMPLE])
    assert _plain_floats(columns.general) == [10.0, 10.0, 10.0, None]
    # of another scope: none (`read` computes such a record from its samples)
    other = dataclasses.replace(course, scopes={own_key: "another"})
    [columns], at = summary.prepared_steps([row], other, span)
    assert columns is not None
    assert set(columns.codes) == {summary.NO_SAMPLE}
    assert at is None
    named = summary.name_key("seat-b")
    assert summary.series_key(row, "user", {named}) == own_key
    assert summary.series_key(dataclasses.replace(row, name=named), "user", {named}) is None
    assert summary.series_key(dataclasses.replace(row, name=named), "user", set()) == own_key
    assert summary.series_key(dataclasses.replace(row, source="shared"), "user") is None
    file = dataclasses.replace(row, key="operator:seat-b", source="operator")
    assert summary.series_key(file, "user", {named}) == courses.file_series("user", "seat-b")
    [nothing], _at = summary.prepared_steps([row], dataclasses.replace(course, keys=[None]), span)
    assert nothing is None


def _plain_floats(values: Any) -> list[float | None]:
    """Figures with NaN (no figure) as None, comparable."""
    return [None if math.isnan(value) else float(value) for value in values]


def _held(series: courses.Series, span: history.Query, count: int) -> list[bool]:
    """Which of the `count` steps of `span` a prepared series holds (`summary.prepared_columns` gives the others no
    sample)."""
    first = int((span.since - series.since).total_seconds()) // span.step
    return [0 <= first + index < len(series.codes) for index in range(count)]


def _live_parts(keys: Keys, user: str, span: history.Query, records: dict[str, str]) -> dict[str, summary.Columns]:
    """Every prepared series' parts over `span` computed from every sample read at once, at the hub's now: per record
    of `records` (record -> its owner now) the course its owner's request computes of it (`history.own_rows` of that
    owner, develop's statements: the samples stored under the owner, the newest sample before the span whoever stored
    it), per token file `user` is shown its series (`history.operator_rows`, the decided rule of a token file)."""
    now = keys.hub.clock()
    at = summary.ms_of(now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        owned = {
            owner: history.own_rows(connection, UUID(owner), span, families=True)
            for owner in sorted(set(records.values()))
        }
        found = summary.operator_file_rows(connection, UUID(user), platform, now)
        files = [history.operator_rows(connection, org, span) for org in found.orgs]
    parts: dict[str, summary.Columns] = {}
    for record, owner in sorted(records.items()):
        plain = prepared._plain(record)
        mine = [row for row in owned[owner] if str(row[0]) == record]
        course = summary.course_of(summary.Inputs([plain], mine, []), span)
        [parts[courses.record_series(record)]] = summary.series_steps(course, [plain], span, at)
    course = summary.course_of(summary.Inputs(found.rows, [], files), span)
    for row, columns in zip(found.rows, summary.series_steps(course, found.rows, span, at), strict=True):
        parts[courses.file_series(user, row.key.removeprefix("operator:"))] = columns
    return parts


def _stored_parts(keys: Keys, span: history.Query) -> dict[str, tuple[datetime, list[bool], summary.Columns]]:
    """Every prepared series of the step of `span`: its preparation, the steps of `span` it holds and its parts (not
    the rows of a record with a sample of another owner, `courses.FOREIGN`, which hold no step)."""
    count = history.steps_of(span)
    rows = keys.rows("SELECT series FROM hub.subscription_course_series WHERE step = %s", span.step)
    with keys.hub.pool.connection() as connection:
        found = courses.read(connection, [row[0] for row in rows], span)
    return {
        key: (series.prepared_at, _held(series, span, count), summary.prepared_columns(series, span, count))
        for key, series in found.items()
        if series.scope != courses.FOREIGN
    }


def _same_columns(found: summary.Columns, expected: summary.Columns, steps: list[bool], label: str) -> None:
    """`found` equals `expected` in the steps of `steps`."""
    for index, keep in enumerate(steps):
        if keep:
            assert found.codes[index] == expected.codes[index], (label, index)
            pairs = ((found.general, expected.general), (found.fable, expected.fable))
            for mine, theirs in pairs:
                assert _plain_floats([mine[index]]) == _plain_floats([theirs[index]]), (label, index)


@dataclasses.dataclass
class _Scene:
    """The seeded scene of the invariant's test: its random source, the writer, the second device and the records."""

    keys: Keys
    rng: random.Random
    writer: str
    device: Any
    came_back: str
    """A further record of the writer with a former owner's samples: computed by the request (develop's rule)."""
    turned: str
    """A further record of the writer that gets a former owner's sample in the last turn: its series goes."""
    plain: str
    """A further record of the writer that only ever has the writer's samples: prepared."""
    program: str
    """The organization's login of the second program (the admin's own login moved there, `_moved`)."""
    other: UUID
    moved: str
    """A further subscription of the writer, moved to the organization and shared back (`_shared_back`)."""
    late: str
    """A record of the writer named like seat-b whose only sample before the lagging pass is a former owner's."""
    org: str
    admin: str

    def moments(self, low: timedelta, high: timedelta, count: int) -> list[datetime]:
        """`count` random moments between `high` and `low` before the hub's now."""
        seconds = int((high - low).total_seconds())
        now = self.keys.hub.clock()
        return [now - high + timedelta(seconds=self.rng.randrange(seconds)) for _ in range(count)]

    def put(self, high: timedelta, figures: list[int | None]) -> None:
        """A sample of the token file seat-b of either device, read or not, within `high` before now."""
        [at] = self.moments(timedelta(0), high, 1)
        device = self.rng.choice([self.keys.issuer.id, self.device])
        _put(self.keys, device, "seat-b", at, self.rng.choice(figures))


def _org_studio(keys: Keys) -> Studio:
    """The scene's organization as the hub's routes of ADR-1892 write it: the credential desk over the scene, each
    user's `CK` of epoch 1, the writer made an admin (so it moves its own subscriptions), and the organization's
    credential key of epoch 1 for both devices, the admin and the writer (`POST /v1/orgs/{org}/credentials/rotate`)."""
    scene = keys.bill.meter.scene
    desk = CredentialDesk(scene.world, Fleet(scene.world), scene)
    for user in (scene.admin, scene.writer):
        desk.key_only(user, 1)
        keys.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
            " ON CONFLICT DO NOTHING",
            user.id,
            keys.hub.clock(),
        )
    studio = Studio(desk)
    studio.promote(scene.writer)
    _first_key(studio, scene.writer)
    return studio


def _shared_back(studio: Studio) -> str:
    """A further subscription of the writer (`PUT /v1/subscriptions/{id}`), moved to the organization by the writer's
    transfer job (`POST /v1/orgs/{org}/subscription-transfers`, the item sealed under the organization's key) and
    shared back with the organization's members (written again with its use naming the organization): the writer sees
    it as a subscription of another owner (source `shared`), its samples before the move stored under the writer."""
    writer, org = studio.scene.writer, studio.org
    record_id = uuid7()
    body = {"kind": "oauth_login", "name": "Moved"}

    def sealed(version: int) -> dict[str, Any]:
        return studio.desk.record(
            studio.org_actor,
            "claude_subscription",
            record_id=record_id,
            version=version,
            author=writer,
            key=studio.org_key(1),
            body=body,
        )

    own = studio.desk.record(writer, "claude_subscription", record_id=record_id, body=body)
    stored = writer.browser.put(f"/v1/subscriptions/{record_id}", json={"record": own, "expected_version": 0})
    assert (stored.status_code, stored.json()) == (200, {"version": 1})
    job = uuid7()
    start = {"id": job, "direction": "to_org", "filter": "domain=example.com", "subscriptions": [record_id]}
    started = writer.browser.post(f"/v1/orgs/{org}/subscription-transfers", json=start)
    assert started.status_code == 200, started.text
    url = f"/v1/orgs/{org}/subscription-transfers/{job}/items/{record_id}"
    moved = writer.browser.put(url, json={"record": sealed(2), "expected_version": 1})
    assert (moved.status_code, moved.json()) == (200, {"state": "done", "version": 2})
    use = {"pool": False, "orgs": [org]}
    back = writer.browser.put(
        f"/v1/subscriptions/{record_id}", json={"record": sealed(3), "expected_version": 2, "use": use}
    )
    assert (back.status_code, back.json()) == (200, {"version": 3})
    return record_id


def _invariant_scene(keys: Keys, seed: int) -> _Scene:
    """Every kind of row of the invariant's test with its first samples (its docstring)."""
    meter = keys.bill.meter
    writer, admin = meter.scene.writer, meter.scene.admin
    fixed_scene(keys)
    _operator(keys, writer.id)
    device, _snapshot = _second_device(keys)
    studio = _org_studio(keys)
    program = _moved(studio)  # the organization's login of the second program, through the hub's own routes
    moved = _shared_back(studio)
    scene = _Scene(
        keys=keys,
        rng=random.Random(seed),
        writer=writer.id,
        device=device.id,
        came_back=new_id(),
        turned=new_id(),
        plain=new_id(),
        program=program,
        other=UUID(new_id()),
        moved=moved,
        late=new_id(),
        org=keys.org,
        admin=admin.id,
    )
    owners = keys.rows(
        "SELECT owner_id::text, owner_kind FROM hub.credential WHERE id = ANY(%s::uuid[])", [program, moved]
    )
    assert owners == [(keys.org, "org"), (keys.org, "org")]
    for record in (scene.came_back, scene.turned, scene.plain, scene.late):
        _record(meter, writer, record)
    _share(keys, scene.came_back, writer.id)
    hours, days, zero = timedelta(hours=1), timedelta(days=1), timedelta(0)
    _samples_of(keys, scene.came_back, writer.id, scene.moments(26 * hours, 30 * hours, 3), 20)
    _samples_of(keys, scene.came_back, scene.other, scene.moments(4 * hours, 26 * hours, 6), 90)
    _samples_of(keys, scene.came_back, writer.id, scene.moments(zero, 4 * hours, 4), 35)
    for record in (scene.turned, scene.plain):
        _samples_of(keys, record, writer.id, scene.moments(zero, 3 * days, 6), scene.rng.choice([15, 50, 85]))
    # the organization's login: its samples under the organization, before the move under the admin, its former owner
    _samples_of(keys, scene.program, keys.org, scene.moments(zero, 9 * days, 12), 60)
    _samples_of(keys, scene.program, admin.id, scene.moments(9 * days, 10 * days, 1), 95)
    # the record moved and shared back: under the writer before the move, under the organization since
    _samples_of(keys, scene.moved, writer.id, scene.moments(20 * hours, 30 * hours, 3), 30)
    _samples_of(keys, scene.moved, keys.org, scene.moments(zero, 20 * hours, 4), 55)
    # the record named like seat-b: a former owner's sample only, so no own sample before the lagging pass
    _samples_of(keys, scene.late, scene.other, scene.moments(4 * hours, 6 * hours, 1), 75)
    _samples_of(keys, VIEW, writer.id, scene.moments(zero, 30 * hours, 6), 25)
    for _ in range(8):
        scene.put(2 * days, [None, 30, 55, 80])
    return scene


def _arrive(scene: _Scene, *, recent_file: bool = False) -> None:
    """The clock moves and samples arrive: new ones, late ones for steps that already ended (of the token file seat-b
    and of the prepared own records, also in the step that ended right before the last pass), a former owner's, and
    ones before the window of the 5-minute step. A token file's sample lies within a day, so a pass advances its series
    (or, `recent_file`, since the last pass: a pass without budget advances it, never leaves it)."""
    keys, rng = scene.keys, scene.rng
    last_pass = keys.hub.clock()
    ended = courses.window(300, last_pass).until - timedelta(seconds=600)  # the step that ended before the last pass
    moved = rng.choice([300, 1800, 3600, 5400])
    keys.hub.clock.advance(moved)
    gap, zero = timedelta(seconds=moved), timedelta(0)
    _samples_of(keys, scene.came_back, scene.writer, scene.moments(zero, gap, 2), rng.choice([15, 45]))
    _samples_of(keys, scene.program, scene.org, scene.moments(zero, gap, 1), rng.choice([10, 70]))
    _samples_of(keys, scene.moved, scene.org, scene.moments(zero, gap, 1), rng.choice([20, 80]))
    _samples_of(keys, VIEW, scene.writer, scene.moments(zero, gap, 1), rng.choice([5, 65]))
    _samples_of(keys, scene.came_back, scene.other, scene.moments(gap, timedelta(hours=28), 1), 99)
    late = rng.choice([scene.came_back, VIEW, scene.plain, scene.turned])
    _samples_of(keys, late, scene.writer, scene.moments(gap, timedelta(hours=27), 1), 50)
    # late samples of a step that ended before the last pass: a token file's and a prepared record's
    within = timedelta(seconds=rng.randrange(1, 299))
    _put(keys, rng.choice([keys.issuer.id, scene.device]), "seat-b", ended + within, rng.choice([20, 60]))
    _samples_of(keys, scene.plain, scene.writer, [ended + within], rng.choice([25, 75]))
    scene.put(gap if recent_file else timedelta(hours=23), [None, 40, 90])


def _pure(keys: Keys) -> dict[str, str]:
    """The records with samples that have none of another owner than their owner now, with that owner: the records
    the job prepares a series of (`prepared.FOREIGN`)."""
    rows = keys.rows(
        "SELECT c.id::text, c.owner_id::text FROM hub.credential c WHERE EXISTS (SELECT 1 FROM hub.subscription_sample"
        " s WHERE s.credential_id = c.id) AND NOT EXISTS (SELECT 1 FROM hub.subscription_sample s"
        " WHERE s.credential_id = c.id AND s.owner_id <> c.owner_id)"
    )
    return {str(record): str(owner) for record, owner in rows}


Snapshot = dict[int, dict[str, tuple[datetime, history.Query, summary.Columns]]]
"""Per step and series the live parts over the whole window of the pass that prepared it: its time, the window, the
parts."""


def _series_hold(scene: _Scene, label: str, lagging: bool, snapshot: Snapshot) -> dict[int, set[str]]:
    """The prepared series are exactly those of the records without a sample of another owner and of the token files;
    every series the last pass prepared equals the live parts at every step of several spans of every step; a series it
    left (only in a pass that ran out of its budget) equals the live parts of the pass that prepared it (`snapshot`,
    over that pass's window) and is returned per step. The snapshot of this pass is added."""
    keys, now = scene.keys, scene.keys.hub.clock()
    pure = _pure(keys)
    assert not {scene.came_back, scene.program, scene.moved} & set(pure), label
    left_by_step: dict[int, set[str]] = {}
    for step in courses.STEPS:
        left = left_by_step.setdefault(step, set())
        window_of = courses.window(step, now)
        count = history.steps_of(window_of)
        for first in sorted({0, scene.rng.randrange(1, count), scene.rng.randrange(1, count)}):
            span = history.Query(window_of.since + timedelta(seconds=first * step), window_of.until, step)
            stored = _stored_parts(keys, span)
            assert {key for key in stored if key.startswith("r:")} == {
                courses.record_series(record) for record in pure
            }, (label, step)
            live = _live_parts(keys, scene.writer, span, pure)
            for key, (prepared_at, held, columns) in stored.items():
                if key.startswith("f:") and not key.startswith(f"f:{scene.writer}:"):
                    continue
                if prepared_at < now:  # left over the budget: as the pass that prepared it computed it
                    assert lagging, (label, key)
                    left.add(key)
                    at, then, parts = snapshot[step][key]
                    assert at == prepared_at, (label, key)
                    with keys.hub.pool.connection() as connection:
                        series = courses.read(connection, [key], then)[key]
                    whole = history.steps_of(then)
                    _same_columns(
                        summary.prepared_columns(series, then, whole), parts, [True] * whole, f"{label}/{key}"
                    )
                    continue
                assert all(held), (label, key)
                _same_columns(columns, live[key], held, f"{label}/{step}/{first}/{key}")
                if first == 0:
                    snapshot.setdefault(step, {})[key] = (now, span, live[key])
    return left_by_step


Step = tuple[int, float | None, float | None]
"""A row's part of one step: its code and both figures (None: no figure)."""
Live = dict[int, dict[str, dict[int, Step]]]
"""The live parts of the request's rows per step, by row key and the start of a step (Unix ms), over the window."""


def _step(columns: summary.Columns, index: int) -> Step:
    general, fable = _plain_floats([columns.general[index], columns.fable[index]])
    return columns.codes[index], general, fable


def _rows_hold(scene: _Scene, names: dict[str, str], label: str, at_last_pass: Live | None) -> Live:
    """Every row of the request, at two starts of every step: a row computed from its samples (no series: a
    subscription of another owner, a record named like a token file, a record with a sample of another owner) equals
    develop's computation at every step (`_reference`); a row of a series the last pass prepared equals the live row
    (a token file by its decided rule) at every step; a lagging row (its series of an earlier pass) equals the live row
    of that pass (`at_last_pass`, the answer of `_rows_hold` then) in every step its series holds - also the step that
    held that pass's now - and has no part after them. The live rows over each step's window are returned."""
    keys, now = scene.keys, scene.keys.hub.clock()
    pure = _pure(keys)
    live: Live = {}
    for step in courses.STEPS:
        window_of = courses.window(step, now)
        whole = history.steps_of(window_of)
        cut = scene.rng.randrange(0, whole - 1)
        cut_since = window_of.since + timedelta(seconds=cut * step)
        # Review 2 of #2028 at 46899235: also a span whose end cuts its last step, half a second after a whole second
        cut_until = cut_since + timedelta(seconds=scene.rng.randrange(1, (whole - cut) * step), milliseconds=500)
        spans = [(0, window_of.until), (scene.rng.randrange(1, whole), window_of.until), (cut, cut_until)]
        for first, until in spans:
            since = window_of.since + timedelta(seconds=first * step)
            query = {"since": format_time(since), "until": format_time(until), "step": str(step)}
            found, course = _request(keys, scene.writer, query, names)
            expected_rows = _reference(keys, scene.writer, query, names).by_key()
            asked = history.checked(query["since"], query["until"], query["step"], now)
            count = history.steps_of(asked)
            starts = [summary.ms_of(asked.since) + index * step * 1000 for index in range(count)]
            if until == window_of.until and first == 0:
                live[step] = {
                    row.key: {start: _step(expected_rows[row.key], index) for index, start in enumerate(starts)}
                    for row, _columns, _key in found
                }
            for row, columns, key in found:
                tag = f"{label}/{step}/{first}/{row.key}"
                if key is None:
                    assert row.source == "shared" or row.key in names or row.key not in pure, tag
                    _same_columns(columns, expected_rows[row.key], [True] * count, tag)
                    continue
                series = course.series[key]
                if series.prepared_at >= now:
                    _same_columns(columns, expected_rows[row.key], [True] * count, tag)
                    continue
                assert at_last_pass is not None, tag
                held = _held(series, asked, count)
                tail = summary.last_step(asked) is not None
                for index, start in enumerate(starts):
                    expected = at_last_pass[step][row.key][start] if held[index] else (summary.NO_SAMPLE, None, None)
                    if tail and index == count - 1 and held[index]:  # a step the end cuts: from its samples
                        expected = _step(expected_rows[row.key], index)
                    assert _step(columns, index) == expected, (tag, index)
    return live


@pytest.mark.parametrize("seed", [7, 2028])
def test_the_stored_value_of_a_step_depends_only_on_the_samples_and_the_record(
    keys: Keys, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """The invariant of the prepared course (option 3 of #2028, the orchestrator's order on Review 1 pass 9 of
    51cf40ee): a stored step is the computation from the samples of its series at the series' preparation, never of
    the pass, the window, the start of the period or another series. Only token files and own records without a sample
    of another owner are prepared; every other row is computed by the request from its samples as develop computes it.
    A seeded scene of every kind of row: the token files Seat-A and seat-b of two devices (read and unread samples),
    the writer's own records VIEW and a further one that only ever has the writer's samples (prepared), a further one
    that gets a former owner's sample in the last turn (its series goes), a further record that came back from another
    owner (that owner's samples before and inside the windows), NAMED (named like Seat-A, no samples of its own) and a
    record named like seat-b whose only sample before the lagging pass is a former owner's (both computed with develop's
    fold), the shared record POOL, the organization's login of the second program (the admin's own login moved there
    through the hub's transfer routes) and a further record the writer moved to the organization and shared back (both
    subscriptions of another owner). Passes move the clock over hours (fills and advances); between them samples
    arrive, also late ones of token files and own records into steps that already ended - the step that ended right
    before the last pass too - and ones before the windows, and one pass runs out of its budget, so series it left keep
    the parts of their last preparation (lagging). In the lagging turn the reviewer's scene of pass 9: seat-b reads 60 %
    late in the step that ended before the last pass and the record named like it gets its owner's first sample there.
    After every pass every series it prepared equals the live parts at every step of several spans of every step and a
    series it left the live parts of the pass that prepared it; every row of the request equals, at two starts of every
    step, develop's computation (a row without a series), the live row (a series of this pass), or the live row of the
    pass that prepared its series in the steps it holds and nothing after them (a lagging series)."""
    scene = _invariant_scene(keys, seed)
    names = {NAMED: summary.name_key("Seat-A"), scene.late: summary.name_key("seat-b")}
    at_last_pass: Live | None = None
    snapshot: Snapshot = {}
    for turn in range(4):
        lagging = turn == 2
        last_pass = keys.hub.clock()
        if lagging:
            # the token files' samples stored long before: a pass reads back `LATE_SECONDS` of the database's clock,
            # which the whole test takes less than, so an old sample of seat-b would make its series a fill again
            owner.execute("ALTER TABLE hub.operator_sample DISABLE TRIGGER USER")
            owner.execute("UPDATE hub.operator_sample SET stored_at = now() - interval '2 hours'")
            owner.execute("ALTER TABLE hub.operator_sample ENABLE TRIGGER USER")
        if turn:
            _arrive(scene, recent_file=lagging)
        if turn == 3:
            _samples_of(keys, scene.turned, scene.other, [keys.hub.clock() - timedelta(hours=30)], 70)
        before: dict[int, dict[str, tuple[datetime, list[bool], summary.Columns]]] = {}
        if lagging:
            # Review 1 pass 9 of 51cf40ee: in the step that ended before the last pass seat-b reads 60 % late and the
            # record named like it gets its owner's first sample
            ended = courses.window(300, last_pass).until - timedelta(seconds=600)
            _put(keys, keys.issuer.id, "seat-b", ended + timedelta(seconds=290), 60)
            _samples_of(keys, scene.late, scene.writer, [ended + timedelta(seconds=240)], 45)
            # ten days back: the series of VIEW of every step is filled again, and the pass has no budget, so it lags
            _samples_of(keys, VIEW, scene.writer, [keys.hub.clock() - timedelta(days=10)], 85)
            _samples_of(keys, scene.late, scene.other, [keys.hub.clock() - timedelta(days=10)], 10)
            monkeypatch.setattr(prepared, "BUDGET_SECONDS", -1.0)
            before = {step: _stored_parts(keys, courses.window(step, keys.hub.clock())) for step in courses.STEPS}
        done = run_pass(keys.hub)
        monkeypatch.setattr(prepared, "BUDGET_SECONDS", 20.0)
        left = _series_hold(scene, f"{seed}/{turn}", lagging, snapshot)
        if lagging:
            assert done.left > 0
            assert courses.record_series(VIEW) in left[300]
            assert all(courses.file_series(scene.writer, "seat-b") not in keys_left for keys_left in left.values())
            for step, parts in before.items():
                window_of = courses.window(step, keys.hub.clock())
                found = _stored_parts(keys, window_of)
                count = history.steps_of(window_of)
                for key in left[step] & set(parts):  # as its last preparation left it
                    _same_columns(found[key][2], parts[key][2], [True] * count, f"left {step}/{key}")
        if turn == 3:
            assert courses.record_series(scene.turned) not in _stored_parts(keys, courses.window(300, keys.hub.clock()))
        at_last_pass = _rows_hold(scene, names, f"{seed}/{turn}", at_last_pass)


def _probes(connection: Any, statement: str, params: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Every node of the executed plan of `statement` that reads a table of samples, with the node above it
    (`EXPLAIN (ANALYZE, FORMAT JSON)`)."""
    [(found,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params).fetchall()
    document = json.loads(found) if isinstance(found, str) else found
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def walk(node: dict[str, Any], parent: dict[str, Any]) -> None:
        if node.get("Relation Name") in ("subscription_sample", "operator_sample"):
            pairs.append((parent, node))
        for child in node.get("Plans", []):
            walk(child, node)

    walk(document[0]["Plan"], {})
    return pairs


def _one_row_per_probe(pairs: list[tuple[dict[str, Any], dict[str, Any]]], indexes: set[str], loops: int) -> None:
    """Each read of the samples is a probe of one row (a `LIMIT 1` over an index scan in the index's order), made at
    most `loops` times: the rows the statement reads from the table do not grow with the samples of the piece, whatever
    the visibility map holds (an index-only scan of the keys read each key from the table while its page was not
    all-visible, V11). The probe of every sample of a token file may run less often: the planner skips it for a step
    with a read sample."""
    assert {node["Index Name"] for _parent, node in pairs} == indexes
    for parent, node in pairs:
        assert (parent.get("Node Type"), node["Node Type"]) == ("Limit", "Index Scan"), node
        assert 0 < node["Actual Loops"] <= loops, node
        assert node["Actual Rows"] <= 1, node


def test_a_piece_reads_one_row_of_the_samples_per_record_and_step(keys: Keys) -> None:
    """Review 2 of #2028 at c8cbc3e3: the pieces of the records' series (`history.PIECE_SAMPLES`, its owner's samples)
    probe one row per record and step, so a statement reads at most `prepared.STEP_ROWS` rows of the table
    (`prepared.batch_size`) also on a table autovacuum never vacuumed."""
    user, records, query = _records(keys)
    span = history.checked(query["since"], query["until"], query["step"], keys.hub.clock())
    steps = history.steps_of(span)
    ids = [UUID(record) for record in records]
    params = history._params(span, ids=ids, owners=[UUID(user)] * len(ids), steps=steps)
    with keys.hub.pool.connection() as connection:
        own = _probes(connection, history.PIECE_SAMPLES, params)
    _one_row_per_probe(own, {"subscription_sample_owner_bucket"}, len(ids) * steps)


def test_a_piece_reads_two_rows_of_a_token_file_per_device_and_step(keys: Keys) -> None:
    """The same of the token files' pieces (`history.LABEL_SAMPLES`): per device that lists a file and step one probe
    of its newest read sample (`operator_sample_read`) and one of its newest sample (the primary key), so a statement
    reads at most two rows of the table per device, file and step (`prepared.file_sizes`)."""
    writer = keys.bill.meter.scene.writer
    fixed_scene(keys)
    _operator(keys, writer.id)
    now = keys.hub.clock()
    span = courses.window(300, now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        found = summary.operator_file_rows(connection, UUID(writer.id), platform, now)
        assert found.labels
        for org in found.orgs:
            files = connection.execute(
                f"SELECT count(*) FROM ({history.CURRENT_FILES}) c WHERE c.label = ANY(%(labels)s)",
                {"org": org, "labels": found.labels},
            ).fetchone()
            assert files is not None
            assert files[0] > 0
            steps = history.steps_of(span)
            params = history._params(span, org=org, labels=found.labels, steps=steps)
            pairs = _probes(connection, history.LABEL_SAMPLES, params)
            _one_row_per_probe(pairs, {"operator_sample_read", "operator_sample_pkey"}, files[0] * steps)
            # the sample before the piece: the same two probes per device and file, once (Review 1 of #2028 at
            # be38a4ba: the former `OPERATOR_BEFORE` read every sample of a device and file before the piece from the
            # table)
            pairs = _probes(connection, history.LABEL_BEFORE, params)
            _one_row_per_probe(pairs, {"operator_sample_read", "operator_sample_pkey"}, files[0])
            # the live computation's sample before the span: the same probes for every file the devices list
            every = connection.execute(f"SELECT count(*) FROM ({history.CURRENT_FILES}) c", {"org": org}).fetchone()
            assert every is not None
            pairs = _probes(connection, history.OPERATOR_BEFORE, params)
            _one_row_per_probe(pairs, {"operator_sample_read", "operator_sample_pkey"}, every[0])


_COPY = (
    "INSERT INTO hub.{table} SELECT (jsonb_populate_record(NULL::hub.{table}, to_jsonb(t) || %s)).* FROM hub.{table} t"
    " WHERE t.{key} = %s"
)


def _many_devices(keys: Keys, owner: psycopg.Connection[Any], count: int) -> list[str]:
    """`count` further platform devices of the organization, copies of the issuer, each listing the issuer's token
    files and with samples of seat-b of its own over the last 41 buckets: later by its number of seconds, at its own
    figure (10 % per number), without every second bucket for an even number and unread in every third bucket by its
    number, so the newest read sample of a step comes from different devices."""
    template = keys.issuer.id
    assert keys.rows("SELECT kind FROM hub.device WHERE id = %s", template) == [("platform",)]
    devices = []
    for number in range(1, count + 1):
        device = new_id()
        for table, key, field in (
            ("principal", "id", "id"),
            ("device", "id", "id"),
            ("org_member", "principal_id", "principal_id"),
            ("operator_quota", "device_id", "device_id"),
        ):
            owner.execute(_COPY.format(table=table, key=key), (Jsonb({field: device}), template))
        owner.execute(
            "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry)"
            " SELECT %(device)s, 'seat-b', %(newest)s - i * interval '5 minutes',"
            " %(newest)s - i * interval '5 minutes' + %(number)s * interval '1 second',"
            " CASE WHEN (%(number)s + i) %% 3 = 0 THEN (e.entry - 'fetched_at') ELSE e.entry || jsonb_build_object("
            "'fetched_at', to_char((%(newest)s - i * interval '5 minutes') AT TIME ZONE 'UTC', %(iso)s)) END"
            " || jsonb_build_object('used_percent', 10 * %(number)s)"
            " FROM generate_series(0, 40) i, (SELECT o.entry FROM hub.operator_sample o"
            " WHERE o.device_id = %(template)s AND o.label = 'seat-b' ORDER BY o.bucket DESC LIMIT 1) e"
            " WHERE %(number)s %% 2 = 1 OR i %% 2 = 0",
            {
                "device": device,
                "number": number,
                "template": template,
                "newest": bucket_start(keys.hub.clock()),
                "iso": 'YYYY-MM-DD"T"HH24:MI:SS.000"Z"',
            },
        )
        devices.append(device)
    return devices


def test_a_file_of_many_devices_is_read_in_parts_as_in_one_statement(
    keys: Keys, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2028 at ceb130ce: a token file that more than `FILE_TRIPLES` devices list is read in parts of its
    devices (`prepared.device_parts`, `history.LABEL_BEFORE_PART`, `LABEL_SAMPLES_PART`), merged as the one statement
    chooses across devices (a read sample first, then the newest bucket and the later `at`): seat-b listed by 8
    devices, `FILE_TRIPLES` 3, gives the rows of the one statement, for parts of 3 / 3 / 2 devices and of one."""
    writer = keys.bill.meter.scene.writer
    fixed_scene(keys)
    _operator(keys, writer.id)
    _many_devices(keys, owner, 7)
    monkeypatch.setattr(prepared, "FILE_TRIPLES", 3)
    now = keys.hub.clock()
    with keys.hub.pool.connection() as connection:
        listing = history.file_devices(connection, UUID(keys.org))
        devices = sorted(listing["seat-b"])
        assert len(devices) == 8
        for step in (300, 1800):
            window = courses.window(step, now)
            pieces = [window, *prepared.pieces(window.since, window.until, step, step)]
            for piece in [*pieces[:6], *pieces[-3:]]:
                one = history.operator_label_rows(connection, UUID(keys.org), ["seat-b"], piece)
                parts = prepared.device_parts(listing, ["seat-b"], history.steps_of(piece))
                assert parts is not None
                assert all(len(part) * history.steps_of(piece) <= 3 or len(part) == 1 for part in parts)
                by_three = [devices[0:3], devices[3:6], devices[6:]]
                for chosen in (parts, by_three):
                    found = history.operator_label_rows(connection, UUID(keys.org), ["seat-b"], piece, chosen)
                    assert found == one, (step, piece, chosen)
            if step == 300:  # the choice is made across devices: steps of different devices' figures
                whole = history.operator_label_rows(connection, UUID(keys.org), ["seat-b"], window)
                assert len({row[2].get("used_percent") for row in whole}) > 3
    assert prepared.device_parts(listing, ["seat-b"], 1) == [devices[0:3], devices[3:6], devices[6:]]
    assert prepared.device_parts({"x": devices[:3]}, ["x"], 1) is None


def test_no_statement_of_a_file_of_many_devices_reads_more_than_its_triples(
    keys: Keys, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the floor of `file_sizes` (one file, one step) a file of 8 devices with `FILE_TRIPLES` 3 is read in parts of
    at most 3 devices: every statement probes at most two rows per device of its part (at most 2 x `FILE_TRIPLES`
    rows), and the pass gives the course computed from every sample."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    _many_devices(keys, owner, 7)
    monkeypatch.setattr(prepared, "FILE_TRIPLES", 3)
    monkeypatch.setattr(prepared, "BUDGET_SECONDS", 10.0**6)
    calls: list[tuple[int, int, list[int] | None]] = []
    read = history.operator_label_rows

    def counted(connection: Any, org: UUID, labels: list[str], piece: Any, parts: Any = None, **more: Any) -> Any:
        sizes = None if parts is None else [len(part) for part in parts]
        calls.append((len(labels), history.steps_of(piece), sizes))
        return read(connection, org, labels, piece, parts, **more)

    monkeypatch.setattr(history, "operator_label_rows", counted)
    run_pass(keys.hub)
    assert any(sizes is not None for _labels, _steps, sizes in calls)
    for labels, steps, sizes in calls:
        if sizes is not None:
            assert all(labels * size * steps <= 3 for size in sizes), (labels, steps, sizes)
    monkeypatch.setattr(history, "operator_label_rows", read)
    window = courses.window(300, keys.hub.clock())
    piece = history.Query(window.until - timedelta(seconds=300), window.until, 300)
    with keys.hub.pool.connection() as connection:
        devices = sorted(history.file_devices(connection, UUID(keys.org))["seat-b"])
        params = history._params(piece, org=UUID(keys.org), labels=["seat-b"], steps=1)
        for part in (devices[0:3], devices[3:6], devices[6:]):
            pairs = _probes(connection, history.LABEL_SAMPLES_PART, {**params, "devices": [UUID(d) for d in part]})
            _one_row_per_probe(pairs, {"operator_sample_read", "operator_sample_pkey"}, len(part))
            assert sum(node["Actual Loops"] for _parent, node in pairs) <= 2 * 3
    _same_course(keys, writer.id, query)


@pytest.mark.parametrize("text", ["SELECT 1", "SELECT 1 AND x AND x"])
def test_a_derived_statement_refuses_a_part_it_does_not_find_exactly_once(text: str) -> None:
    """`history._replaced` derives a statement from another one only when the part to replace occurs exactly once:
    a part found nowhere or twice refuses the derivation at import instead of a wrong statement."""
    with pytest.raises(ValueError, match="AND x"):
        history._replaced(text, "AND x", "AND y")
    assert history._replaced("SELECT 1 AND x", "AND x", "AND y") == "SELECT 1 AND y"


def test_a_change_of_the_rule_computes_every_series_again(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2028 at c8cbc3e3: a prepared part is a figure of the rule of its pass. A change of the rule raises
    `courses.RULE`, which every scope names: the request then reads no part of the old rule (an own record is computed
    from its samples, a token file has no figure, never one of the old rule), and the next pass computes every series
    again over its whole window, as a first fill;
    the course then equals the one computed from every sample."""
    user, records, query = _records(keys)
    run_pass(keys.hub)
    before = {row[0] for row in keys.rows("SELECT DISTINCT scope FROM hub.subscription_course_series")}
    assert all(scope.startswith(f"{courses.RULE}|") for scope in before)
    monkeypatch.setattr(courses, "RULE", courses.RULE + 1)
    # an own record's series of the old rule is none of the caller: the request computes the record from its samples
    found, _prepared = _request(keys, user, query, {})
    assert {row.key: key for row, _columns, key in found} == dict.fromkeys(records)
    assert _without_time(_course(keys, query)["general"]["history"]) == _computed(keys, user, query)[False]
    keys.hub.clock.advance(300)
    again = run_pass(keys.hub)
    assert (again.filled, again.advanced, again.left) == (len(records) * len(courses.STEPS), 0, 0)
    after = {row[0] for row in keys.rows("SELECT DISTINCT scope FROM hub.subscription_course_series")}
    assert all(scope.startswith(f"{courses.RULE}|") for scope in after)
    assert _without_time(_course(keys, query)["general"]["history"]) == _computed(keys, user, query)[False]


def test_before_the_first_complete_pass_a_record_is_computed_from_its_samples(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first pass after the release runs out of its budget after the first record's series: the record with its
    series takes it, the other record is computed from its samples as before #2028 (option 3: an own record without its
    series), so the course equals the computed one at once, never a partial course. A token file has no part until a
    pass prepared every series with samples (`filled_at`, the test of a token file before the first complete pass)."""
    user, records, query = _records(keys)
    fill = prepared._record_steps

    def once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        found = fill(*args, **kwargs)
        monkeypatch.setattr(prepared, "BUDGET_SECONDS", -1.0)  # the budget is used up after this batch
        return found

    monkeypatch.setattr(prepared, "batch_size", lambda _seconds, step=None: 1)
    monkeypatch.setattr(prepared, "_record_steps", once)
    first = run_pass(keys.hub)
    assert first.filled == 1
    assert first.left > 0
    assert keys.rows("SELECT discovered, filled_at FROM hub.subscription_course_pass") == [(False, None)]
    # one record's series of the 5-minute step is prepared (the first in the order of the records), the other's not
    assert keys.rows(
        "SELECT count(*) FROM hub.subscription_course_series WHERE series = ANY(%s) AND step = 300",
        [courses.record_series(record) for record in records],
    ) == [(1,)]
    answer = _course(keys, query)
    assert answer["general"]["history"]["prepared_at"] == format_time(keys.hub.clock())
    assert _without_time(answer["general"]["history"]) == _computed(keys, user, query)[False]
    monkeypatch.undo()
    run_pass(keys.hub)
    answer = _course(keys, query)
    assert answer["general"]["history"]["prepared_at"] == format_time(keys.hub.clock())
    assert _without_time(answer["general"]["history"]) == _computed(keys, user, query)[False]


def test_a_token_file_has_no_part_before_the_first_complete_pass(keys: Keys) -> None:
    """Before a pass prepared every series with samples (`filled_at` None) no token file has a part (no sample in any
    step, `summary.prepared_steps`): the course of the files would be a partial one; after it the file takes its
    series."""
    writer = keys.bill.meter.scene.writer
    fixed_scene(keys)
    _operator(keys, writer.id)
    span = courses.window(300, keys.hub.clock())
    query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
    found, prepared_course = _request(keys, writer.id, query, {})
    files = [columns for row, columns, _key in found if row.source == "operator"]
    assert files
    assert prepared_course.filled_at is None
    assert all(set(columns.codes) == {summary.NO_SAMPLE} for columns in files)
    run_pass(keys.hub)
    found, prepared_course = _request(keys, writer.id, query, {})
    assert prepared_course.filled_at == keys.hub.clock()
    assert any(summary.FRESH in columns.codes for row, columns, _key in found if row.source == "operator")


@pytest.mark.parametrize(
    ("step", "back", "shift", "pointer"),
    [
        ("600", 3600, 0, "/step"),  # no step of the web
        ("300", 3600, 60, "/since"),  # off the grid of its step
        ("300", 33 * 3600, 0, "/since"),  # longer than the longest range of the step (24 hours)
        ("300", 2 * 86_400, 0, "/since"),  # an hour that ended yesterday
        ("1800", 8 * 86_400, 0, "/since"),
        ("21600", 92 * 86_400, 0, "/since"),
    ],
)
def test_a_span_the_hub_prepares_no_course_for_is_refused(
    keys: Keys, step: str, back: int, shift: int, pointer: str
) -> None:
    """`since` `back` seconds before now on the grid of the step (moved by `shift`), an hour long."""
    grid = int(step) if int(step) in courses.STEPS else 300
    since = datetime.fromtimestamp((int(keys.hub.clock().timestamp()) - back) // grid * grid + shift, UTC)
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1)), "step": step}
    answer = keys.bill.meter.scene.writer.browser.get(SUMMARY, params=query, extensions={"contract": False})
    assert answer.status_code == 400, answer.text
    assert answer.json() == {"error": "request_invalid", "detail": {"pointers": [pointer]}}


@pytest.mark.parametrize("range_id", ["1h", "5h", "24h", "7d", "30d", "90d"])
@pytest.mark.parametrize("behind", [0, 299])
def test_the_spans_of_the_web_and_the_tool_are_prepared(range_id: str, behind: int) -> None:
    """The spans the web (`historyWindow(leadRange(range))`) and the agent tool (`subsummary.history`) ask, also from
    a clock up to a step of 5 minutes behind the hub's, start within the window of their step (`courses.checked`)."""
    seconds, step = subsummary.RANGES[range_id]
    now = parse_time("2026-12-22T18:00:01.000Z")  # just after a step of every range: a clock behind is one step back
    until = (int(now.timestamp()) - behind) // step * step + step
    for since in (until - seconds - step, until - seconds):  # the web's lead step, the tool's range
        span = history.Query(datetime.fromtimestamp(since, UTC), datetime.fromtimestamp(until, UTC), step)
        courses.checked(span, now)


def test_steps_after_the_preparation_have_no_figure(keys: Keys) -> None:
    """A span after the series' last preparation (the job has not passed since): every step without a figure, the
    course's time the preparation's."""
    _records(keys)
    run_pass(keys.hub)
    prepared_at = keys.hub.clock()
    keys.hub.clock.advance(3 * 3600)
    span = courses.window(300, keys.hub.clock())
    later = {"since": format_time(span.until - timedelta(hours=1)), "until": format_time(span.until), "step": "300"}
    found = _course(keys, later)["general"]["history"]
    assert len(found["x"]) == 12
    assert all(value is None for line in found["lines"] for value in line["values"])
    assert found["prepared_at"] == format_time(prepared_at)
    assert found["since"] == later["since"]


def test_a_pass_advances_and_takes_a_late_sample(keys: Keys) -> None:
    """The second pass reads only what came since the first (no first fill), also a sample stored late for an earlier
    step; the course then equals the one computed from every sample."""
    user, records, query = _records(keys)
    first = run_pass(keys.hub)
    assert first.filled > 0
    meter = keys.bill.meter
    keys.hub.clock.advance(600)
    late = bucket_start(keys.hub.clock()) - timedelta(minutes=90)
    sample = keys.rows(
        "SELECT reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s"
        " ORDER BY bucket DESC LIMIT 1",
        records[1],
    )[0]
    keys.bill.meter.execute(
        "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        records[1],
        user,
        late,
        late + timedelta(seconds=30),
        Jsonb({**sample[0], "windows": [window("five_hour", 3, meter.time(3600))]}),
        Jsonb(sample[1]),
        Jsonb(sample[2]),
    )
    second = run_pass(keys.hub)
    assert (second.filled, second.left) == (0, 0)
    assert second.advanced > 0
    span = courses.window(300, keys.hub.clock())
    query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
    expected = _computed(keys, user, query)
    assert _without_time(_course(keys, query)["general"]["history"]) == expected[False]


def _share(keys: Keys, record: str, owner: str) -> None:
    """The record shared (a `hub.subscription_use` of its owner for every organization's pool): the members read it as
    a shared row, which the request computes live by the rule of develop."""
    keys.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
        " VALUES (%s, %s, true, '[]', now())",
        record,
        owner,
    )


def _parts_of(keys: Keys, series: str) -> dict[int, tuple[bytes, bytes, bytes]]:
    """The stored parts of `series` per step."""
    rows = keys.rows("SELECT step, codes, general, fable FROM hub.subscription_course_series WHERE series = %s", series)
    return {step: (bytes(codes), bytes(general), bytes(fable)) for step, codes, general, fable in rows}


def test_a_token_file_takes_what_was_stored_while_its_user_was_no_operator(
    keys: Keys, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same of a token file's series (Review 2 of #2028 at 423a1fe4): a changed sample of seat-b 20 minutes back is
    stored while the writer is no operator, so the pass that reads it as stored since prepares no token file of the
    writer; once the writer is an operator again, the next pass computes the writer's files over their whole windows,
    and the course equals the one computed from every sample."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    run_pass(keys.hub)
    files = keys.rows(
        "SELECT count(*) FROM hub.subscription_course_series WHERE series LIKE %s", courses.file_series(writer.id, "%")
    )[0][0]
    assert files >= 2 * len(courses.STEPS)  # Seat-A and seat-b
    device, entry = keys.rows(
        "SELECT device_id, entry FROM hub.operator_sample WHERE label = 'seat-b' ORDER BY bucket DESC LIMIT 1"
    )[0]
    late = bucket_start(keys.hub.clock()) - timedelta(minutes=20)
    keys.bill.meter.execute(
        history.UPSERT_OPERATOR,
        device,
        "seat-b",
        late,
        late + timedelta(seconds=10),
        Jsonb({**entry, "used_percent": 55, "state": "usable", "until": None}),
    )
    monkeypatch.setattr(summary, "operators", lambda _platform: [])
    keys.hub.clock.advance(300)
    run_pass(keys.hub)
    monkeypatch.undo()
    _settled(keys)
    keys.hub.clock.advance(300)
    again = run_pass(keys.hub)
    series = courses.file_series(writer.id, "seat-b")
    found = _parts_of(keys, series)
    # the same parts as a series computed from every sample (a first fill at the same now)
    owner.execute("DELETE FROM hub.subscription_course_series WHERE series = %s", (series,))
    run_pass(keys.hub)
    assert found == _parts_of(keys, series)
    _same_course(keys, writer.id, query)
    assert (again.filled, again.left) == (files, 0)  # every token file of the writer, of every step


def test_a_token_file_reset_at_the_end_of_a_piece_is_the_entry_of_its_last_step(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """Review 2 of #2028 at 7eb5215d: a first fill of seat-b at step 300 reads pieces of 30,000 s (`file_sizes`, one
    device), and the last step of a piece is taken at exactly the piece's end (`summary.series_steps`). A sample of
    seat-b 20 minutes before the second piece's end, its five-hour window at 80 % resetting at exactly that end: the
    later entries are built up to the end of the whole span, not of the piece (`summary.course_of`, `later_until`), so
    that step holds the entry after the reset, as the course computed from every sample; the same with the reset one
    step before and one step after the end."""
    writer = keys.bill.meter.scene.writer
    names_of = fixed_scene(keys)["names"]
    _operator(keys, writer.id)
    span = courses.window(300, keys.hub.clock())
    size, longest = prepared.file_sizes((span.until - span.since).total_seconds(), 1, 300)
    assert (size, longest) == (1, 30_000)
    end = span.since + timedelta(seconds=2 * longest)  # the end of the second piece of the first fill
    assert end in {piece.until for piece in prepared.pieces(span.since, span.until, 300, longest)}
    since = span.until - timedelta(days=1)
    at = end - timedelta(minutes=20)
    assert since < at < end < span.until
    query = {"names": names_of, "since": format_time(since), "until": format_time(span.until), "step": "300"}
    names = dict(item.split(":", 1) for item in names_of.split(","))
    series = courses.file_series(writer.id, "seat-b")
    week = format_time(end + timedelta(days=3))
    for shift in (-300, 0, 300):  # a step before the piece's end, at it, a step after it
        windows = [window("five_hour", 80, format_time(end + timedelta(seconds=shift))), window("seven_day", 20, week)]
        entry = _subscription("seat-b", "usable", fetched_at=format_time(at), windows=windows)
        keys.bill.meter.execute(history.UPSERT_OPERATOR, keys.issuer.id, "seat-b", bucket_start(at), at, Jsonb(entry))
        owner.execute("DELETE FROM hub.subscription_course_series WHERE series = %s", (series,))
        run_pass(keys.hub)  # seat-b filled over its whole window, in pieces
        expected = _computed(keys, writer.id, query, names)
        answer = _course(keys, query)
        for fable, key in ((False, "general"), (True, "fable")):
            assert _without_time(answer[key]["history"]) == expected[fable], shift
        owner.execute("DELETE FROM hub.operator_sample WHERE label = 'seat-b' AND bucket = %s", (bucket_start(at),))


STEP = 1800
"""The step of the token files' samples before a piece below: steps of 1800 s and longer hold a read sample and the
unread ones after it (the runner reports `fetched_at` null after a restart until its next read)."""


class _At:
    """The hub's context of a pass at `moment` (`prepared.prepare_courses` at an earlier time)."""

    def __init__(self, hub: Any, moment: datetime) -> None:
        self.pool, self.config, self._moment = hub.pool, hub.config, moment

    def clock(self) -> datetime:
        return self._moment


def _files_only(keys: Keys, owner: psycopg.Connection[Any], *, second: bool = False) -> tuple[str, dict[str, str]]:
    """The fixed scene with its operator (and with `second` the scene's org device as a second platform device that
    lists seat-b, `_second_device`) and no token-file sample yet; the request's `names` and their mapping."""
    writer = keys.bill.meter.scene.writer
    names_of = fixed_scene(keys)["names"]
    _operator(keys, writer.id)
    if second:
        _second_device(keys)
    owner.execute("DELETE FROM hub.operator_sample")
    return names_of, dict(item.split(":", 1) for item in names_of.split(","))


def _put(keys: Keys, device: Any, label: str, at: datetime, used: int | None) -> None:
    """A sample of the token file `label` of `device` at `at`: read then with its five hours at `used` %, or with
    `used` None one the device reports unread (`fetched_at` null)."""
    week = format_time(keys.hub.clock() + timedelta(days=3))
    if used is None:
        entry = _subscription(label, "usable", readable=False)
    else:
        windows = [window("five_hour", used, week), window("seven_day", 20, week)]
        entry = _subscription(label, "usable", fetched_at=format_time(at), windows=windows)
    keys.bill.meter.execute(history.UPSERT_OPERATOR, device, label, bucket_start(at), at, Jsonb(entry))


def _seat_a_from(keys: Keys, start: datetime) -> None:
    """Seat-A of the issuer read every 10 minutes from `start` to now: the line of the token files has a fresh
    measurement in every step, so seat-b's part counts in its value."""
    at = start
    while at < keys.hub.clock():
        _put(keys, keys.issuer.id, "Seat-A", at, 70)
        at += timedelta(minutes=10)


def _week_of(keys: Keys, names_of: str) -> dict[str, str]:
    """The request's span of the step `STEP`: its longest range, ending with the step that holds now."""
    span = courses.window(STEP, keys.hub.clock())
    since = span.until - timedelta(seconds=courses.STEPS[STEP])
    return {"names": names_of, "since": format_time(since), "until": format_time(span.until), "step": str(STEP)}


def _fill_end(keys: Keys) -> datetime:
    """The end of a piece of the first fill of the token files at `STEP` (`prepared.file_sizes`, `pieces`), at least
    three hours before now."""
    now = keys.hub.clock()
    span = courses.window(STEP, now)
    with keys.hub.pool.connection() as connection:
        listing = history.file_devices(connection, UUID(keys.org))
    devices = max(len(found) for found in listing.values())
    _size, longest = prepared.file_sizes((span.until - span.since).total_seconds(), devices, STEP)
    ends = [piece.until for piece in prepared.pieces(span.since, span.until, STEP, longest)]
    return max(moment for moment in ends if moment <= now - timedelta(hours=3))


def _same_files_course(keys: Keys, query: dict[str, str], names: dict[str, str]) -> None:
    expected = _computed(keys, keys.bill.meter.scene.writer.id, query, names)
    answer = _course(keys, query)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable], key


def test_a_read_sample_and_an_unread_one_before_a_piece_of_a_first_fill(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """Review 1 of #2028 at be38a4ba: the issuer reads seat-b 25 minutes before the end of a piece of the first fill
    at step 1800 and reports it unread 15 minutes later, in the same step. The whole span chooses the step's read
    sample, so the steps after the piece take it (`summary.FileSeries.before`); the piece after it starts with the
    same sample (`history.LABEL_BEFORE`: the newest read sample before the piece), not the device's newest sample,
    the unread one, which has no figure. The course equals the one computed from every sample."""
    names_of, names = _files_only(keys, owner)
    end = _fill_end(keys)
    _put(keys, keys.issuer.id, "seat-b", end - timedelta(minutes=25), 40)
    _put(keys, keys.issuer.id, "seat-b", end - timedelta(minutes=10), None)
    _seat_a_from(keys, end - timedelta(minutes=30))
    owner.execute("DELETE FROM hub.subscription_course_series")
    run_pass(keys.hub)
    _same_files_course(keys, _week_of(keys, names_of), names)


def test_a_read_sample_and_an_unread_one_before_an_incremental_pass(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    """The same between passes: each pass computes a series again from the step of its last preparation
    (`prepared._start`), whose piece starts with the sample before it. seat-b read 5 minutes into a step and reported
    unread 15 minutes later; passes at 25, 35 and 65 minutes into that step and one at now: the steps after it take the
    read sample, as the course computed from every sample."""
    names_of, names = _files_only(keys, owner)
    now = keys.hub.clock()
    span = courses.window(STEP, now)
    start = prepared._step_start(now - timedelta(minutes=90), STEP)
    _put(keys, keys.issuer.id, "seat-b", start + timedelta(minutes=5), 40)
    _put(keys, keys.issuer.id, "seat-b", start + timedelta(minutes=20), None)
    _seat_a_from(keys, start - timedelta(minutes=30))
    # stored long before the passes: only the step of the last preparation makes a pass compute the steps again
    owner.execute("ALTER TABLE hub.operator_sample DISABLE TRIGGER USER")
    owner.execute("UPDATE hub.operator_sample SET stored_at = now() - interval '2 hours'")
    owner.execute("ALTER TABLE hub.operator_sample ENABLE TRIGGER USER")
    owner.execute("UPDATE hub.subscription_sample SET stored_at = now() - interval '2 hours'")
    owner.execute("DELETE FROM hub.subscription_course_series")
    for minutes in (25, 35, 65):
        prepared.prepare_courses(_At(keys.hub, start + timedelta(minutes=minutes)))
    run_pass(keys.hub)
    since = format_time(span.until - timedelta(hours=12))
    query = {"names": names_of, "since": since, "until": format_time(span.until), "step": str(STEP)}
    _same_files_course(keys, query, names)


def test_an_older_read_sample_of_one_device_wins_over_a_newer_unread_one_of_another(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """Across devices: the issuer read seat-b in the step before the last one of a piece and reported it unread 5
    minutes later, and a second device reported it unread in the last step. The whole span takes the issuer's read
    sample of the older step (`summary.FileSeries` prefers a read one over every newer unread one), so the piece after
    it starts with it, not with the newest of the devices' newest samples; the parts of the devices give the same."""
    names_of, names = _files_only(keys, owner, second=True)
    second = keys.device.id
    end = _fill_end(keys)
    _put(keys, keys.issuer.id, "seat-b", end - timedelta(minutes=55), 40)
    _put(keys, keys.issuer.id, "seat-b", end - timedelta(minutes=50), None)
    _put(keys, second, "seat-b", end - timedelta(minutes=20), None)
    _seat_a_from(keys, end - timedelta(minutes=60))
    owner.execute("DELETE FROM hub.subscription_course_series")
    run_pass(keys.hub)
    _same_files_course(keys, _week_of(keys, names_of), names)
    piece = history.Query(end, end + timedelta(seconds=STEP), STEP)
    with keys.hub.pool.connection() as connection:
        one = history.operator_label_rows(connection, UUID(keys.org), ["seat-b"], piece)
        parts = [[keys.issuer.id], [second]]
        assert history.operator_label_rows(connection, UUID(keys.org), ["seat-b"], piece, parts) == one
    assert [(row[1], row[2]["fetched_at"]) for row in one] == [
        (end - timedelta(minutes=55), format_time(end - timedelta(minutes=55)))
    ]


def _before_the_window(keys: Keys, origin: datetime) -> None:
    """seat-b before the window from `origin`: the issuer read it 20 minutes before at 40 % and reported it unread 15
    minutes later, the second device read it 25 minutes before at 30 %; inside the window the issuer reads it two hours
    after `origin` at 50 % and reports it unread 10 minutes later."""
    second = keys.device.id
    _put(keys, keys.issuer.id, "seat-b", origin - timedelta(minutes=20), 40)
    _put(keys, keys.issuer.id, "seat-b", origin - timedelta(minutes=5), None)
    _put(keys, second, "seat-b", origin - timedelta(minutes=25), 30)
    _put(keys, keys.issuer.id, "seat-b", origin + timedelta(hours=2), 50)
    _put(keys, keys.issuer.id, "seat-b", origin + timedelta(hours=2, minutes=10), None)


def _line_values(keys: Keys, query: dict[str, str]) -> list[float | None]:
    """The answered values of the line of the token files (the workspace's) of `query`."""
    [line] = [line for line in _course(keys, query)["general"]["history"]["lines"] if line["category"] == "workspace"]
    values: list[float | None] = line["values"]
    return values


def _pair_before(keys: Keys, moment: datetime) -> None:
    """The issuer reads seat-b 25 minutes before `moment` at 40 % and reports it unread 15 minutes later (the runner
    reports `fetched_at` null after a restart until its next read)."""
    _put(keys, keys.issuer.id, "seat-b", moment - timedelta(minutes=25), 40)
    _put(keys, keys.issuer.id, "seat-b", moment - timedelta(minutes=10), None)


def test_a_read_sample_before_the_span_counts_as_inside_it(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    """Review 1 of #2028 at faa8b03b, scene A: the read sample and the unread one just before the span of 7 days at
    step 1800 (two steps after the window's start, so the pair lies inside the prepared window). The computation from
    every sample took per device its newest sample before the span, the unread one, so 30.0, while the stored course
    took the step's read sample, 45.0. The one rule of a token file before a time (`history.OPERATOR_BEFORE`,
    `LABEL_BEFORE`; the orchestrator's decision): the newest read sample, before the span as inside it, so both show
    45.0 at the first step (Seat-A 30 % free and seat-b 60 % free)."""
    names_of, names = _files_only(keys, owner)
    span = courses.window(STEP, keys.hub.clock())
    since = span.until - timedelta(days=7)
    assert since == span.since + timedelta(seconds=2 * STEP)
    _pair_before(keys, since)
    _seat_a_from(keys, span.since - timedelta(minutes=30))
    owner.execute("DELETE FROM hub.subscription_course_series")
    run_pass(keys.hub)
    query = {"names": names_of, "since": format_time(since), "until": format_time(span.until), "step": str(STEP)}
    _same_files_course(keys, query, names)
    assert _line_values(keys, query)[0] == 45.0  # 30.0 by the former rule


def test_a_stored_part_keeps_the_read_sample_before_the_window_as_the_computation(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """Scene B: the same pair just before the window's start, stored long before the passes; a pass two steps earlier
    (its window holds the pair) and one at now, which keeps the steps it prepared before (`prepared._start`). The
    request from the window's start: the computation from every sample takes the read sample before the span, as the
    stored parts do, 45.0."""
    names_of, names = _files_only(keys, owner)
    now = keys.hub.clock()
    span = courses.window(STEP, now)
    _pair_before(keys, span.since)
    _seat_a_from(keys, span.since - timedelta(seconds=2 * STEP) - timedelta(minutes=30))
    owner.execute("ALTER TABLE hub.operator_sample DISABLE TRIGGER USER")
    owner.execute("UPDATE hub.operator_sample SET stored_at = now() - interval '2 hours'")
    owner.execute("ALTER TABLE hub.operator_sample ENABLE TRIGGER USER")
    owner.execute("UPDATE hub.subscription_sample SET stored_at = now() - interval '2 hours'")
    owner.execute("DELETE FROM hub.subscription_course_series")
    prepared.prepare_courses(_At(keys.hub, now - timedelta(seconds=2 * STEP)))
    run_pass(keys.hub)
    query = {"names": names_of, "since": format_time(span.since), "until": format_time(span.until), "step": str(STEP)}
    _same_files_course(keys, query, names)
    assert _line_values(keys, query)[0] == 45.0  # 30.0 by the former rule


def test_the_stored_course_equals_the_computed_one_from_every_start(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    """Stored and computed over many starts of the span (every fifth step of the window of step 300 and the two steps
    after each read sample followed by an unread one, of one device and across devices, also just before the window):
    the one rule of a token file before a time gives every start the values of the stored course."""
    names_of, names = _files_only(keys, owner, second=True)
    second = keys.device.id
    span = courses.window(300, keys.hub.clock())
    _before_the_window(keys, span.since)
    pairs = [span.since + timedelta(hours=hours) for hours in (5, 12)]
    _put(keys, second, "seat-b", pairs[0], 30)
    _put(keys, keys.issuer.id, "seat-b", pairs[0] + timedelta(minutes=5), None)
    _put(keys, keys.issuer.id, "seat-b", pairs[1], 60)
    _put(keys, second, "seat-b", pairs[1] + timedelta(minutes=20), None)
    _seat_a_from(keys, span.since - timedelta(minutes=30))
    owner.execute("DELETE FROM hub.subscription_course_series")
    run_pass(keys.hub)
    steps = history.steps_of(span)
    after = [moment + timedelta(minutes=minutes) for moment in pairs for minutes in (25, 30)]
    after += [span.since + timedelta(hours=2, minutes=minutes) for minutes in (15, 20)]
    starts = {span.since + timedelta(seconds=300 * index) for index in range(0, steps - 1, 5)}
    starts |= {prepared._step_start(moment, 300) for moment in after}
    for start in sorted(starts):
        query = {"names": names_of, "since": format_time(start), "until": format_time(span.until), "step": "300"}
        _same_files_course(keys, query, names)


def _plain_columns(columns: summary.Columns) -> tuple[bytes, list[float | None], list[float | None]]:
    """`columns` comparable: no figure (NaN) as None."""

    def plain(values: Any) -> list[float | None]:
        return [None if math.isnan(value) else value for value in values]

    return bytes(columns.codes), plain(columns.general), plain(columns.fable)


def test_every_piece_split_of_a_token_file_gives_the_course_of_the_whole_window(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """The same at the reads of the job: the window of step 300 cut into pieces of 1, 10, 100 and all its steps, read in
    one statement and in parts of one device each (`history.operator_label_rows`), gives per step the parts of seat-b
    computed from every sample of the whole window at once (`history.operator_rows`)."""
    _files_only(keys, owner, second=True)
    now = keys.hub.clock()
    window = courses.window(300, now)
    _before_the_window(keys, window.since)
    at = summary.ms_of(now)
    org = UUID(keys.org)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        rows = [
            row
            for row in summary.operator_file_rows(connection, UUID(keys.bill.meter.scene.writer.id), platform, now).rows
            if row.key == "operator:seat-b"
        ]
        assert len(rows) == 1
        whole = summary.course_of(summary.Inputs(rows, [], [history.operator_rows(connection, org, window)]), window)
        [expected] = [_plain_columns(columns) for columns in summary.series_steps(whole, rows, window, at)]
        assert expected[1][0] is not None  # the first step: the issuer's read 40 %, the newest read before the window
        for longest in (300, 3000, 30_000, int((window.until - window.since).total_seconds())):
            for parts in (None, [[keys.issuer.id], [keys.device.id]]):
                codes = b""
                general: list[float | None] = []
                fable: list[float | None] = []
                for piece in prepared.pieces(window.since, window.until, 300, longest):
                    read = history.operator_label_rows(connection, org, ["seat-b"], piece, parts)
                    course = summary.course_of(summary.Inputs(rows, [], [read]), piece, later_until=window.until)
                    [columns] = summary.series_steps(course, rows, piece, at)
                    found = _plain_columns(columns)
                    codes, general, fable = codes + found[0], general + found[1], fable + found[2]
                assert (codes, general, fable) == expected, (longest, parts)


def test_a_computation_left_on_a_series_no_pass_prepares_is_cleared(
    keys: Keys, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A computation left on a token file's series (`redo_from`) whose user is no longer an operator: the pass does not
    prepare that series and clears it (`prepared.FORGET`), so the pass that prepares the series next computes it over
    its whole window (it was not prepared by the last pass, `prepared._start`)."""
    writer = keys.bill.meter.scene.writer
    fixed_scene(keys)
    _operator(keys, writer.id)
    run_pass(keys.hub)
    series = courses.file_series(writer.id, "seat-b")
    # a computation left on it from the step of its preparation: without the clearing the next pass would only advance
    keys.execute("UPDATE hub.subscription_course_series SET redo_from = prepared_at WHERE series = %s", series)
    monkeypatch.setattr(summary, "operators", lambda _platform: [])
    keys.hub.clock.advance(300)
    run_pass(keys.hub)
    monkeypatch.undo()
    assert keys.rows("SELECT series FROM hub.subscription_course_series WHERE redo_from IS NOT NULL") == []
    keys.hub.clock.advance(300)
    again = run_pass(keys.hub)
    assert again.left == 0
    assert again.filled >= len(courses.STEPS)  # the writer's token files, of every step
    found = _parts_of(keys, series)
    owner.execute("DELETE FROM hub.subscription_course_series WHERE series = %s", (series,))
    run_pass(keys.hub)
    assert found == _parts_of(keys, series)


def test_the_request_reads_its_series_in_pages(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #2028 at c807b8df: a series whose parts do not compress is read from the TOAST table as well, so the
    request reads at most `courses.READ_PAGE` series per statement (100); with pages of one series it finds the same
    series."""
    assert courses.READ_PAGE == 100
    _user, records, query = _records(keys)
    run_pass(keys.hub)
    span = history.checked(query["since"], query["until"], query["step"], keys.hub.clock())
    wanted = [courses.record_series(record) for record in records] + ["r:none"]
    with keys.hub.pool.connection() as connection:
        whole = courses.read(connection, wanted, span)
        monkeypatch.setattr(courses, "READ_PAGE", 1)
        statements: list[int] = []
        execute = connection.execute

        def counted(statement: Any, params: Any = None, **kwargs: Any) -> Any:
            if statement == courses.READ:
                statements.append(len(params[1]))
            return execute(statement, params, **kwargs)

        monkeypatch.setattr(connection, "execute", counted)
        paged = courses.read(connection, wanted, span)
    assert statements == [1, 1, 1]
    assert set(paged) == set(whole) == {courses.record_series(record) for record in records}
    assert {key: (series.codes, series.general.tobytes()) for key, series in paged.items()} == {
        key: (series.codes, series.general.tobytes()) for key, series in whole.items()
    }


def test_the_series_keep_their_pages_without_a_vacuum(keys: Keys) -> None:
    """Every pass updates every series: the table leaves half of each page free for the next versions of its rows
    (`fillfactor` 50), so the update stays on the page and a later read of it removes the former versions without a
    vacuum (V11: the pages of the table stay the same over passes with autovacuum off); autovacuum vacuums the table
    and its TOAST table after a fixed number of updated rows."""
    [(table, toast)] = keys.rows(
        "SELECT c.reloptions, t.reloptions FROM pg_class c JOIN pg_class t ON t.oid = c.reltoastrelid"
        " WHERE c.oid = 'hub.subscription_course_series'::regclass"
    )
    assert set(table) == {"fillfactor=50", "autovacuum_vacuum_scale_factor=0", "autovacuum_vacuum_threshold=10000"}
    assert set(toast) == {"autovacuum_vacuum_scale_factor=0", "autovacuum_vacuum_threshold=10000"}


def test_a_pass_after_a_long_gap_reads_what_was_stored_since_page_by_page(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last pass began two days ago (the passes since failed): the samples stored since are read in pages of at
    most `DIRTY_PAGE` rows, also one stored for a bucket long before, and the course equals the computed one."""
    user, records, _query = _records(keys)
    run_pass(keys.hub)
    keys.bill.meter.execute(
        "UPDATE hub.subscription_course_pass SET seen_at = seen_at - interval '2 days'",
    )
    keys.hub.clock.advance(600)
    old = bucket_start(keys.hub.clock()) - timedelta(hours=3)
    sample = keys.rows(
        "SELECT reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s"
        " ORDER BY bucket DESC LIMIT 1",
        records[0],
    )[0]
    keys.bill.meter.execute(
        "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        records[0],
        user,
        old,
        old + timedelta(seconds=30),
        Jsonb({**sample[0], "windows": [window("five_hour", 1, keys.bill.meter.time(3600))]}),
        Jsonb(sample[1]),
        Jsonb(sample[2]),
    )
    pages: list[int] = []
    read = prepared._page

    def counted(context: Any, statement: str, params: dict[str, Any]) -> list[tuple[Any, ...]]:
        found = read(context, statement, params)
        pages.append(len(found))
        return found

    monkeypatch.setattr(prepared, "DIRTY_PAGE", 2)
    monkeypatch.setattr(prepared, "_page", counted)
    stored = sum(
        keys.rows(f"SELECT count(*) FROM hub.{table} WHERE stored_at > '-infinity'")[0][0]
        for table in ("subscription_sample", "operator_sample")
    )
    later = run_pass(keys.hub)
    assert (later.filled, later.left) == (0, 0)
    assert max(pages) == 2  # never more than a page per statement
    assert sum(pages) == stored  # every sample stored in the two days, none twice
    span = courses.window(300, keys.hub.clock())
    query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
    found = _answered(keys, user, query)
    assert _without_time(found) == _computed(keys, user, query)[False]


def test_a_pass_over_its_budget_leaves_the_first_fills_to_the_next(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    user, _records_of, query = _records(keys)
    monkeypatch.setattr(prepared, "BUDGET_SECONDS", -1.0)
    first = run_pass(keys.hub)
    assert first.filled == 0
    assert first.left > 0
    assert keys.rows("SELECT discovered FROM hub.subscription_course_pass") == [(False,)]
    monkeypatch.undo()
    assert jobs.prepare_courses(keys.hub) > 0
    assert keys.rows("SELECT discovered FROM hub.subscription_course_pass") == [(True,)]
    assert _without_time(_course(keys, query)["general"]["history"]) == _computed(keys, user, query)[False]


def test_token_files_advance_and_take_a_late_sample(keys: Keys) -> None:
    """After the first pass the token files' series are advanced, not filled again, and take a sample of a device
    stored late for an earlier step (`DIRTY_FILES`); the course equals the one computed from every sample."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    names = dict(item.split(":", 1) for item in query["names"].split(","))
    first = run_pass(keys.hub)
    assert first.filled > 0
    keys.hub.clock.advance(600)
    device, label, entry = keys.rows(
        "SELECT device_id, label, entry FROM hub.operator_sample WHERE label = 'seat-b' ORDER BY bucket DESC LIMIT 1"
    )[0]
    late = bucket_start(keys.hub.clock()) - timedelta(minutes=20)
    keys.bill.meter.execute(
        "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) VALUES (%s, %s, %s, %s, %s)",
        device,
        label,
        late,
        late + timedelta(seconds=10),
        Jsonb({**entry, "used_percent": 55, "state": "usable", "until": None}),
    )
    second = run_pass(keys.hub)
    assert (second.filled, second.left) == (0, 0)
    assert second.advanced > 0
    expected = _computed(keys, writer.id, query, names)
    columns, _found = _columns(keys, writer.id, query, names)
    assert "operator:seat-b" in columns
    answer = _course(keys, query)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable]


def _old_file_sample(keys: Keys, label: str, days: int) -> tuple[Any, ...]:
    """A sample of the token file `label` of the issuing device `days` days ago (a reading the device keeps reporting,
    `agent_runner.quota.operator`), as `history.record_operator` stores it; its row."""
    device, entry = keys.rows(
        "SELECT device_id, entry FROM hub.operator_sample WHERE label = %s ORDER BY bucket DESC LIMIT 1", label
    )[0]
    bucket = bucket_start(keys.hub.clock()) - timedelta(days=days)
    row = (device, label, bucket, bucket + timedelta(seconds=10), Jsonb({**entry, "used_percent": 61}))
    keys.bill.meter.execute(history.UPSERT_OPERATOR, *row)
    return row


def _settled(keys: Keys) -> None:
    """Every sample stored an hour earlier: the next pass reads none of them as stored since the last one
    (`LATE_SECONDS`)."""
    for table in ("subscription_sample", "operator_sample"):
        keys.execute(f"UPDATE hub.{table} SET stored_at = stored_at - interval '1 hour'")


def test_a_reading_reported_again_unchanged_fills_nothing(keys: Keys) -> None:
    """A device reports a token file's old reading again unchanged (and a record's sample is stored again unchanged):
    no sample changes, so `stored_at` stays and the next pass only advances, the course equal to the computed one."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    row = _old_file_sample(keys, "seat-b", 10)
    run_pass(keys.hub)
    _settled(keys)
    stored = keys.rows("SELECT stored_at FROM hub.operator_sample ORDER BY device_id, label, bucket")
    keys.bill.meter.execute(history.UPSERT_OPERATOR, *row)  # the same reading again
    samples = "SELECT stored_at FROM hub.subscription_sample ORDER BY credential_id, bucket"
    kept = keys.rows(samples)
    sample = keys.rows(
        "SELECT s.credential_id, s.owner_id, s.bucket, s.at, s.reading, s.state, s.fable_state, c.kind, c.is_primary"
        " FROM hub.subscription_sample s JOIN hub.credential c ON c.id = s.credential_id ORDER BY s.bucket LIMIT 1"
    )[0]
    names = ("id", "owner", "bucket", "at", "reading", "state", "fable", "kind", "primary")
    params = dict(zip(names, sample, strict=True))
    with keys.hub.pool.connection() as connection, connection.transaction():
        found = {**params, **{name: Jsonb(params[name]) for name in ("reading", "state", "fable")}}
        connection.execute(history.UPSERT_SAMPLE, found)  # the same sample of a record again
    assert keys.rows("SELECT stored_at FROM hub.operator_sample ORDER BY device_id, label, bucket") == stored
    assert keys.rows(samples) == kept
    keys.hub.clock.advance(300)
    again = run_pass(keys.hub)
    assert (again.filled, again.left) == (0, 0)
    assert again.advanced > 0
    _same_course(keys, writer.id, query)


def test_a_late_sample_of_one_token_file_fills_only_that_file(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Samples of seat-b stored late for buckets ten and eleven days back: the next pass reads them in pages of one
    row (`DIRTY_FILES`) and computes seat-b's series again from the earlier step (a fill of each step), and Seat-A's
    only advances; the course equals the computed one."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    run_pass(keys.hub)
    _settled(keys)
    assert {row[0] for row in keys.rows("SELECT DISTINCT label FROM hub.operator_sample")} >= {"Seat-A", "seat-b"}
    _old_file_sample(keys, "seat-b", 10)
    _old_file_sample(keys, "seat-b", 11)
    pages: list[int] = []
    read = prepared._page

    def counted(context: Any, statement: str, params: dict[str, Any]) -> list[tuple[Any, ...]]:
        found = read(context, statement, params)
        if statement == prepared.DIRTY_FILES:
            pages.append(len(found))
        return found

    monkeypatch.setattr(prepared, "DIRTY_PAGE", 1)
    monkeypatch.setattr(prepared, "_page", counted)
    keys.hub.clock.advance(300)
    again = run_pass(keys.hub)
    assert pages == [1, 1, 0]  # both samples, a page each
    assert (again.filled, again.left) == (len(courses.STEPS), 0)  # seat-b of every step, Seat-A not
    _same_course(keys, writer.id, query)


def test_a_refill_left_over_the_budget_is_done_by_a_later_pass(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A late sample of seat-b ten days back asks for a refill of seat-b, and the pass after it runs out of its budget:
    the refill is left on seat-b's series (`redo_from`) and the pass moves on (`seen_at`), so the next pass - which no
    longer reads the sample as stored since - still does the refill; only then is the pass row `discovered`, and the
    course equals the computed one."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    run_pass(keys.hub)
    _settled(keys)  # the scene's samples an hour before the first pass
    bucket = _old_file_sample(keys, "seat-b", 10)[2]
    # the late sample half an hour ago, the first pass's position 45 minutes ago: the next pass reads it as stored since
    keys.execute(
        "UPDATE hub.operator_sample SET stored_at = now() - interval '30 minutes'"
        " WHERE label = 'seat-b' AND bucket = %s",
        bucket,
    )
    keys.execute("UPDATE hub.subscription_course_pass SET seen_at = now() - interval '45 minutes'")
    position = keys.rows("SELECT seen_at FROM hub.subscription_course_pass")
    monkeypatch.setattr(prepared, "BUDGET_SECONDS", -1.0)
    keys.hub.clock.advance(300)
    over = run_pass(keys.hub)
    assert over.filled == 0
    assert over.left == len(courses.STEPS)  # seat-b of every step
    assert keys.rows("SELECT discovered FROM hub.subscription_course_pass") == [(False,)]
    assert keys.rows("SELECT seen_at FROM hub.subscription_course_pass") != position  # the pass moved on
    left = keys.rows(
        "SELECT step FROM hub.subscription_course_series WHERE series = %s AND redo_from IS NOT NULL ORDER BY step",
        courses.file_series(writer.id, "seat-b"),
    )
    assert [row[0] for row in left] == sorted(courses.STEPS)
    monkeypatch.undo()
    keys.hub.clock.advance(300)
    later = run_pass(keys.hub)
    assert (later.filled, later.left) == (len(courses.STEPS), 0)
    assert keys.rows("SELECT discovered FROM hub.subscription_course_pass") == [(True,)]
    assert keys.rows("SELECT count(*) FROM hub.subscription_course_series WHERE redo_from IS NOT NULL") == [(0,)]
    _same_course(keys, writer.id, query)


def test_passes_that_each_do_one_fill_finish_a_backlog(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Late samples of both records ten days back ask for 8 refills (2 records, 4 steps), and every pass can do one fill
    of one record before its budget is spent: each pass does the next one left (the finished ones are done, the left
    ones stay on their series), so after 8 passes the course equals the computed one."""
    user, records, query = _records(keys)
    run_pass(keys.hub)
    _settled(keys)
    for record in records:
        reading, state, fable = keys.rows(
            "SELECT reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s LIMIT 1", record
        )[0]
        bucket = bucket_start(keys.hub.clock()) - timedelta(days=10)
        keys.bill.meter.execute(
            "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state,"
            " stored_at) VALUES (%s, %s, %s, %s, %s, %s, %s, now() - interval '30 minutes')",
            record,
            user,
            bucket,
            bucket + timedelta(seconds=30),
            Jsonb({**reading, "windows": [window("five_hour", 77, keys.bill.meter.time(3600))]}),
            Jsonb(state),
            Jsonb(fable),
        )
    keys.execute("UPDATE hub.subscription_course_pass SET seen_at = now() - interval '45 minutes'")
    fill = prepared._record_steps

    def one(context: Any, owners: dict[str, str], span: Any, now: int, **kwargs: Any) -> Any:
        found = fill(context, owners, span, now, **kwargs)
        whole = span.since == courses.window(span.step, context.clock()).since
        if whole or (span.until - span.since).total_seconds() > prepared.PIECE_SECONDS:
            monkeypatch.setattr(prepared, "BUDGET_SECONDS", -1.0)  # a fill: the budget is spent
        return found

    monkeypatch.setattr(prepared, "batch_size", lambda _seconds, step=None: 1)
    monkeypatch.setattr(prepared, "_record_steps", one)
    done = []
    for _ in range(12):
        monkeypatch.setattr(prepared, "BUDGET_SECONDS", 20.0)
        keys.hub.clock.advance(300)
        found = run_pass(keys.hub)
        done.append((found.filled, found.left))
        if found.left == 0:
            break
    assert done == [(1, 7), (1, 6), (1, 5), (1, 4), (1, 3), (1, 2), (1, 1), (1, 0)]
    assert keys.rows("SELECT discovered FROM hub.subscription_course_pass") == [(True,)]
    span = courses.window(300, keys.hub.clock())
    query = {"since": format_time(span.until - timedelta(days=1)), "until": format_time(span.until), "step": "300"}
    assert _without_time(_answered(keys, user, query)) == _computed(keys, user, query)[False]


def _second_device(keys: Keys) -> tuple[Any, list[dict[str, Any]]]:
    """The scene's org device as a second platform device of the organization whose snapshot lists seat-b, read 10 s
    after the issuer's read (so the newest read of its step, which the file's course takes); the device and that
    snapshot."""
    device = keys.bill.platform(keys.device)
    at = keys.rows(
        "SELECT at FROM hub.operator_sample WHERE device_id = %s AND label = 'seat-b' ORDER BY at DESC LIMIT 1",
        keys.issuer.id,
    )[0][0]
    fetched = format_time(at + timedelta(seconds=10))
    later = format_time(at + timedelta(hours=3))
    snapshot = [_subscription("seat-b", "usable", fetched_at=fetched, windows=[window("seven_day", 40, later)])]
    assert keys.status("operator_quota", {"at": fetched, "subscriptions": snapshot}, device) == ("ok", None)
    return device, snapshot


def _lists(keys: Keys, device: Any, snapshot: list[dict[str, Any]]) -> None:
    """The device's current snapshot becomes `snapshot` without any new sample (a device that drops or lists a file),
    long after every sample was stored: the samples' `stored_at` an hour earlier, so the next pass reads none of them
    as stored since the last pass (`LATE_SECONDS`) and only the scope can make it compute the steps of the samples
    again."""
    for table in ("subscription_sample", "operator_sample"):
        keys.execute(f"UPDATE hub.{table} SET stored_at = stored_at - interval '1 hour'")
    keys.execute("UPDATE hub.operator_quota SET snapshot = %s WHERE device_id = %s", Jsonb(snapshot), device.id)


def _scopes(keys: Keys, user: str, label: str) -> set[Any]:
    return {
        row[0]
        for row in keys.rows(
            "SELECT scope FROM hub.subscription_course_series WHERE series = %s", courses.file_series(user, label)
        )
    }


def _same_course(keys: Keys, user: str, query: dict[str, str]) -> None:
    names = dict(item.split(":", 1) for item in query["names"].split(","))
    expected = _computed(keys, user, query, names)
    answer = _course(keys, query)
    for fable, key in ((False, "general"), (True, "fable")):
        assert _without_time(answer[key]["history"]) == expected[fable]


def test_a_token_file_is_computed_again_when_a_device_drops_it(keys: Keys) -> None:
    """Two devices list seat-b at the first pass; then one drops it without any new sample. The next pass finds another
    scope (`file_scope`) and fills seat-b's series of every step again, so its past steps no longer hold the dropped
    device's read: the course equals the one computed from every sample now."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    device, _snapshot = _second_device(keys)
    run_pass(keys.hub)
    _same_course(keys, writer.id, query)
    before = _scopes(keys, writer.id, "seat-b")
    _lists(keys, device, [])
    keys.hub.clock.advance(300)
    again = run_pass(keys.hub)
    assert (again.filled, again.left) == (len(courses.STEPS), 0)  # seat-b of every step; Seat-A kept its scope
    assert _scopes(keys, writer.id, "seat-b").isdisjoint(before)
    _same_course(keys, writer.id, query)


def test_a_token_file_whose_devices_changed_has_no_part_until_it_is_computed_again(keys: Keys) -> None:
    """A device drops seat-b after the pass: until the next pass computes seat-b's series again, the request reads no
    part of the series of the former scope (it holds the dropped device's read), while Seat-A keeps its own."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    names = dict(item.split(":", 1) for item in query["names"].split(","))
    device, _snapshot = _second_device(keys)
    run_pass(keys.hub)
    columns, _found = _columns(keys, writer.id, query, names)
    assert set(columns["operator:seat-b"].codes) != {summary.NO_SAMPLE}
    _lists(keys, device, [])
    columns, _found = _columns(keys, writer.id, query, names)
    assert set(columns["operator:seat-b"].codes) == {summary.NO_SAMPLE}
    assert set(columns[NAMED].codes) != {summary.NO_SAMPLE}  # Seat-A's scope did not change
    keys.hub.clock.advance(300)
    run_pass(keys.hub)
    columns, _found = _columns(keys, writer.id, query, names)
    assert set(columns["operator:seat-b"].codes) != {summary.NO_SAMPLE}
    _same_course(keys, writer.id, query)


def test_a_token_file_is_computed_again_when_a_device_lists_it(keys: Keys) -> None:
    """A device with an older read of seat-b lists no file at the first pass; then it lists seat-b again without any
    new sample. The next pass fills seat-b's series of every step again with that device's read: the course equals the
    one computed from every sample now."""
    writer = keys.bill.meter.scene.writer
    query = fixed_scene(keys)
    _operator(keys, writer.id)
    device, snapshot = _second_device(keys)
    _lists(keys, device, [])
    run_pass(keys.hub)
    _same_course(keys, writer.id, query)
    _lists(keys, device, snapshot)
    keys.hub.clock.advance(300)
    again = run_pass(keys.hub)
    assert (again.filled, again.left) == (len(courses.STEPS), 0)
    _same_course(keys, writer.id, query)


def test_discovery_and_the_prepared_series_are_read_page_by_page(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """With pages of one row, the first pass finds both records with samples over several pages of `SAMPLED` and reads
    their owners one record per statement (`OWNERS`), and the next pass reads the prepared series over several pages of
    `KNOWN`; the course equals the computed one."""
    user, records, query = _records(keys)
    monkeypatch.setattr(prepared, "KNOWN_PAGE", 1)
    monkeypatch.setattr(prepared, "OWNERS_PAGE", 1)
    monkeypatch.setattr(prepared, "DISCOVERY_PAGE", 1)
    pages: list[int] = []
    read = prepared._owner_page

    def counted(context: Any, page: list[str]) -> list[tuple[Any, ...]]:
        pages.append(len(page))
        return read(context, page)

    monkeypatch.setattr(prepared, "_owner_page", counted)
    first = run_pass(keys.hub)
    assert first.filled == len(records) * len(courses.STEPS)
    assert pages == [1, 1]
    keys.hub.clock.advance(300)
    second = run_pass(keys.hub)
    assert (second.filled, second.advanced) == (0, len(records) * len(courses.STEPS))
    assert _without_time(_answered(keys, user, query)) == _computed(keys, user, query)[False]


def test_the_owners_of_a_page_of_records_probe_each_record_twice(keys: Keys) -> None:
    """Review 2 of #2028 at 423a1fe4 and Review 1 of c807b8df: `OWNERS` reads at most `OWNERS_PAGE` records per
    statement, each a row of `hub.credential` and on a cold hub a page of the table (2,000 records up to 186.6 ms cold,
    500 up to 123.9 ms after a load on a slower VM, 200 there up to 40.3 ms; V11), and finds a sample of another owner
    (`FOREIGN`) with two probes of one row per record through `subscription_sample_owner_bucket`, never a read of the
    record's samples. The samples stored since the last pass are read in pages of the same size (`DIRTY_PAGE`, a page
    of the table per row at worst)."""
    assert prepared.OWNERS_PAGE == 200
    assert prepared.DIRTY_PAGE == 200
    # Review 1 of #2028 at ceb130ce: a page of the prepared series in the order of the keys lies on scattered pages of
    # the table once records arrive over time (500 rows read 450 to 474 blocks cold), as these pages do
    assert prepared.KNOWN_PAGE == prepared.DISCOVERY_PAGE == 200
    user, records, _query = _records(keys)
    _foreign_samples(keys, records[0], (25 * 60,), used=10)
    with keys.hub.pool.connection() as connection:
        [(found,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {prepared.OWNERS}", (records,)).fetchall()
    document = json.loads(found) if isinstance(found, str) else found
    probes: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def walk(node: dict[str, Any], parent: dict[str, Any]) -> None:
        if node.get("Relation Name") == "subscription_sample":
            probes.append((parent, node))
        for child in node.get("Plans", []):
            walk(child, node)

    walk(document[0]["Plan"], {})
    assert len(probes) == 2
    for _parent, node in probes:
        assert node["Index Name"] == "subscription_sample_owner_bucket", node
        assert node["Node Type"] in {"Index Only Scan", "Index Scan"}, node
        assert node["Actual Loops"] <= len(records), node
        assert node["Actual Rows"] <= 1, node
    assert prepared._owners(keys.hub, records) == (dict.fromkeys(records, user), {records[0]})


def test_a_statement_reads_token_files_within_the_same_budget() -> None:
    """A token file counts once per device that lists it: more devices, fewer files and shorter pieces per statement
    (`file_sizes`, at most `RECORD_SECONDS` files times devices times seconds), and at most `FILE_TRIPLES` triples of
    file, device and step, two probes each (Review 2 of #2028 at 00dec346: at most `STEP_ROWS` rows)."""
    assert prepared.FILE_TRIPLES * 2 == prepared.STEP_ROWS == 200
    day = 86_400
    assert prepared.file_sizes(600, 4, 300) == (4, 7_500)  # a piece of step 300: at most 25 steps of 4 devices
    assert prepared.file_sizes(day + 600, 4, 300) == (1, 7_500)
    assert prepared.file_sizes(91 * day, 4, 21_600) == (1, 540_000)
    assert prepared.file_sizes(91 * day, 20, 21_600) == (1, 108_000)
    cases = ((600, 4, 300), (day + 600, 4, 300), (8 * day, 4, 1800), (3 * day, 8, 21_600), (91 * day, 20, 21_600))
    for seconds, devices, step in cases:
        size, longest = prepared.file_sizes(seconds, devices, step)
        assert size * devices * min(seconds, longest) <= prepared.RECORD_SECONDS
        # the triples that may be read from the table: per file, step and device two rows
        assert 2 * size * devices * -(-int(min(seconds, longest)) // step) <= prepared.STEP_ROWS


def test_a_statement_reads_at_most_four_records_of_a_week() -> None:
    """An advance after a backlog is sized like a first fill (records times seconds, `RECORD_SECONDS`)."""
    day = 86_400
    assert [prepared.batch_size(seconds) for seconds in (300, 2 * day, 3 * day, 7 * day, 90 * day)] == [50, 14, 9, 4, 4]
    # with the step also at most `STEP_ROWS` rows of the table, one per step and record, in pieces of at most
    # `record_piece` (Review 2 of #2028 at 00dec346: a first fill at step 300 read 2 records x 290 steps, 580 rows)
    assert prepared.STEP_ROWS == 200
    assert [prepared.record_piece(step) for step in (300, 1800, 7200, 21_600)] == [60_000, 360_000, 604_800, 604_800]
    for seconds, step in ((600, 300), (day + 600, 300), (8 * day, 1800), (31 * day, 7200), (91 * day, 21_600)):
        size = prepared.batch_size(seconds, step=step)
        rows = -(-int(min(seconds, prepared.record_piece(step))) // step)
        assert size * rows <= prepared.STEP_ROWS
        assert size <= prepared.batch_size(seconds)
    window = courses.window(300, parse_time("2026-12-01T12:00:00.000Z"))  # a first fill of the 5-minute step
    found = list(prepared.pieces(window.since, window.until, 300, prepared.record_piece(300)))
    assert max(int((piece.until - piece.since).total_seconds()) // 300 for piece in found) == 200
    assert prepared.batch_size((window.until - window.since).total_seconds(), step=300) == 1


def test_an_old_series_is_advanced_over_its_backlog_and_filled_when_older_than_the_window(keys: Keys) -> None:
    """Three days without a pass: the series of the 6-hour step is advanced over three days (a backlog in batches of
    `batch_size`), the series of the 5-minute step is older than its window of a day and filled again; both courses
    then equal the ones computed from every sample."""
    user, _records_of, _query = _records(keys)
    run_pass(keys.hub)
    keys.hub.clock.advance(3 * 86_400)
    later = run_pass(keys.hub)
    assert later.left == 0
    for step in (300, 21_600):
        window = courses.window(step, keys.hub.clock())
        since = window.until - timedelta(seconds=courses.STEPS[step])
        query = {"since": format_time(since), "until": format_time(window.until), "step": str(step)}
        assert _without_time(_answered(keys, user, query)) == _computed(keys, user, query)[False]


def _answered(keys: Keys, user: str, query: dict[str, str]) -> dict[str, Any]:
    """The course of the answer as the route computes it (`summary.read`, `summary.compute`), without the browser's
    session (which a test that moves the clock by days outlives)."""
    now = keys.hub.clock()
    span = history.checked(query["since"], query["until"], query["step"], now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        inputs = summary.read(connection, UUID(user), summary.Query({}, span), platform, now)
    course: dict[str, Any] = summary.compute(inputs, summary.Query({}, span), now)["general"]["history"]
    return course


def test_an_older_pass_never_replaces_a_newer_series(keys: Keys) -> None:
    """`STORE` replaces a series only by a preparation at least as new (a pass that took longer)."""
    now = keys.hub.clock()
    window = courses.window(300, now)
    count = int((window.until - window.since).total_seconds()) // 300
    newer = courses.encode(bytes([summary.FRESH]) * count, [70.0] * count, [70.0] * count)
    older = courses.encode(bytes([summary.SAMPLED]) * count, [10.0] * count, [10.0] * count)
    key = courses.record_series(new_id())
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(prepared.STORE, (key, 300, window.since, now, *newer, "owner"))
        connection.execute(prepared.STORE, (key, 300, window.since, now - timedelta(minutes=5), *older, "owner"))
        stored = courses.read(connection, [key], history.Query(window.since, window.until, 300))[key]
    assert (stored.prepared_at, stored.codes[0], stored.general[0]) == (now, summary.FRESH, 70.0)


def test_pieces_cover_a_span_on_the_grid() -> None:
    span = courses.window(21_600, bucket_start(parse_time("2026-12-01T12:00:00.000Z")))
    found = list(prepared.pieces(span.since, span.until, 21_600))
    assert len(found) == 13  # 90 days and the two lead steps of 6 hours in weeks
    assert found[0].since == span.since
    assert found[-1].until == span.until
    assert all(piece.until == after.since for piece, after in itertools.pairwise(found))
    assert all((piece.until - piece.since).total_seconds() <= prepared.PIECE_SECONDS for piece in found)
