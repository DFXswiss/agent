"""U-HUB-subscriptions (ADR-1191 section 4, migration `20261222130258_subscription_course`): the course of "net free" is
prepared by the job `subscriptions.prepare_courses` (`agent_hub.subscriptions.prepared`) and the request of `GET
/v1/me/subscriptions/summary` only reads it (`agent_hub.subscriptions.courses`) - the same course as the request
computed before, cut to the steps it asks for, with the time it was prepared."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import courses, history, jobs, prepared, summary
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_history import _reading
from tests.platform.hub.models.test_subscription_summary import _record
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.subscriptions.courses_support import prepared as prepare
from tests.platform.hub.usage.support import window

SUMMARY = "/v1/me/subscriptions/summary"


def _scene(keys: Keys) -> tuple[str, list[str], dict[str, str]]:
    """The writer with two further records measured over the last two hours; their IDs and a query of the page's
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
    query = {
        "since": format_time(span.until - timedelta(days=1)),
        "until": format_time(span.until),
        "step": "300",
    }
    return writer.id, records, query


def _computed(keys: Keys, user: str, query: dict[str, str]) -> dict[bool, dict[str, Any]]:
    """The course of `query` as the request computed it before it was prepared: the rows and every sample of the span
    read in one statement each (`history.own_rows`), at the hub's now."""
    now = keys.hub.clock()
    span = history.checked(query["since"], query["until"], query["step"], now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        found = summary.course_rows(connection, UUID(user), summary.Query({}, None), platform, now)
        own = history.own_rows(connection, UUID(user), span)
    return summary.course_for(summary.Inputs(found.rows, own, []), span, now)


def test_the_request_reads_the_prepared_course_the_same_as_it_computed_it(keys: Keys) -> None:
    user, _records, query = _scene(keys)
    writer = keys.bill.meter.scene.writer
    before = writer.browser.get(SUMMARY, params=query)
    assert before.status_code == 200, before.text
    assert before.json()["general"]["history"] is None  # not prepared yet: no course, never one computed here
    prepare(keys.hub, user)
    answer = writer.browser.get(SUMMARY, params=query)
    assert answer.status_code == 200, answer.text
    expected = _computed(keys, user, query)
    for fable, key in ((False, "general"), (True, "fable")):
        found = dict(answer.json()[key]["history"])
        assert found.pop("prepared_at") == format_time(keys.hub.clock())
        assert found == expected[fable]
        assert any(value is not None for line in found["lines"] for value in line["values"])


def test_the_batched_reads_give_the_rows_of_one_read(keys: Keys) -> None:
    user, records, query = _scene(keys)
    span = history.checked(query["since"], query["until"], query["step"], keys.hub.clock())
    ids = [UUID(record) for record in records]
    with keys.hub.pool.connection() as connection:
        assert history.own_rows_by_record(connection, UUID(user), span) == history.own_rows(
            connection, UUID(user), span
        )
        assert history.shared_rows_by_record(connection, ids, span) == history.shared_rows(connection, ids, span)
        assert len(history.own_rows_by_record(connection, UUID(user), span, families=True)) == 6


def test_a_step_without_a_prepared_course_is_refused(keys: Keys) -> None:
    writer = keys.bill.meter.scene.writer
    since = bucket_start(keys.hub.clock()) - timedelta(hours=1)
    query = {"since": format_time(since), "until": format_time(since + timedelta(hours=1)), "step": "600"}
    answer = writer.browser.get(SUMMARY, params=query, extensions={"contract": False})
    assert answer.status_code == 400, answer.text
    assert answer.json()["error"] == "request_invalid"
    assert "/step" in answer.text


def test_a_span_is_cut_on_the_grid_of_the_prepared_course() -> None:
    since = datetime(2026, 12, 1, tzinfo=UTC)
    step = timedelta(seconds=300)
    x = [format_time(since + index * step) for index in range(4)]
    chart = {"x": x, "lines": [{"category": "view", "provider": "claude", "values": [1.0, 2.0, 3.0, 4.0]}]}
    until, at = since + 4 * step, since + 3 * step

    def cut(start: datetime, end: datetime) -> dict[str, Any]:
        return courses.cut(chart, since, until, at, history.Query(start, end, 300))

    # inside, off the grid: the steps that start in the span
    found = cut(since + timedelta(seconds=10), since + 3 * step)
    assert (found["since"], found["until"], found["x"]) == (x[1], x[3], x[1:3])
    assert found["lines"][0]["values"] == [2.0, 3.0]
    assert found["prepared_at"] == format_time(at)
    # wider than the prepared course: what it holds
    assert cut(since - step, until + step)["lines"][0]["values"] == [1.0, 2.0, 3.0, 4.0]
    # after it: no step
    empty = cut(until, until + step)
    assert (empty["x"], empty["lines"][0]["values"]) == ([], [])
    assert empty["since"] == empty["until"] == format_time(until)


def test_an_older_pass_never_replaces_a_newer_course(keys: Keys) -> None:
    user = UUID(keys.bill.meter.scene.writer.id)
    now = keys.hub.clock()
    span = courses.window(300, now)
    charts: dict[bool, Any] = {False: {"x": [], "lines": []}, True: {"x": [], "lines": []}}
    newer = {False: {"x": ["newer"], "lines": []}, True: {"x": ["newer"], "lines": []}}
    with keys.hub.pool.connection() as connection:
        courses.store(connection, user, span, now, newer)
        courses.store(connection, user, span, now - timedelta(minutes=5), charts)
        row = connection.execute(courses.READ, (user, 300)).fetchone()
    assert row is not None
    assert (row[2], row[3]["general"]["x"]) == (now, ["newer"])


def test_a_pass_prepares_every_user_and_goes_on_after_a_failure(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    user, _records, _query = _scene(keys)
    with keys.hub.pool.connection() as connection:
        users = [str(row[0]) for row in connection.execute(prepared.USERS).fetchall()]
    assert user in users
    assert len(users) > 1
    assert jobs.prepare_courses(keys.hub) == len(users)
    with keys.hub.pool.connection() as connection:
        steps = connection.execute(
            "SELECT step FROM hub.subscription_course WHERE user_id = %s ORDER BY step", (user,)
        ).fetchall()
    assert [row[0] for row in steps] == sorted(courses.STEPS)
    real = prepared.prepare_user

    def failing(context: Any, who: UUID, now: datetime) -> None:
        if str(who) == user:
            raise RuntimeError("broken")
        real(context, who, now)

    monkeypatch.setattr(prepared, "prepare_user", failing)
    with caplog.at_level(logging.WARNING, logger="agent_hub.subscriptions"):
        assert prepared.prepare_courses(keys.hub) == len(users) - 1
    assert f"subscriptions.prepare_courses user_id={user} failed: RuntimeError" in caplog.text
