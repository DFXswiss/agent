"""`GET /v1/orgs/{org}/usage/hours` and `GET /v1/me/subscriptions/usage/hours` answer within the maximum for every span
of the bar chart "Token use per hour" at a production-like volume, and so do every statement of them, every step of the
job that sums the hours and every write of a five-minute row (ADR-2880, ADR-1191).

Volume: 90 days of use of 40 people, `SESSIONS` sessions at a time, so `DAYS` x 288 x `SESSIONS` five-minute rows of
each source, on `RECORDS` subscriptions, half of each provider: the caller's own, the ones the caller's organization
holds and two of another person the caller used (`_records`); beside them `SHARED` of another member the caller's
workspace may use, which every fetch of an answer checks again (`hours.still_shown`). Each route is read for 1 h, 5 h,
24 h, 7, 30 and 90 days, with hours that begin at :00, :30 and :45, by one reader who follows the orders
(SUB-HOURS-ORDER): while no hour is summed; then the job sums them all, each step measured; then beside late rows; then
after old use was reported that lies before the past the job summed; then by `READERS` readers of one user at once, who
all get their figures; then behind a job that stood still for `BEHIND` and has `LATE_LEFT` late rows of another
organization to move. Every request and every statement, also those of the orders' thread, must hold the bound, no
percentile (ADR-1191 section 2). Marked `timing`: it runs only in a measuring run."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from typing import Any
from urllib.parse import urlencode

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.http import maximum, timing
from agent_hub.subscriptions import hours, tokens, usagedays
from agent_hub.subscriptions.outbox import slot_of
from agent_platform import subsummary
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.outcome_support import all_measured
from tests.platform.hub.usage.support import Meter
from tests.platform.hub.usage.test_subscription_usage import SECOND, _record, _second

DAYS, SESSIONS, PEOPLE, RECORDS, SHARED = 90, 10, 40, 40, 200
SPANS = tuple(timedelta(hours=hours_) for hours_ in (1, 5, 24, 7 * 24, 30 * 24, 90 * 24))
LONGEST = timedelta(days=92)
"""The longest span a request may name."""
BEHIND, LATE_LEFT = timedelta(hours=24), 3 * usagedays.LATE_PAGE
MINUTES = ("0", "30", "45")
ROUNDS = 5
BOUND_MS = maximum.DEFAULT_MS
READERS = 10
"""More than the orders of one user the hub keeps waiting (`orders.WAITING`)."""
ORG_ROUTE, ME_ROUTE = "GET /v1/orgs/{org}/usage/hours", "GET /v1/me/subscriptions/usage/hours"
ORG_WORK, ME_WORK = "task org.usage.hours", "task me.subscriptions.usage.hours"
"""The owners of the statements that read the figures: the orders of each route (`orders.Scope`)."""
TABLES = (
    "hub.token_usage",
    "hub.subscription_usage",
    "hub.token_usage_person_day",
    "hub.token_usage_access_day",
    "hub.subscription_usage_org_day",
    "hub.subscription_usage_person_day",
    "hub.token_usage_late",
    "hub.subscription_usage_late",
    "hub.credential",
    "hub.subscription_use",
)
UUID7 = "overlay(overlay(md5({0}) PLACING '7' FROM 13) PLACING '8' FROM 17)::uuid"
"""An ID of a text in the form of the contracts: the answers are checked against them."""
SESSION_ID = UUID7.format("'s' || block || '-' || k")
PERSON_ID = UUID7.format("'u' || (k * 7 + block) %% %(people)s")
# a session lasts two hours; its person, access kind and subscription stay the same
SOURCE = (
    " FROM generate_series(0, %(slots)s - 1) s, generate_series(1, %(sessions)s) k,"
    " LATERAL (SELECT %(last)s::timestamptz - s * interval '5 minutes' AS slot, s / 24 AS block) a,"
    f" LATERAL (SELECT {SESSION_ID} AS session,"
    " CASE WHEN (k * 7 + block) %% %(people)s = 0 THEN %(caller)s::uuid"
    f" ELSE {PERSON_ID} END AS person) b"
)
COUNTS = "5, 1000 + s %% 97, 200 + k, 100000 + s, 5000 + k"
SEED = (
    "INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, model_id, requests, input_tokens,"
    " output_tokens, cache_read_tokens, cache_write_tokens) SELECT slot, session, %(org)s, person,"
    f" (%(access)s::text[])[1 + (k + block) %% 6], 'model', {COUNTS}{SOURCE}",
    "INSERT INTO hub.subscription_usage (slot, session_id, org_id, user_id, credential_id, owner_id, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) SELECT slot, session, %(org)s, person,"
    f" (%(records)s::uuid[])[1 + (k * 5 + block) %% %(count)s], (%(owners)s::uuid[])[1 + (k * 5 + block) %% %(count)s],"
    f" {COUNTS}{SOURCE}",
)
SEED_SHARED = (
    "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
    f" is_primary) SELECT {UUID7.format("'c' || k")}, %(owner)s, 'claude_subscription', 1, 1, 'h',"
    " decode(repeat('00', 32), 'hex'), decode(repeat('00', 64), 'hex'), %(now)s, %(now)s, false"
    " FROM generate_series(1, %(shared)s) k",
    "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
    " SELECT id, owner_id, false, jsonb_build_array(%(org)s::text), %(now)s FROM hub.credential"
    " WHERE owner_id = %(owner)s AND NOT is_primary",
)
"""Subscriptions of another member released for the organization: the caller's answer shows its use of each."""
LATE = (
    "UPDATE hub.{0} SET input_tokens = input_tokens + 1 WHERE slot = %(slot)s"
    " AND session_id = (SELECT session_id FROM hub.{0} WHERE slot = %(slot)s LIMIT 1)"
)


