"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 section 6): the routes this change touches answer within 100 ms each
at a volume like production's - `GET /v1/me/subscriptions/summary` (without a course, and with the page's course of
24 hours in its variant) and `GET /v1/me/attention/summary` (the tile "Needs a decision"), both of which read the
caller's own subscription login of the second agent program while `multi_agent` is on
(`agent_hub.subscriptions.summary.program_rows`) - and so do that read's own statements (`store.family_records`, one
joined read of the records and their readings, the hub's verdict of the record, `verdict.verdicts`, and `program_rows`
with that verdict and the limits of the family's key). Also the course's read of the caller's samples
(`history.own_rows`, which now reads the samples of both programs' kinds) and the device's push of a reading of the
second program's login (`POST /v1/device/outbox`, `quota` with `family`, with windows and `unavailable`), which with
this change keeps a sample of it (`history.record_family_reading`, timed on its own as well).

The volume is the one of `test_program_limits_timing.volume` (many sessions of many owners, most of them ended, a long
log of decisions, limits and observations, the history under the writer's keys of both programs) plus stored records of
other owners of both programs (`hub.credential`), a reading kept for each of them (`hub.subscription_quota`), the
samples of `SAMPLED` of them over `SAMPLE_DAYS` days and the writer's own records of both programs with their readings
and 90 days of samples (`hub.subscription_sample`). It is an estimate of production's: no production row was
read.

Every call is timed, the first one of each route and query included: the summary's first request is the first the
hub answers on that route, and the first of each query writes the read log's first row of its key. The test client's
contract checks of each call run right after its timer stops (`_slowest`, `contracts_after`): before, the check of an
answer's JSON schema fell into the first call of each query only, as the client checks each text once (on a work VM
with 4 cores 9.3 ms of the 23.3 ms of the first call with the course, 0 ms in the calls after it).

The "before" figures of ADR-1191 section 6 are taken by this same test on the source of the pull request's base (the
branch of the stored reading of the second program): a worktree of the base with this file and
`test_subscription_summary_program.py` copied in, run with `AGENT_HUB_E87_BEFORE=1` (`BEFORE`) - the same volume,
`TRIES`, client and bound. The writer's reading of the second program is written into `hub.subscription_quota`
directly, so the volume is the same on every source; the statements of this change's own calls are left out there
(`_after_only`). CI never sets the variable."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.models import limits
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from agent_hub.subscriptions import history, store, summary
from agent_hub.subscriptions import verdict as verdict_rule
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_program_limits import FAMILY, _pinned
from tests.platform.hub.models.test_program_limits_timing import (
    _RECORD,
    BEFORE,
    BOUND,
    SEEDED,
    _plan,
    _slowest,
    _slowest_prepared,
    clone,
    volume,
)
from tests.platform.hub.models.test_program_quota import announce, as_central
from tests.platform.hub.models.test_subscription_summary import PRIMARY, _record
from tests.platform.hub.models.test_subscription_summary_program import PROGRAM, _program_record
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.courses_support import prepared
from tests.platform.hub.usage.support import window

CREDENTIALS = 100_000
"""Stored records (`hub.credential`) of other owners, of both programs and both access kinds."""
_READINGS = """
INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)
SELECT c.id, c.owner_id, %(windows)s, false, %(now)s - (abs(hashtext(c.id::text)) %% 3600) * interval '1 second',
  %(device)s
FROM hub.credential c WHERE c.kind IN ('claude_subscription', 'openai_subscription') AND c.owner_id <> %(writer)s
ON CONFLICT (credential_id) DO NOTHING
"""
"""A reading kept for every subscription record of the other owners: the table the joined read probes."""
_WRITER_READING = """
INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)
VALUES (%(id)s, %(writer)s, %(windows)s, false, %(now)s, %(device)s)
"""
"""The writer's reading of the second program's login, written as `store_family_reading` keeps it."""
SAMPLED = 1_000
"""Subscription records of other owners with a course (`hub.subscription_sample`)."""
SAMPLE_DAYS = 10
"""Their samples: one per 5-minute bucket over this many days (2,880 each, 2.88 million rows)."""
WRITER_DAYS = 90
"""The writer's own records of both programs: one sample per 15 minutes over the retention of 90 days (8,640 each)."""
_SAMPLES = """
INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)
SELECT c.id, c.owner_id, b.bucket, b.bucket, %(reading)s, %(state)s, %(state)s
FROM (SELECT id, owner_id FROM hub.credential WHERE kind = ANY(%(kinds)s) AND {which} ORDER BY id LIMIT %(records)s) c
CROSS JOIN LATERAL (SELECT %(start)s - i * make_interval(secs => %(every)s) AS bucket
  FROM generate_series(1, %(count)s) i) b
ON CONFLICT DO NOTHING
"""
"""Samples of `records` records (`which`) of both programs, `count` of them `every` seconds apart before `start`."""
SUMMARY = "/v1/me/subscriptions/summary"
ATTENTION = "/v1/me/attention/summary"


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _windows(keys: Keys) -> Any:
    clock = keys.hub.clock()
    return Jsonb(
        [
            window("five_hour", 40, format_time(clock + timedelta(hours=2))),
            window("seven_day", 20, format_time(clock + timedelta(hours=72))),
        ]
    )


