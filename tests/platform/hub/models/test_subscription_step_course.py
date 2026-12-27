"""U-HUB-subscriptions (the course read from prepared rows only; ADR-2721, ADR-091 section 3c, ADR-1191): `GET
/v1/me/subscriptions/summary` with a span reads its course from the packed step rows (`hub.subscription_course`,
`hub.operator_course`, ADR-3046) and the figures of the newest samples (`hub.subscription_newest`,
`hub.operator_newest`, `agent_hub.subscriptions.stepcourse`), never from a sample. Every test compares that course with
the one function computed from every stored sample that counts for the row - `summary.Series.before` and
`summary.FileSeries.before` (`course_reference.course_charts`, `_reference`): samples stored in a random order through
the write path, every kind of row (own records, one with a former owner, the second program's own login is not on in
this scene; records of other owners, one with two owners; token files of two devices, read and never read; a record
named like a token file), the ranges of the web and the tool, a span the end cuts, spans no step table holds as asked,
and samples that keep arriving after the clock moved."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.db.pool import transaction
from agent_hub.models import limits
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import history, stepcourse, steps, summary
from tests.platform.hub.models.course_reference import Course, course_charts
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
    """The course from every sample (module docstring) over the span the prepared rows hold for `params`
    (`stepcourse.held`): per own record the caller's samples as owner, per record of another owner every sample of any
    owner, per token file every sample of the devices whose current snapshot lists it; with `count` the course of the
    first `count` rows that verify only."""
    now = keys.hub.clock()
    query = summary.checked(params, now)
    assert query.span is not None
    span = stepcourse.held(query.span, now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        rows = summary.read(connection, UUID(user), summary.Query(query.names, None), platform, now).rows
        orgs = summary._granted(connection, UUID(user), platform)
        countable = [row for row in rows if not summary.unverifiable(row)][:count]
        records: dict[str, list[summary.RecordSample]] = {}
        payload = "SELECT at, reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s"
        for row in countable:
            if row.source == "record":
                every = _rows(connection, payload + " AND owner_id = %s ORDER BY at", row.key, user)
            elif row.source == "shared":
                every = _rows(connection, payload + " ORDER BY at", row.key)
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
                    "SELECT at, entry FROM hub.operator_sample WHERE device_id = %s AND label = %s",
                    device,
                    label,
                ):
                    sample = summary.file_sample_of(summary.ms_of(at), history.file_sample(at, entry, steps.FOREVER))
                    labelled.setdefault(str(label), []).append(sample)
            for label in sorted(labelled):
                files.setdefault(label, []).extend(labelled[label])
        files = {label: sorted(samples, key=lambda sample: sample.at) for label, samples in files.items()}
    at = summary.ms_of(now)
    lines = summary.lines_of(rows)
    assert lines == list(summary.line_totals([row for row in rows if not summary.unverifiable(row)], at))
    return course_charts(Course(records, files), countable, lines, span, at)


def _from_steps(keys: Keys, user: str, params: dict[str, str]) -> dict[bool, Any]:
    """The course of `params` as the hub reads it from the prepared rows."""
    now = keys.hub.clock()
    query = summary.checked(params, now)
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        inputs = summary.read(connection, UUID(user), query, platform, now)
    assert inputs.course is not None, params
    answer = summary.compute(inputs, query, now)
    return {False: answer["general"]["history"], True: answer["fable"]["history"]}


def _answer(actor: Any, params: dict[str, str]) -> dict[str, Any]:
    """The answer of the route to `params`."""
    answer = actor.browser.get(SUMMARY, params=params)
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def test_an_answer_reads_the_limits_of_its_rows_once(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-2721 point 11: the records of an answer - the caller's own and those of other owners - share one read of the
    limits, also with a course; the token files, whose names their own read finds, are the only other one."""
    scene = _Scene(keys, 7)
    asked: list[list[str]] = []
    real = limits.active

    def counted(connection: Any, found: Any, now: datetime) -> Any:
        asked.append(list(found))
        return real(connection, asked[-1], now)

    monkeypatch.setattr(limits, "active", counted)
    for params in ({}, _window(keys.hub.clock(), *RANGES[-1])):
        asked.clear()
        answer = scene.writer.browser.get(SUMMARY, params=params)
        assert answer.status_code == 200, answer.text
        of_records = [found for found in asked if not all(key.startswith(limits.OPERATOR) for key in found)]
        assert len(of_records) == 1
        assert {limits.own_key(UUID(scene.writer.id)), *scene.own, scene.shared} <= set(of_records[0])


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
    answer = _answer(scene.writer, params)
    assert answer["general"]["history"] == expected[False]
    assert answer["fable"]["history"] == expected[True]
    one = _answer(scene.writer, {**params, "variant": "fable"})
    assert one["fable"]["history"] == expected[True]
    assert one["general"] is None