def _records(meter: Meter) -> list[tuple[str, str]]:
    """`RECORDS` subscriptions with their owners, half of each kind. The caller's own: all but one of the first kind and
    one of the second, of which a person holds one; the organization's: the others of the second kind. The two in the
    places the caller's sessions use (`SEED`) are another person's, so the caller's use of them is in `other`."""
    writer, reader, org = meter.scene.writer, meter.scene.reader, meter.desk.org
    half = RECORDS // 2
    own = [(_record(meter, writer, primary=index == 0), writer.id) for index in range(half - 1)]
    own.append((_second(meter, writer.id), writer.id))
    held = [(_second(meter, org, primary=index == 0, organization=True), org) for index in range(half - 2)]
    theirs = [(_record(meter, reader, primary=True, kind=kind), reader.id) for kind in ("claude_subscription", SECOND)]
    found = own + held
    for place, record in zip((RECORDS - 4, RECORDS - 2), theirs, strict=True):
        found.insert(place, record)
    assert len(found) == RECORDS
    return found


def _seed(meter: Meter, database: HubDatabase) -> None:
    writer, records = meter.scene.writer, _records(meter)
    params = {
        "last": slot_of(meter.hub.clock()),
        "slots": DAYS * 288,
        "sessions": SESSIONS,
        "people": PEOPLE,
        "org": meter.desk.org,
        "caller": writer.id,
        "access": list(tokens.ACCESS),
        "records": [record for record, _owner in records],
        "owners": [owner for _record_id, owner in records],
        "count": RECORDS,
    }
    with database.admin() as admin, admin.transaction():
        # the hub's start entered the marks of the empty tables: the past is summed as at the release's first start
        admin.execute("DELETE FROM hub.usage_day_fill")
        # as a restore: no lock per hour of the seed (`agent_hub.restoring`)
        admin.execute("SELECT set_config('agent_hub.restoring', 'on', true)")
        for statement in SEED:
            admin.execute(statement, params)
        owner = {"owner": meter.scene.reader.id, "org": meter.desk.org, "now": meter.hub.clock(), "shared": SHARED}
        for statement in SEED_SHARED:
            admin.execute(statement, owner)
        # a subscription is listed once its measurement has an outcome (ADR-1892 section 6d)
        all_measured(admin.execute)


def _sum(meter: Meter) -> float:
    """The job's steps until nothing is left; the longest, in ms."""
    longest = 0.0
    for source in usagedays.SOURCES:
        with transaction(meter.hub.pool) as connection:
            usagedays.enter(connection, source, meter.hub.clock())
        left: bool | None = True
        while left:
            begun = time.perf_counter()
            with transaction(meter.hub.pool) as connection:
                left = usagedays.step(connection, source, meter.hub.clock())
            longest = max(longest, (time.perf_counter() - begun) * 1000)
        assert meter.rows("SELECT folded_from = fill_to FROM hub.usage_day_fill WHERE source = %s", source.name) == [
            (True,)
        ]
    return longest