def _estate(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    """The writer's records of both programs with their readings, and the volume around them (module docstring)."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    _record(meter, writer, PRIMARY, primary=True)
    clock = keys.hub.clock()
    later, week = (format_time(clock + timedelta(hours=hours)) for hours in (2, 72))
    assert meter.quota(writer.id, window("five_hour", 10, later), window("seven_day", 30, week)) == ("ok", None)
    _program_record(keys)
    values = {"id": PROGRAM, "writer": writer.id, "windows": _windows(keys), "now": clock, "device": keys.device.id}
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_WRITER_READING, values)
    session = _pinned(keys, "subscription")
    # only the bulk loads run as marked fixture setup (`tests/platform/hub/statement_budget.py`): the records, the
    # reading, the hub's quota request and the pinned session above are hub work and stay unmarked
    with statement_budget.fixture_setup("estate"):
        _bulk(keys, owner, session, values, clock)


def _bulk(keys: Keys, owner: psycopg.Connection[Any], session: str, values: dict[str, Any], clock: datetime) -> None:
    """The test's own bulk loads of `_estate`: the session volume and the records, readings and samples around it."""
    writer = keys.bill.meter.scene.writer
    # the history under the writer's keys of both programs
    volume(keys.hub, owner, session, sorted({limits.own_key(writer.id), limits.own_key(writer.id, FAMILY)}))
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "credential", PROGRAM, CREDENTIALS, _RECORD)
        connection.execute(_READINGS, values)
        newest = bucket_start(clock) - timedelta(minutes=5)
        sample: dict[str, Any] = {
            "reading": Jsonb(
                {
                    "fetched_at": format_time(clock),
                    "device_id": keys.device.id,
                    "unreadable": False,
                    "windows": list(_windows(keys).obj),
                }
            ),
            "state": Jsonb({"usable": True, "binding": "five_hour", "release": None}),
            "kinds": ["claude_subscription", "openai_subscription"],
            "start": newest,
        }
        others = {**sample, "records": SAMPLED, "every": 300, "count": SAMPLE_DAYS * 288, "writer": writer.id}
        connection.execute(_SAMPLES.format(which="owner_id <> %(writer)s"), others)
        # the writer's own course ends before the bucket of the readings the test pushes (`_pushes`)
        own = {
            **sample,
            "start": newest - timedelta(minutes=10),
            "records": 2,
            "every": 900,
            "count": WRITER_DAYS * 96,
            "writer": writer.id,
        }
        connection.execute(_SAMPLES.format(which="owner_id = %(writer)s"), own)
    owner.execute("ANALYZE hub.credential, hub.subscription_quota, hub.subscription_sample")


