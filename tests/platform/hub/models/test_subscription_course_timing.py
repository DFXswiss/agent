"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 section 6; violation V11 of `docs/platform/hub-call-inventory.md`):
`GET /v1/me/subscriptions/summary` of a caller with 200 subscriptions (`MAX_SUBSCRIPTIONS`) answers within 100 ms on
every request - without a course and with the course of every range of the page, the first request of the hub on the
route and the first of each range included - and every statement behind it and every statement of the job
`subscriptions.courses` that computes the courses stays within 100 ms, as the hub measures them itself
(`agent_hub.http.timing`, ADR-1191 section 2).

Two volumes of samples of the 200 records over 90 days (`hub.subscription_sample`):

- `six_hours`: one sample every 6 hours (72,400 rows), the volume of
  `test_subscription_summary.py::test_two_hundred_subscriptions_over_90_days_fit_into_one_answer`, at which the course
  read inside the request took 312 to 361 ms on CI (#1656) and 275 to 303 ms on a work VM with 4 cores;
- `fifteen_minutes`: one sample every 15 minutes, as the devices measure (1,728,200 rows), at which that read took 1.6
  to 2.6 s.

Each record is sealed and signed as the hub stores it and has a reading (`hub.subscription_quota`), so the rows of the
answer are those of production: 200 verdicts, readings and states. The caller also holds the platform role `operator`
with a granted organization, whose two platform devices list `FILES` token files with samples at the same cadence
(`hub.operator_sample`, 2 x 30 files: about 21,700 and 520,000 rows), so the job reads every token file of a granted
organization as well (`history.labels`, `history.label_rows`) and stores the parts with the course. The order of the
calls is the page's: the first read finds no course, the job keeps the course of every range of the reader (its read
log row), and the following reads give the stored course - as it is, and with the keys of the names of 30 records named
like the 30 token files, which fold the files into them (`course.fold`); every call is timed, also the first of each
kind. The figures are printed for the record of the run (`E-87 ...`)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.scheduler import settings
from agent_hub.subscriptions import course, jobs
from agent_hub.subscriptions.summary import name_key
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_program_limits_timing import TRIES
from tests.platform.hub.models.test_quotas import _subscription
from tests.platform.hub.models.test_subscription_summary import _operator, _record
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.usage.support import window