def _late(meter: Meter) -> float:
    """A late row of each source in ten summed slots; the longest write, in ms."""
    longest = 0.0
    for table, index in ((table, index) for table in ("token_usage", "subscription_usage") for index in range(10)):
        slot = slot_of(meter.hub.clock()) - timedelta(days=9 * index, hours=3)
        begun = time.perf_counter()
        with transaction(meter.hub.pool) as connection:
            connection.execute(LATE.format(table), {"slot": slot})
        longest = max(longest, (time.perf_counter() - begun) * 1000)
    for table in ("token_usage_late", "subscription_usage_late"):
        assert meter.rows(f"SELECT count(*) FROM hub.{table}") == [(10,)]
    return longest


def _paths(meter: Meter) -> tuple[str, str]:
    return f"/v1/orgs/{meter.desk.org}/usage/hours", "/v1/me/subscriptions/usage/hours"


def _ask(meter: Meter, path: str, span: timedelta, minute: str) -> dict[str, Any]:
    """One answer with its figures: the client of the tests follows the order."""
    # the clock of the test stands still, so the requests of a session per minute never refill
    meter.hub.app.state.hub.limiter._buckets["session"].clear()
    asked = {"since": format_time(meter.hub.clock() - span), "minute": minute}
    response = meter.scene.writer.browser.get(f"{path}?{urlencode(asked)}")
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    assert sum(item["tokens"] for item in answer["hours"]) > 0
    return answer


def _read(meter: Meter, *, whole: timedelta = SPANS[-1], further: tuple[timedelta, ...] = ()) -> None:
    """Every case once over `SPANS` and `further`; an answer over a span longer than `whole` says that it lacks
    hours."""
    for path in _paths(meter):
        for span in (*SPANS, *further):
            for minute in MINUTES:
                assert _ask(meter, path, span, minute)["prepared"] is (span <= whole)


def _fetch(meter: Meter, path: str, span: timedelta) -> bytes:
    """The answer with the figures, asked for with the pauses of the clients and not read here: the readers at once
    share the hub's process, and the web and the tool, which decode it, do not."""
    asked = {"since": format_time(meter.hub.clock() - span), "minute": "0"}
    for pause in (0.0, *subsummary.ORDER_PAUSES, *(subsummary.ORDER_PAUSES[-1:] * subsummary.ORDER_ASKS)):
        time.sleep(pause)
        meter.hub.app.state.hub.limiter._buckets["session"].clear()
        response = meter.scene.writer.browser.get(
            path, params=asked, extensions={"contract": False, "one_answer": True}
        )
        assert response.status_code == 200, response.text
        content: bytes = response.content
        if b'"order"' not in content:
            return content
        asked["order"] = response.json()["order"]["id"]
    raise AssertionError("the figures were not made in time")


def _read_at_once(meter: Meter) -> None:
    """`READERS` readers of one user, each with a span of its own (so no two share an order), over the longest spans."""
    for path in _paths(meter):
        spans = [SPANS[-1] - timedelta(hours=reader) for reader in range(READERS)]
        with ThreadPoolExecutor(READERS) as pool:
            answers = [json.loads(found) for found in pool.map(partial(_fetch, meter, path), spans)]
        assert [(answer["prepared"], len(answer["hours"])) for answer in answers] == [
            (True, len(answers[0]["hours"]) - reader) for reader in range(READERS)
        ]


def _old(meter: Meter, database: HubDatabase) -> None:
    """Use of the two days before the past the job summed, reported only now: 11,520 rows of each source, written at
    once as the seed is, on no connection of the hub, which writes them in its small pushes."""
    writer = meter.scene.writer
    record = meter.rows("SELECT id FROM hub.credential WHERE owner_id = %s ORDER BY id LIMIT 1", writer.id)[0][0]
    begins = slot_of(meter.hub.clock()) - timedelta(days=DAYS, hours=1)
    with database.admin() as admin, admin.transaction():
        for table, keys, values in (
            ("token_usage", "access, model_id", ("pool", "model")),
            ("subscription_usage", "credential_id, owner_id", (record, writer.id)),
        ):
            admin.execute(
                f"INSERT INTO hub.{table} (slot, session_id, org_id, user_id, {keys}, requests, input_tokens,"
                " output_tokens, cache_read_tokens, cache_write_tokens)"
                " SELECT %s::timestamptz - s * interval '5 minutes', gen_random_uuid(), %s, %s, %s, %s, 1, 1, 1, 1, 1"
                " FROM generate_series(0, 2 * 288 - 1) s, generate_series(1, 20) k",
                (begins, meter.desk.org, writer.id, *values),
            )