def test_a_span_the_tables_do_not_hold_as_asked_is_answered_on_the_one_they_hold(keys: Keys) -> None:
    """Off the grid of the step, a step length the tables do not keep, and a start earlier than its length keeps: the
    course comes from the prepared rows over the span they hold, which the answer names (no 400, no sample read)."""
    scene = _Scene(keys, 5)
    scene.first()
    filled(keys.hub)
    now = keys.hub.clock()
    names = {"names": scene.query["names"]}
    aligned = {**names, **_window(now, 86_400, 300)}
    spans = [
        ({**aligned, "since": format_time(parse_time(aligned["since"]) + timedelta(seconds=60))}, 300),
        ({**names, **_window(now, 86_400, 600)}, 300),
        ({**names, **_window(now, 3 * 86_400, 900)}, 1800),
        ({**names, **_window(now, 30 * 3600, 300)}, 1800),
        ({**names, **_window(now, 80 * 86_400, 86_400)}, 21_600),
    ]
    for params, step in spans:
        answer = _answer(scene.writer, params)
        expected = _reference(keys, scene.writer.id, params)
        assert {False: answer["general"]["history"], True: answer["fable"]["history"]} == expected, params
        course = answer["general"]["history"]
        assert course["step"] == step
        assert course["since"] <= params["since"]
        assert course["until"] >= params["until"]
        assert answer["history_page"]["prepared"] is True


def test_the_course_says_that_the_backfill_is_not_done(keys: Keys) -> None:
    """A sample kept before the write path existed has no prepared row: until the backfill is done the course answers
    without its values and says so (`history_page.prepared` false), never from the sample; then it has them."""
    scene = _Scene(keys, 23)
    scene.first()
    device, moment = keys.bill.meter.low.id, keys.hub.clock() - timedelta(minutes=2)
    values = _record_sample(scene.rng, moment, device)
    old = new_id()
    _record(keys.bill.meter, scene.writer, old)
    insert = (
        "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)"
    )
    keys.bill.meter.execute(insert, old, scene.writer.id, bucket_start(moment), moment, *(Jsonb(v) for v in values))
    params = {"names": scene.query["names"], **_window(keys.hub.clock(), 86_400, 300)}
    before = _answer(scene.writer, params)
    assert before["history_page"]["prepared"] is False
    filled(keys.hub)
    after = _answer(scene.writer, params)
    assert after["history_page"]["prepared"] is True
    assert after["general"]["history"] == _reference(keys, scene.writer.id, params)[False]