def _get(actor: Any, path: str, **params: str) -> Any:
    response = actor.browser.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def estate(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """`_estate` before the test's call; only its bulk loads (`_bulk`) run as marked fixture setup
    (`tests/platform/hub/statement_budget.py`): they are the test's own SQL, reported with the test, not hub work."""
    _estate(keys, owner)
    # the seed's checkpoints and autovacuum before the first timed call
    quiet(migrated_db, *SEEDED, "hub.subscription_quota", "hub.subscription_sample")


@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.usefixtures("estate")
def test_the_summary_with_the_second_programs_subscription_answers_within_100_ms_at_production_volume(
    keys: Keys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = keys.bill.meter.scene.writer
    start = bucket_start(keys.hub.clock())
    course = {
        "since": format_time(start - timedelta(hours=24)),
        "until": format_time(start + timedelta(minutes=5)),
        "step": "300",
        "ahead": "86400",
        "variant": "general",
    }
    # the job's pass of the course before the timed calls, which read it (`agent_hub.subscriptions.prepared`)
    prepared(keys.hub, writer.id)
    answers: list[Any] = []
    # every call timed, the first of each route and query too: the hub's first summary request writes the read log's
    # first row of its key (`agent_hub.http.readlog`), which the hub's measure includes (ADR-1191 section 2)
    figures = {
        f"GET {SUMMARY}": _slowest(lambda: answers.append(_get(writer, SUMMARY))),
        f"GET {SUMMARY} (24 h course, variant general)": _slowest(lambda: _get(writer, SUMMARY, **course)),
        f"GET {ATTENTION}": _slowest(lambda: _get(writer, ATTENTION)),
    }
    keys_of = [item["key"] for item in answers[0]["general"]["subscriptions"]]
    # the second program's login is a row only where the source reads it
    assert keys_of == ([PRIMARY] if BEFORE else [PRIMARY, PROGRAM]), keys_of
    span = history.checked(course["since"], course["until"], course["step"], keys.hub.clock())
    user = UUID(writer.id)
    with keys.hub.pool.connection() as connection:
        # timed from the first call on; the checks of the rows and of the plans come after the timed calls
        rows: list[Any] = []
        figures["history.own_rows (24 h span)"] = _slowest(
            lambda: rows.append(history.own_rows(connection, user, span))
        )
        if not BEFORE:
            figures["history.own_rows (24 h span, with the families)"] = _slowest(
                lambda: rows.append(history.own_rows(connection, user, span, families=True))
            )
        assert all(rows), rows
        # the samples before the span: read through the partial indexes of hub.credential, never the whole table
        params = {**history._params(span), "user": user}
        statements = {"OWN_BEFORE": history.OWN_BEFORE}
        if not BEFORE:
            statements["OWN_BEFORE_FAMILIES"] = history.OWN_BEFORE_FAMILIES
        for name, statement in statements.items():
            nodes = _plan(connection, statement, params)
            print(f"\nPLAN {name}: {json.dumps(_brief(nodes))}")
            assert [node for node in nodes if _scans_credential(node)] == [], nodes
    figures.update(_pushes(keys, monkeypatch))
    if not BEFORE:  # this change's own statements (module docstring)
        figures.update(_after_only(keys))
    # one line per timed call, each at the start of a line (pytest's progress may stand before the first print)
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    assert all(max(found) < BOUND for found in figures.values()), figures


def _scans_credential(node: dict[str, Any]) -> bool:
    """A node that reads the whole table hub.credential."""
    return node["Node Type"] == "Seq Scan" and node.get("Relation Name") == "credential" and node.get("Schema") == "hub"


def _brief(nodes: list[dict[str, Any]]) -> list[str]:
    """The nodes of a plan as `<type> <relation> <index>`, for the record of the run."""
    return [
        " ".join(str(part) for part in (node["Node Type"], node.get("Relation Name"), node.get("Index Name")) if part)
        for node in nodes
    ]


def _samples(keys: Keys) -> int:
    """The samples of the writer's second program's record."""
    [(count,)] = keys.rows("SELECT count(*) FROM hub.subscription_sample WHERE credential_id = %s", PROGRAM)
    return int(count)


def _pushes(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[float]]:
    """`POST /v1/device/outbox` with a `quota` item with `family` from the device that polls the writer, `TRIES` times
    each form - windows, and `unavailable` - through the hub's application; each item a newer reading (`fetched_at`
    one millisecond later, all within the last minute). With this change each push also writes the record's sample
    (`history.record_family_reading`); the base keeps none. The polling device is a central executor that takes the
    measurement, the only device that reports that quota (decision of 2026-12-22, variant B, #2072): its runner
    announces the measurement before each push, outside the measure (`test_program_quota_timing.py` does the same)."""
    meter = keys.bill.meter
    writer = meter.scene.writer.id
    meter.desk.online(meter.low)
    as_central(keys, monkeypatch, meter.low)
    start = keys.hub.clock() - timedelta(minutes=1)
    later = format_time(keys.hub.clock() + timedelta(hours=2))
    sent = iter(range(1, 1_000))

    def push(unavailable: bool) -> None:
        body: dict[str, Any] = {
            "owner_id": writer,
            "family": FAMILY,
            "fetched_at": format_time(start + timedelta(milliseconds=next(sent))),
        }
        if unavailable:
            body["unavailable"] = True
        else:
            body["windows"] = [window("five_hour", 40, later)]
        assert meter.status("quota", body, meter.low) == ("ok", None)

    def announced() -> None:
        announce(keys, meter.low)

    made = _samples(keys)
    figures = {
        "POST /v1/device/outbox (quota with family, windows)": _slowest_prepared(announced, lambda: push(False)),
        "POST /v1/device/outbox (quota with family, unavailable)": _slowest_prepared(announced, lambda: push(True)),
    }
    # the readings of one minute share one bucket: this change keeps one sample of them, the base none
    assert _samples(keys) - made == (0 if BEFORE else 1), _samples(keys) - made
    return figures


def _after_only(keys: Keys) -> dict[str, list[float]]:
    """The figures of this change's own statements: the joined read of the records and readings, the hub's verdict of
    the second program's record (`verdict_rule.verdicts`, the rule of the first program's records) and the rows, which
    read both."""
    writer = UUID(keys.bill.scene.writer.id)
    now = keys.hub.clock()
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        # timed from the first call on; each series' results are checked after it
        records: list[Any] = []
        figures = {"store.family_records": _slowest(lambda: records.append(store.family_records(connection, writer)))}
        found = records[0]
        assert [str(item.identity.id) for item in found] == [PROGRAM]
        identities = [item.identity for item in found]
        figures["verdict.verdicts (the second program's record)"] = _slowest(
            lambda: verdict_rule.verdicts(connection, writer, identities, platform)
        )
        rows: list[Any] = []
        figures["summary.program_rows"] = _slowest(
            lambda: rows.append(summary.program_rows(connection, writer, now, platform))
        )
        # the record is signed under the writer's `CK` epoch: the rows the routes read verify it
        [row] = rows[0]
        assert row.verdict == verdict_rule.VERIFIED
        figures["history.record_family_reading (UPSERT_SAMPLE)"] = _slowest(
            lambda: history.record_family_reading(connection, writer, FAMILY)
        )
        return figures