def _behind(meter: Meter, database: HubDatabase) -> None:
    """The job stood still for `BEHIND`, and `LATE_LEFT` late rows of another organization on the caller's subscriptions
    wait. The mark alone is moved, so only the time of these answers counts, not their figures."""
    with database.admin() as admin, admin.transaction():
        admin.execute("UPDATE hub.usage_day_fill SET folded_to = folded_to - %s", (BEHIND,))
        for table, key in (("token_usage", "access"), ("subscription_usage", "credential_id")):
            admin.execute(
                f"INSERT INTO hub.{table}_late (slot, org_id, user_id, {key}, tokens)"
                f" SELECT slot, gen_random_uuid(), gen_random_uuid(), {key}, 1 FROM hub.{table} WHERE slot < %s"
                " ORDER BY slot DESC LIMIT %s",
                (slot_of(meter.hub.clock()) - BEHIND, LATE_LEFT),
            )


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_bar_charts_stay_below_the_maximum_for_every_span(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def measured(word: str, read: Callable[[], None]) -> None:
        quiet(migrated_db, *TABLES)
        read()  # the warm-up, not measured
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        for _ in range(ROUNDS):
            read()
        print(f"\n{word}:")
        _report(figures)

    _seed(meter, migrated_db)
    measured("no hour summed", lambda: _read(meter, whole=timedelta(0)))
    step, late = _sum(meter), _late(meter)
    print(f"\nthe job's longest step {step:.1f} ms, the longest write of a summed slot {late:.1f} ms")
    measured("all summed, late rows", lambda: _read(meter))
    measured(f"{READERS} readers at once", lambda: _read_at_once(meter))
    _old(meter, migrated_db)
    measured("old use reported late", lambda: _read(meter, further=(LONGEST,)))
    _behind(meter, migrated_db)
    measured("a job far behind", lambda: _read(meter))
    assert max(step, late) <= BOUND_MS
    # what was measured: a line of each provider, on the own and the organization's subscriptions and on the others
    meter.hub.app.state.hub.limiter._buckets["session"].clear()  # as in `_read`
    asked = {"since": format_time(meter.hub.clock() - SPANS[-1])}
    found = meter.scene.writer.browser.get(f"/v1/me/subscriptions/usage/hours?{urlencode(asked)}").json()["lines"]
    assert [(line["category"], line["provider"]) for line in found if sum(line["tokens"]) > 0] == [
        (category, provider) for category in (hours.WORKSPACE, hours.OTHER) for provider in ("claude", "openai")
    ]


def _report(figures: timing.Timings) -> None:
    """Print the slowest request of both routes and the slowest statement of it and of its orders, and hold them to the
    bound."""
    snapshot = figures.snapshot()
    shapes = {(kept.owner, kept.shape.digest) for kept in snapshot.statements}
    assert (ORG_WORK, timing.shape_of(tokens.HOURS).digest) in shapes
    assert (ME_WORK, timing.shape_of(hours.HOURS).digest) in shapes
    # the fetch checked again what the answer shows, the caller's records and the released ones
    assert (ME_ROUTE, timing.shape_of(hours.STILL_SHOWN).digest) in shapes
    for route, work in ((ORG_ROUTE, ORG_WORK), (ME_ROUTE, ME_WORK)):
        hub = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == route)
        longest = max(
            (kept for kept in snapshot.statements if kept.owner in (route, work)),
            key=lambda statement: statement.largest,
        )
        print(f"{route}: slowest {hub * 1000:.1f} ms at the hub, statement {longest.largest * 1000:.1f} ms")
        assert hub * 1000 <= BOUND_MS, f"{route}: a request took {hub * 1000:.1f} ms at the hub"
        assert longest.largest * 1000 <= BOUND_MS, f"{route}: a statement over {BOUND_MS} ms: {longest}"
    assert snapshot.failures == 0