def test_a_backfill_that_ends_while_the_course_is_read_leaves_it_not_prepared(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2721: the answer read its rows before the backfill's last step committed, so its answer may miss
    values and says so; the next course is prepared."""
    scene = _Scene(keys, 23)
    scene.first()
    parts = stepcourse.record_parts
    ended: list[bool] = []

    def read_then_filled(*args: Any) -> list[stepcourse.Part]:
        found = parts(*args)
        if not ended:
            filled(keys.hub)
            ended.append(True)
        return found

    monkeypatch.setattr(stepcourse, "record_parts", read_then_filled)
    params = {"names": scene.query["names"], **_window(keys.hub.clock(), 86_400, 300)}
    first = scene.writer.browser.get(SUMMARY, params=params).json()
    assert ended == [True]
    assert first["history_page"]["prepared"] is False
    assert _answer(scene.writer, params)["history_page"]["prepared"] is True


def test_a_former_owners_samples_count_only_where_the_rule_says(keys: Keys) -> None:
    """An own record counts the caller's samples alone: a step before the first of them is null, whatever its former
    owner measured; a subscription of another owner counts the newest sample of any owner, so its change of owner
    leaves no gap: from the former owner's newest sample on that one counts until the new owner's first."""
    meter = keys.bill.meter
    writer, reader, admin = meter.scene.writer, meter.scene.reader, meter.scene.admin
    scene = _Scene(keys, 31)
    filled(keys.hub)
    now = keys.hub.clock()
    first, second = now - timedelta(minutes=50), now - timedelta(minutes=22)
    own, shared = scene.former, scene.moved
    for record, former, owner in ((own, reader, writer), (shared, admin, reader)):
        scene.owner(record, former.id)
        scene.record(record, former.id, [first])
        scene.owner(record, owner.id)
        scene.record(record, owner.id, [second])
    params = _window(now, 3600, 300, lead=False)
    span = summary.checked(params, now).span
    assert span is not None
    grid = stepcourse.grid(span, now)
    with keys.hub.pool.connection() as connection:
        ids, owners = [UUID(own), UUID(shared)], [UUID(writer.id), None]
        parts = stepcourse.record_parts(connection, span, grid, ids, owners)

    def index(moment: datetime) -> int:
        return (summary.ms_of(moment) - grid.since) // grid.size

    cells = {key: stepcourse.part_cells(part, grid).at for key, part in zip((own, shared), parts, strict=True)}
    live = range(grid.live)
    assert [step for step in live if cells[own][step] is not None] == [step for step in live if step >= index(second)]
    assert cells[shared][: grid.live] == [
        None if step < index(first) else summary.ms_of(first if step < index(second) else second) for step in live
    ]
    assert _from_steps(keys, writer.id, params) == _reference(keys, writer.id, params)


def _nodes(connection: Any, statement: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Every node of the executed plan of `statement`."""
    [(plan,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params).fetchall()
    nodes: list[dict[str, Any]] = []

    def walk(node: dict[str, Any]) -> None:
        nodes.append(node)
        for child in node.get("Plans", []):
            walk(child)

    walk(plan[0]["Plan"])
    return nodes


def test_the_reads_are_index_ranges_of_the_prepared_rows(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    """ADR-1191 (100 ms per statement), ADR-3046: the rows of the steps come from the packed row of the span's length by
    the primary key, at most one per owner and subscription (one per device and file), the newest samples' figures by
    the primary key, at most one row per owner (two per file); no statement of the course names a table of samples."""
    scene = _Scene(keys, 17)
    scene.first()
    filled(keys.hub)
    now = keys.hub.clock()
    for table in ("subscription_course", "operator_course", "subscription_newest", "operator_newest"):
        owner.execute(f"VACUUM ANALYZE hub.{table}")
    span = summary.checked(_window(now, 86_400, 300), now).span
    assert span is not None
    params = stepcourse._params(span)
    ids = [UUID(record) for record in (*scene.own, scene.former, scene.shared, scene.moved)]
    owners: list[UUID | None] = [UUID(scene.writer.id)] * 3 + [None, None]
    pairs = [(scene.keys.issuer.id, "Seat-A"), (scene.keys.issuer.id, "seat-b"), (scene.device.id, "seat-b")]
    files = {"devices": [UUID(str(pair[0])) for pair in pairs], "labels": [pair[1] for pair in pairs]}
    records = {**params, "ids": ids, "owners": owners, "times": [False] * len(ids)}
    with keys.hub.pool.connection() as connection:
        # the newest tables of a test are one page, which a whole scan and a hash join read as fast
        for plan in ("seqscan", "hashjoin", "mergejoin", "material"):
            connection.execute(f"SET LOCAL enable_{plan} = off")
        for statement, values, kinds, index in (
            (stepcourse.RECORD_ROWS, records, {"Index Scan"}, "subscription_course_pkey"),
            (stepcourse.FILE_ROWS, {**params, **files}, {"Index Scan"}, "operator_course_pkey"),
            (stepcourse.RECORD_NEWEST, records, {"Index Scan"}, "subscription_newest_pkey"),
            (stepcourse.FILE_NEWEST, files, {"Index Scan"}, "operator_newest_pkey"),
        ):
            assert "_sample" not in statement
            nodes = [node for node in _nodes(connection, statement, values) if "Relation Name" in node]
            assert [node["Index Name"] for node in nodes] == [index], nodes
            assert {node["Node Type"] for node in nodes} <= kinds, nodes
            if index.endswith("newest_pkey"):
                assert nodes[0]["Actual Rows"] <= 2, nodes
            if index.endswith("course_pkey"):
                # one packed row per owner of the span's length, whatever the number of steps
                assert all(node["Actual Rows"] <= 2 for node in nodes), nodes