SUMMARY = "/v1/me/subscriptions/summary"
VOLUMES = {"six_hours": 21_600, "fifteen_minutes": 900}
"""The seconds between two samples of a record."""
_SAMPLES = """
INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)
SELECT c.id, c.owner_id, b, b + interval '7 seconds', %(reading)s, %(state)s, %(state)s
FROM generate_series(%(start)s::timestamptz, %(end)s::timestamptz, make_interval(secs => %(every)s)) b
CROSS JOIN hub.credential c WHERE c.owner_id = %(owner)s ORDER BY b, c.id
"""
"""The samples of every record of the owner, in the order of time as the devices write them (each round of the 200
records on the same pages, so a record's samples are spread over the table), each 7 seconds into its bucket."""
FILES = 30
"""Token files of the operator's granted organization, each listed by both of its platform devices."""
_FILE_SAMPLES = """
INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry)
SELECT d, l, b, b + interval '9 seconds', jsonb_set(jsonb_set(%(entry)s, '{name}', to_jsonb(l)), '{fetched_at}',
  to_jsonb(to_char((b + interval '9 seconds') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')))
FROM generate_series(%(start)s::timestamptz, %(end)s::timestamptz, make_interval(secs => %(every)s)) b
CROSS JOIN unnest(%(devices)s::uuid[]) d CROSS JOIN unnest(%(labels)s::text[]) l
ORDER BY b, d, l
ON CONFLICT DO NOTHING
"""
"""The samples of every token file of every device, in the order of time, each 9 seconds into its bucket."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _estate(keys: Keys, every: int) -> list[str]:
    """The 200 records of the writer with their readings and 90 days of samples (module docstring); their IDs."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    records = [new_id() for _ in range(MAX_SUBSCRIPTIONS)]
    _record(meter, writer, records[0], primary=True)
    for record in records[1:]:
        _record(meter, writer, record)
    clock = keys.hub.clock()
    windows = [
        window("five_hour", 12.5, format_time(clock + timedelta(hours=1))),
        window("seven_day", 40, format_time(clock + timedelta(days=3))),
        window("weekly:opus", 3, format_time(clock + timedelta(days=3))),
        window("weekly:claude-fable-5-2", 61, format_time(clock + timedelta(days=3))),
    ]
    meter.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " SELECT c.id, c.owner_id, %s, false, %s, %s FROM hub.credential c WHERE c.owner_id = %s",
        Jsonb(windows),
        clock - timedelta(minutes=3),
        meter.low.id,
        writer.id,
    )
    reading = {"fetched_at": format_time(clock), "device_id": meter.low.id, "unreadable": False, "windows": windows}
    newest = datetime.fromtimestamp(int(clock.timestamp()) // 300 * 300, UTC) - timedelta(minutes=5)
    with keys.hub.pool.connection() as connection:
        connection.execute(
            _SAMPLES,
            {
                "reading": Jsonb(reading),
                "state": Jsonb({"usable": True, "binding": "seven_day", "release": None}),
                "start": newest - timedelta(days=90, hours=6),
                "end": newest,
                "every": every,
                "owner": writer.id,
            },
        )
    _files(keys, every, newest)
    return records


def _files(keys: Keys, every: int, newest: datetime) -> None:
    """The writer holds the platform role `operator` with an organization the platform log grants the operator's
    subscriptions: `FILES` token files listed by each of the two platform devices of the organization, with 90 days of
    samples of every device and file (`hub.operator_sample`), in the order of time (module docstring)."""
    meter = keys.bill.meter
    _operator(keys, meter.scene.writer.id)
    clock = keys.hub.clock()
    read = format_time(clock - timedelta(minutes=2))
    later = format_time(clock + timedelta(hours=2))
    entries = [
        _subscription(f"seat-{index:02d}", "usable", fetched_at=read, windows=[window("five_hour", 30, later)])
        for index in range(FILES)
    ]
    devices = (keys.issuer, keys.device)
    for device in devices:
        keys.bill.platform(device)
        assert keys.status("operator_quota", {"at": read, "subscriptions": entries}, device) == ("ok", None)
    with keys.hub.pool.connection() as connection:
        connection.execute(
            _FILE_SAMPLES,
            {
                "devices": [device.id for device in devices],
                "labels": [entry["name"] for entry in entries],
                "entry": Jsonb(entries[0]),
                "start": newest - timedelta(days=90, hours=6),
                "end": newest - timedelta(minutes=5),
                "every": every,
            },
        )


def _slowest(call: Any) -> list[float]:
    """`TRIES` calls, each timed on its own by the test as well (the verdict is the hub's own measure)."""
    found = []
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        found.append(time.perf_counter() - started)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1500)
@pytest.mark.parametrize("volume", list(VOLUMES))
def test_the_summary_of_200_subscriptions_answers_within_100_ms_with_the_stored_course(
    keys: Keys, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, volume: str
) -> None:
    records = _estate(keys, VOLUMES[volume])
    # the seed's checkpoints and autovacuum before the first timed call
    quiet(migrated_db, "hub.credential", "hub.subscription_quota", "hub.subscription_sample", "hub.operator_sample")
    assert keys.rows("SELECT count(*) FROM hub.operator_sample")[0][0] >= 2 * FILES * 361
    writer = keys.bill.meter.scene.writer
    fresh = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", fresh)

    def read(**query: str) -> Any:
        response = writer.browser.get(SUMMARY, params=query)
        assert response.status_code == 200, response.text
        return response.json()

    figures: dict[str, list[float]] = {}
    # the keys of the names of the first `FILES` records: each like a token file, which the read folds into it
    names = ",".join(f"{record}:{name_key(f'seat-{index:02d}')}" for index, record in enumerate(records[:FILES]))

    def measure(found: course.Range) -> None:
        """The page's reads of one range, the first included: the stored course, as it is and folded."""
        query = {"range": found.id, "ahead": str(found.seconds), "variant": "general"}
        answers: list[Any] = []
        figures[f"range {found.id}"] = _slowest(lambda: answers.append(read(**query)))
        named: list[Any] = []
        figures[f"range {found.id}, with the keys of the names"] = _slowest(
            lambda: named.append(read(**query, names=names))
        )
        figures[f"range {found.id}, both variants"] = _slowest(lambda: read(range=found.id))
        assert all(answer["course"]["current"] for answer in [*answers, *named])
        lines = answers[0]["general"]["history"]["lines"]
        # the primary record in "DFX Workspace", the others only to look at
        assert [(line["category"], line["provider"]) for line in lines] == [("workspace", "claude"), ("view", "claude")]
        steps = (found.seconds + found.step) // found.step
        assert all(len(line["values"]) == steps for line in lines)
        assert all(any(value is not None for value in line["values"]) for line in lines), lines
        assert len(answers[0]["general"]["subscriptions"]) == MAX_SUBSCRIPTIONS + FILES
        # folded: the token files left the list and the course
        assert len(named[0]["general"]["subscriptions"]) == MAX_SUBSCRIPTIONS
        assert named[0]["general"]["history"] != answers[0]["general"]["history"]

    # the hub's first request on the route, without a course; the job keeps the course of every range of the reader;
    # then the page's reads of every range
    figures["without a course"] = _slowest(read)
    first = read(range="1h")
    assert first["course"] == {"range": "1h", "as_of": None, "current": False, "failed": False}
    with timing.attributed("subscriptions.courses"):
        assert jobs.courses(keys.hub) == len(course.RANGES)
    for found in course.RANGES.values():
        measure(found)
    taken = fresh.snapshot()
    [route] = [found for found in taken.routes if found.route == SUMMARY]
    job = [found for found in taken.statements if "subscriptions.courses" in found.owner]
    request = [found for found in taken.statements if SUMMARY in found.owner]
    print(
        f"\nE-87 {volume} GET {SUMMARY}: {route.count} requests, slowest {route.largest * 1000:.1f} ms at the hub"
        + "".join(
            f"\nE-87 {volume} {name}: test's slowest {max(found) * 1000:.1f} ms" for name, found in figures.items()
        )
        + "".join(
            f"\nE-87 {volume} statement of the job: {found.count} x, slowest {found.largest * 1000:.1f} ms"
            f" {found.shape.text[:100]}"
            for found in sorted(job, key=lambda item: -item.largest)[:8]
        )
        + "".join(
            f"\nE-87 {volume} statement of the route: {found.count} x, slowest {found.largest * 1000:.1f} ms"
            f" {found.shape.text[:100]}"
            for found in sorted(request, key=lambda item: -item.largest)[:5]
        )
    )
    assert taken.failures == 0
    assert route.count == TRIES * (1 + 3 * len(course.RANGES)) + 1
    assert (route.over, route.largest < timing.BUDGET_SECONDS) == (0, True), route
    assert job, "the job's statements are measured"
    assert [found for found in job if found.largest >= timing.BUDGET_SECONDS] == []
    assert [found for found in request if found.largest >= timing.BUDGET_SECONDS] == []
