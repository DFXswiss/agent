"""U-HUB-subscriptions (the course read from the steps, slice 3 of 3 of the step tables; ADR-091 section 3c,
ADR-1191): `GET /v1/me/subscriptions/summary` with a span on a step length the tables keep reads its course from
`hub.subscription_step` and `hub.operator_step` and a probe per subscription (`agent_hub.subscriptions.stepcourse`).
Every test compares that course with the one function computed from every stored sample - `summary.Series.before`
and `summary.FileSeries.before` over every sample that counts for the row, through develop's
`summary.course_charts` (`_reference`): samples stored in a random order through the write path, every kind of row
(own records, one with a former owner, the second program's own login is not on in this scene; records of other
owners, one with two owners; token files of two devices, read and never read; a record named like a token file), the
ranges of the web and the tool, a span the end cuts, and samples that keep arriving after the clock moved."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.db.pool import transaction
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import history, stepcourse, steps, summary
from tests.platform.hub.models.steps_support import drained, filled
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _subscription
from tests.platform.hub.models.test_subscription_steps import _record_sample
from tests.platform.hub.models.test_subscription_summary import _operator, _record, _use
from tests.platform.hub.models.test_subscription_summary import _scene as fixed_scene
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import window

SUMMARY = "/v1/me/subscriptions/summary"
RANGES = ((3600, 300), (18_000, 300), (86_400, 300), (604_800, 1800), (2_592_000, 7200), (7_776_000, 21_600))
"""The ranges of the web and the tool (`HISTORY_RANGES`, `subsummary.RANGES`): length and step in seconds."""
ROW_KINDS = ("record", "shared", "operator")


def _window(now: datetime, seconds: int, step: int, *, lead: bool = True) -> dict[str, str]:
    """The span of a range as the web asks for it (`historyWindow` of `leadRange`): ending with the step that holds
    now, with one lead step (`lead`; the tool asks without)."""
    size = step * 1000
    until = (summary.ms_of(now) // size + 1) * size
    since = until - seconds * 1000 - (size if lead else 0)
    return {"since": format_time(_time(since)), "until": format_time(_time(until)), "step": str(step)}


def _time(ms: int) -> datetime:
    return summary.EPOCH + timedelta(milliseconds=ms)


def _rows(connection: Any, query: str, *params: Any) -> list[tuple[Any, ...]]:
    return list(connection.execute(query, params).fetchall())


def _reference(keys: Keys, user: str, params: dict[str, str], count: int | None = None) -> dict[bool, Any]:
    """The course of `params` from every sample (module docstring): per own record the caller's samples as owner and
    the newest sample before the span of any owner (develop's `history.own_rows`), per record of another owner every
    sample of any owner (`history.shared_rows`), per token file every sample of the devices whose current snapshot
    lists it (`summary.FileSeries` over all of them), through `summary.course_charts`; with `count` the course of the
    first `count` rows that verify only (the pages of the course so far, `test_subscription_course_pages.py`)."""
    now = keys.hub.clock()
    query = summary.checked(params, now)
    span = query.span
    assert span is not None
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        rows = summary.read(connection, UUID(user), summary.Query(query.names, None), platform, now).rows
        orgs = summary._granted(connection, UUID(user), platform)
        countable = [row for row in rows if not summary.unverifiable(row)][:count]
        records: dict[str, list[summary.RecordSample]] = {}
        payload = "SELECT at, reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s"
        for row in countable:
            if row.source == "record":
                found = _rows(connection, payload + " AND owner_id = %s AND at < %s", row.key, user, span.until)
                before = _rows(connection, payload + " AND at < %s ORDER BY at DESC LIMIT 1", row.key, span.since)
                every = sorted({sample[0]: sample for sample in [*before, *found]}.values(), key=lambda item: item[0])
            elif row.source == "shared":
                every = _rows(connection, payload + " AND at < %s ORDER BY at", row.key, span.until)
            else:
                continue
            records[row.key] = [summary.record_sample(summary.ms_of(item[0]), *item[1:]) for item in every]
        files: dict[str, list[summary.FileSample]] = {}
        for org in orgs:
            listed = f"SELECT DISTINCT device_id, label FROM ({history.CURRENT_FILES}) c"
            pairs = list(connection.execute(listed, {"org": org}).fetchall())
            labelled: dict[str, list[summary.FileSample]] = {}
            for device, label in pairs:
                for at, entry in _rows(
                    connection,
                    "SELECT at, entry FROM hub.operator_sample WHERE device_id = %s AND label = %s AND at < %s",
                    device,
                    label,
                    span.until,
                ):
                    sample = summary.file_sample_of(summary.ms_of(at), history.file_sample(at, entry, span.until))
                    labelled.setdefault(str(label), []).append(sample)
            for label in sorted(labelled):
                files.setdefault(label, []).extend(labelled[label])
        files = {label: sorted(samples, key=lambda sample: sample.at) for label, samples in files.items()}
    at = summary.ms_of(now)
    course = summary.Course(records, files)
    return summary.course_charts(course, countable, summary.lines_of(rows, at), span, at)


def _from_steps(keys: Keys, user: str, params: dict[str, str]) -> dict[bool, Any]:
    """The course of `params` as the request reads it from the steps (it must read them), page by page to the last
    one (SUB-COURSE-PAGED), whose course is the course of every subscription."""
    now = keys.hub.clock()
    cursor: str | None = None
    while True:
        query = summary.checked(params if cursor is None else {**params, "cursor": cursor}, now)
        with keys.hub.pool.connection() as connection:
            platform = platform_state(connection, keys.hub.config.platform_root_key)
            inputs = summary.read(connection, UUID(user), query, platform, now)
        assert inputs.steps is not None, params
        assert inputs.own is None
        assert inputs.files is None
        answer = summary.compute(inputs, query, now)
        page = answer["history_page"]
        assert not page["restarted"], params
        if page["next"] is None:
            assert page["counted"] == page["total"]
            return {False: answer["general"]["history"], True: answer["fable"]["history"]}
        cursor = page["next"]


def _last_page(actor: Any, params: dict[str, str]) -> dict[str, Any]:
    """The answer of the route to `params` after following `history_page.next` to the last page."""
    answer = actor.browser.get(SUMMARY, params=params)
    assert answer.status_code == 200, answer.text
    while answer.json()["history_page"]["next"] is not None:
        answer = actor.browser.get(SUMMARY, params={**params, "cursor": answer.json()["history_page"]["next"]})
        assert answer.status_code == 200, answer.text
        assert not answer.json()["history_page"]["restarted"]
    found: dict[str, Any] = answer.json()
    return found


class _Scene:
    """Every kind of row with its samples (module docstring), stored in a random order through the write path."""

    def __init__(self, keys: Keys, seed: int) -> None:
        self.keys = keys
        self.rng = random.Random(seed)
        meter = keys.bill.meter
        self.writer, self.reader, self.admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
        self.query = fixed_scene(keys)
        _operator(keys, self.writer.id)
        self.device = keys.bill.platform(keys.device)
        snapshot = [_subscription(label, "usable", readable=False) for label in ("seat-b", "seat-c")]
        assert keys.status("operator_quota", {"at": meter.time(-30), "subscriptions": snapshot}, self.device) == (
            "ok",
            None,
        )
        self.own = [new_id() for _ in range(2)]
        self.former, self.stale = new_id(), new_id()
        for record in (*self.own, self.former, self.stale):
            _record(meter, self.writer, record)
        self.shared, self.moved = new_id(), new_id()
        for record in (self.shared, self.moved):
            _record(meter, self.reader, record)
            _use(meter, self.reader, record, pool=False, orgs=[keys.org])

    def moments(self, low: timedelta, high: timedelta, count: int) -> list[datetime]:
        """`count` random moments between `high` and `low` before the hub's now."""
        now = self.keys.hub.clock()
        seconds = int((high - low).total_seconds())
        return [
            now - high + timedelta(seconds=self.rng.randrange(seconds), milliseconds=self.rng.randrange(1000))
            for _ in range(count)
        ]

    def owner(self, record: str, owner: str) -> None:
        self.keys.bill.meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", owner, record)

    def record(self, record: str, owner: str, moments: list[datetime]) -> None:
        """Samples of `record` under `owner`, in a random order."""
        self.rng.shuffle(moments)
        for moment in moments:
            values = _record_sample(self.rng, moment, self.keys.bill.meter.low.id)
            with transaction(self.keys.hub.pool) as connection:
                history.store_sample(
                    connection,
                    UUID(record),
                    UUID(owner),
                    kind="claude_subscription",
                    primary=False,
                    at=moment,
                    reading=values[0],
                    state=values[1],
                    fable=values[2],
                )

    def files(self, events: list[tuple[Any, str, datetime, bool]]) -> None:
        """Samples of token files `(device, label, at, read)`, in a random order."""
        self.rng.shuffle(events)
        for device, label, moment, read in events:
            resets = format_time(moment + timedelta(minutes=self.rng.randint(5, 600)))
            windows = [
                window("five_hour", self.rng.randint(0, 100), resets),
                window("seven_day", self.rng.randint(0, 100)),
            ]
            state = self.rng.choice(["usable", "usable", "exhausted"])
            until = format_time(moment + timedelta(hours=self.rng.randint(1, 30))) if state == "exhausted" else None
            entry = _subscription(
                label, state, windows=windows, until=until, fetched_at=format_time(moment) if read else None
            )
            with transaction(self.keys.hub.pool) as connection:
                history.store_file_sample(connection, UUID(str(device)), label, moment, entry)

    def first(self) -> None:
        """The samples of every row over the retention, denser in the last two days."""
        hour, day, zero = timedelta(hours=1), timedelta(days=1), timedelta(0)
        for record in self.own:
            self.record(record, self.writer.id, self.moments(2 * day, 92 * day, 12) + self.moments(zero, 2 * day, 14))
        # a former owner's samples before the span of 24 hours, the caller's from 20 hours ago on
        self.owner(self.former, self.reader.id)
        self.record(self.former, self.reader.id, self.moments(30 * hour, 5 * day, 6))
        self.owner(self.former, self.writer.id)
        self.record(self.former, self.writer.id, self.moments(zero, 20 * hour, 8))
        # a subscription no longer measured: its newest sample long before the shorter ranges, older than the steps of
        # 300 s keep
        self.record(self.stale, self.writer.id, self.moments(20 * day, 40 * day, 5))
        self.record(self.shared, self.reader.id, self.moments(zero, 60 * day, 18))
        # a record of another owner with two owners and a stretch without samples between them
        self.owner(self.moved, self.admin.id)
        self.record(self.moved, self.admin.id, self.moments(3 * day, 10 * day, 6))
        self.owner(self.moved, self.reader.id)
        self.record(self.moved, self.reader.id, self.moments(zero, 26 * hour, 6))
        issuer, device = self.keys.issuer.id, self.device.id
        events: list[tuple[Any, str, datetime, bool]] = []
        events += [(issuer, "Seat-A", moment, True) for moment in self.moments(zero, 30 * day, 14)]
        events += [(issuer, "seat-b", moment, True) for moment in self.moments(6 * hour, 8 * day, 8)]
        # the second device: seat-b read, then never read (its newest samples), seat-c never read
        events += [(device, "seat-b", moment, True) for moment in self.moments(3 * day, 6 * day, 4)]
        events += [(device, "seat-b", moment, False) for moment in self.moments(zero, 3 * day, 6)]
        events += [(device, "seat-c", moment, False) for moment in self.moments(zero, 4 * day, 5)]
        self.files(events)

    def later(self) -> None:
        """The clock moves and samples arrive: new ones and late ones of every kind."""
        moved = self.rng.choice([300, 1800, 3600, 5400])
        self.keys.hub.clock.advance(moved)
        gap, zero, day = timedelta(seconds=moved), timedelta(0), timedelta(days=1)
        self.record(self.own[0], self.writer.id, self.moments(zero, gap, 2) + self.moments(gap, 3 * day, 2))
        self.record(self.former, self.writer.id, self.moments(zero, gap, 1))
        self.record(self.shared, self.reader.id, self.moments(zero, 10 * day, 2))
        self.record(self.moved, self.reader.id, self.moments(zero, gap, 1))
        issuer, device = self.keys.issuer.id, self.device.id
        self.files(
            [(issuer, "Seat-A", moment, True) for moment in self.moments(zero, 2 * day, 2)]
            + [(device, "seat-b", moment, self.rng.random() < 0.5) for moment in self.moments(zero, gap, 2)]
        )

    def kinds(self) -> set[str]:
        params = {**self.query, **_window(self.keys.hub.clock(), 86_400, 300)}
        now = self.keys.hub.clock()
        with self.keys.hub.pool.connection() as connection:
            platform = platform_state(connection, self.keys.hub.config.platform_root_key)
            rows = summary.read(connection, UUID(self.writer.id), summary.checked(params, now), platform, now).rows
        return {row.source for row in rows if not summary.unverifiable(row)}


def _same_everywhere(scene: _Scene, label: str) -> None:
    """Every range of the web and the tool (with and without the lead step), and a span the end cuts within its last
    step: the course from the steps equals the one from every sample."""
    keys, now = scene.keys, scene.keys.hub.clock()
    user = scene.writer.id
    names = {"names": scene.query["names"]}
    for seconds, step in RANGES:
        for lead in (True, False):
            params = {**names, **_window(now, seconds, step, lead=lead)}
            assert _from_steps(keys, user, params) == _reference(keys, user, params), (label, seconds, step, lead)
        # the tool of a clock behind the hub's: the span ends within a step before the one that holds now
        cut = _window(now - timedelta(seconds=step * 2), seconds, step, lead=False)
        cut["until"] = format_time(parse_time(cut["until"]) - timedelta(seconds=step // 3, milliseconds=500))
        params = {**names, **cut}
        assert _from_steps(keys, user, params) == _reference(keys, user, params), (label, "cut", seconds, step)


@pytest.mark.parametrize("seed", [3, 2469])
def test_the_course_from_the_steps_is_the_one_from_every_sample(keys: Keys, seed: int) -> None:
    scene = _Scene(keys, seed)
    scene.first()
    filled(keys.hub)
    assert scene.kinds() >= set(ROW_KINDS)
    _same_everywhere(scene, "first")
    # the sweep of the expired steps changes no course of the ranges
    with transaction(keys.hub.pool) as connection:
        steps.prune(connection, keys.hub.clock(), None, None, batch=1000)
    _same_everywhere(scene, "swept")
    for turn in range(2):
        scene.later()
        drained(keys.hub)  # the steps the requests left after a gap, as the job subscriptions.fill_gaps writes them
        _same_everywhere(scene, f"later {turn}")


def test_the_route_answers_the_course_from_the_steps(keys: Keys) -> None:
    """Through the route: the answer's course is the one from every sample, for both variants and for one."""
    scene = _Scene(keys, 11)
    scene.first()
    filled(keys.hub)
    params = {"names": scene.query["names"], **_window(keys.hub.clock(), 86_400, 300)}
    expected = _reference(keys, scene.writer.id, params)
    answer = _last_page(scene.writer, params)
    assert answer["general"]["history"] == expected[False]
    assert answer["fable"]["history"] == expected[True]
    one = _last_page(scene.writer, {**params, "variant": "fable"})
    assert one["fable"]["history"] == expected[True]
    assert one["general"] is None


def test_a_span_the_steps_do_not_hold_is_computed_from_the_samples(keys: Keys) -> None:
    """Before the backfill is done, off the grid of the step, a step length the tables do not keep, and a start
    earlier than the steps keep: the course is develop's computation from the samples, with the same answer's form
    (no 400)."""
    scene = _Scene(keys, 5)
    scene.first()
    now = keys.hub.clock()
    names = {"names": scene.query["names"]}
    aligned = {**names, **_window(now, 86_400, 300)}
    spans = [aligned]
    filled_spans = [
        {**aligned, "since": format_time(parse_time(aligned["since"]) + timedelta(seconds=60))},
        {**names, **_window(now, 86_400, 600)},
        {**names, **_window(now, 3 * 86_400, 900)},
        {**names, **_window(now, 30 * 3600, 300)},
    ]
    user = UUID(scene.writer.id)
    for index, params in enumerate([*spans, *filled_spans]):
        if index == len(spans):
            filled(keys.hub)
        query = summary.checked(params, now)
        with keys.hub.pool.connection() as connection:
            platform = platform_state(connection, keys.hub.config.platform_root_key)
            inputs = summary.read(connection, user, query, platform, now)
        assert inputs.steps is None, params
        assert inputs.own is not None, params
        answer = scene.writer.browser.get(SUMMARY, params=params)
        assert answer.status_code == 200, answer.text


def _sample_nodes(connection: Any, statement: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    [(plan,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params).fetchall()
    nodes: list[dict[str, Any]] = []

    tables = ("subscription_sample", "operator_sample", "subscription_step", "operator_step")

    def walk(node: dict[str, Any]) -> None:
        if node.get("Relation Name") in tables:
            nodes.append(node)
        for child in node.get("Plans", []):
            walk(child)

    walk(plan[0]["Plan"])
    return nodes


def test_the_reads_are_index_ranges_of_the_steps_and_probes_of_two_rows(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """ADR-1191 (100 ms per statement): the rows of the steps come from an index-only range of the covering primary key
    per subscription; every probe of the samples reads at most two index rows per subscription."""
    scene = _Scene(keys, 17)
    scene.first()
    filled(keys.hub)
    now = keys.hub.clock()
    for table in ("subscription_step", "operator_step", "subscription_sample", "operator_sample"):
        owner.execute(f"VACUUM ANALYZE hub.{table}")
    span = summary.checked(_window(now, 86_400, 300), now).span
    assert span is not None
    found = stepcourse.grid(span, now)
    params = stepcourse._params(span, found)
    ids = [UUID(record) for record in (*scene.own, scene.former, scene.shared, scene.moved)]
    owners: list[UUID | None] = [UUID(scene.writer.id)] * 3 + [None, None]
    pairs = [(scene.keys.issuer.id, "Seat-A"), (scene.keys.issuer.id, "seat-b"), (scene.device.id, "seat-b")]
    files = {"devices": [UUID(str(pair[0])) for pair in pairs], "labels": [pair[1] for pair in pairs]}
    with keys.hub.pool.connection() as connection:
        for statement, values, index in (
            (
                stepcourse.RECORD_ROWS,
                {**params, "ids": ids, "owners": owners, "times": [False] * len(ids)},
                "subscription_step_pkey",
            ),
            (stepcourse.FILE_ROWS, {**params, **files}, "operator_step_pkey"),
        ):
            nodes = _sample_nodes(connection, statement, values)
            assert [(node["Node Type"], node["Index Name"]) for node in nodes] == [("Index Only Scan", index)], nodes
        probes = (
            (stepcourse.PROBE_OWN, {**params, "ids": ids[:3], "owner": UUID(scene.writer.id)}),
            (stepcourse.PROBE_ANY, {**params, "ids": ids[3:]}),
            (stepcourse.BEFORE_SPAN, {**params, "ids": ids[:3], "at": span.since, "bucket": bucket_start(span.since)}),
            (stepcourse.PROBE_FILE, {**params, **files}),
        )
        for statement, values in probes:
            nodes = _sample_nodes(connection, statement, values)
            assert nodes, statement
            for node in nodes:
                assert node["Node Type"] in ("Index Scan", "Index Only Scan"), node
                assert node["Actual Rows"] <= 2, node
                assert node.get("Rows Removed by Filter", 0) <= node["Actual Loops"], node
