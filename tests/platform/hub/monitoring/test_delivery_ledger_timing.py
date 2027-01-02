"""U-HUB-delivery-ledger-timing (ADR-1191, ADR-2032 S1a): `GET /v1/platform/github-mirror` and every statement of the
job `deliveryledger.compare` read by key, on a real PostgreSQL, and stay below the maximum on each call at the volume of
a webhook whose secret was wrong for GitHub's whole three days, beside 49 more hooks with open gaps of their own.

Every test run asserts the plans, on `1 / SHARE` of the volume below: those of the job in
`test_every_gap_statement_reads_only_the_hook_s_own_rows`, those of the route in `test_delivery_ledger.py`, because
`scripts/measure_response_time.py` measures a route by any test of this file that calls it. A measuring run of the
response times (`timing`, ADR-3753) asserts them again at the whole volume and times each call there.

The volume: 200 000 stored deliveries (`hub.github_delivery_raw`, more than a day at the measured peak of 6 417 an
hour); 50 compared hooks; on the measured hook 250 000 open `signature` gaps (three days of refused deliveries at about
one a second), 2 000 open `failed` gaps whose deliveries are stored and 2 000 open `unstored` gaps; on each of the 49
other hooks 2 000 open
`failed` gaps (98 000 open gaps a statement that read every hook's open gaps would meet); and 500 000 closed gaps of
every hook. Since S1c every `failed` gap is due for its redelivery, every `signature` gap has an attempt to be made due
(its worst case: all 250 000 still to arm), 17 280 more `signature` gaps were asked after the newest accepted delivery
and wait for the next one (`PARKED`, newer than the others, so an arm passes over them first - the case `armed_through`
keeps to once per accepted delivery), the `unstored` gaps are due only in an hour, and 500 000 redeliveries are recorded
(`hub.gh_redelivery`); the newest `GONE` `failed` gaps of each of the 49 other hooks were asked and wait for their
answer (`ask_pending`), so each measured call that answers `gone` closes one; every statement of `askstore` is measured
beside the others.
The measured hook also holds asks of its own that no earlier measured statement closes
(`ASKS_SEED`): each measured `recover_pending` records a full batch of pending asks, each `take`
counts the ask of an open gap and each `answered` records the answer to one of those asks; the
test asserts after the measurement that each of them changed its rows.
The route's test adds the mirror's volume of ADR-2032 S3a (`tests/platform/hub/ghmirror/test_timing.py`:
a year of counts, 300 000 reasons of which 30 000 open, 1 000 000 differing results of the comparison and their running
totals), since the route reads the mirror's figures while the switch `github_mirror` is on - from the running totals,
never by counting those rows -, and asserts the plan of each of its statements.
Each route call is measured as ADR-1191 section 2 says, by the timer around the hub app's whole stack (`Timer` of the
auto-fix timing test); each statement by the wall clock around it, in its own transaction, as the job runs it.
Every one of the `CALLS` measured calls stays below the maximum; the 99th percentile and the median are printed as an
aid for reports. Before the measurement each gap statement's plan is asserted (`_gap_plans`): every scan of
`hub.gh_delivery_gap` is an index scan of the named index with a condition on `hook` (or on the primary key `id` of a
row found so), never a sequential scan, so its cost does not grow with the other hooks' gaps; `close_stored` reads
`hub.github_delivery_raw` by a range of its primary key.
"""

from __future__ import annotations

import gc
import itertools
import re
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.deliveryledger import askstore, ledger, listing, redelivery, signing, store
from agent_hub.ghmirror import figures as mirror_figures
from agent_hub.ghmirror import totals
from agent_hub.http import limits
from agent_hub.webhooks import store as webhooks
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.ghmirror import test_timing as mirror_timing
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.quiet import quiet

HOOK = "app:6080269"
RAW, SIGNATURE, FAILED, CLOSED, HOOKS = 200_000, 250_000, 2_000, 500_000, 50
SHARE = 20
"""The tests of the plans seed `1 / SHARE` of the volume: enough rows that PostgreSQL chooses the plans of the whole one
(it does so at a fiftieth as well, while at a two-hundredth it reads the small tables whole)."""
SEED = """
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers, body, size,
  digest, received_at)
SELECT g, 'raw-' || g, %(hook_id)s, 'push', NULL, 'dfx-org', 'dfx-org/agent', '{}'::jsonb, '{"a":1}'::bytea, 7,
  sha256(g::text::bytea), %(now)s - make_interval(secs => %(raw)s - g) FROM generate_series(1, %(raw)s) g;
INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_through, compared_at, open_failed,
  open_signature)
SELECT 'app:' || g, 'app', %(now)s, %(now)s, %(now)s, %(now)s, %(failed)s, 0 FROM generate_series(1, %(hooks)s - 1) g;
INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_through, compared_at, open_failed,
  open_signature, open_unstored)
VALUES (%(measured)s, 'app', %(now)s, %(now)s, %(now)s, %(now)s, %(failed)s, %(signature)s, %(failed)s);
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,
  closed_at, closed_by)
SELECT 'app:' || (g %% %(hooks)s), 'closed-' || g, 'push', 502, 'failed', %(now)s - interval '10 days',
  %(now)s - interval '10 days', %(now)s - interval '9 days', 'expired'
  FROM generate_series(1, %(closed)s) g;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,
  attempt_id, ask_at, asks, asked_at, ask_pending)
SELECT 'app:' || h, 'raw-' || (%(raw)s - g), 'push', 0, 'failed',
  %(now)s - make_interval(secs => g), %(now)s - make_interval(secs => g), g, %(now)s - make_interval(secs => g),
  (g <= %(gone)s)::int, CASE WHEN g <= %(gone)s THEN %(now)s::timestamptz END, g <= %(gone)s
  FROM generate_series(1, %(hooks)s - 1) h, generate_series(1, %(failed)s) g;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,
  attempt_id)
SELECT %(measured)s, 'sig-' || g, 'push', 401, 'signature',
  %(now)s - interval '4 days' + make_interval(secs => g), %(now)s - interval '4 days' + make_interval(secs => g),
  1000000 + g
  FROM generate_series(1, %(signature)s) g;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,
  attempt_id, ask_at)
SELECT %(measured)s, 'raw-' || (%(raw)s - g), 'push', 0, 'failed', %(now)s - make_interval(secs => g),
  %(now)s - make_interval(secs => g), g, %(now)s - make_interval(secs => g)
  FROM generate_series(1, %(failed)s) g;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,
  attempt_id, ask_at, asks, asked_at)
SELECT %(measured)s, 'unstored-' || g, 'push', 202, 'unstored',
  %(now)s - interval '4 days' + make_interval(secs => g), %(now)s - interval '4 days' + make_interval(secs => g),
  2000000 + g, %(now)s + interval '1 hour', 1, %(now)s
  FROM generate_series(1, %(failed)s) g;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,
  attempt_id, asks, asked_at)
SELECT %(measured)s, 'parked-' || g, 'push', 401, 'signature',
  %(now)s - interval '1 hour' - make_interval(secs => g), %(now)s - interval '1 hour' - make_interval(secs => g),
  3000000 + g, 1, %(now)s
  FROM generate_series(1, %(parked)s) g;
INSERT INTO hub.gh_redelivery (hook, delivery_id, attempt_id, asked_at, http_status, outcome)
SELECT 'app:' || (g %% %(hooks)s), 'closed-' || g, g, %(now)s - interval '9 days', 202, 'asked'
  FROM generate_series(1, %(asked)s) g;
INSERT INTO hub.gh_redelivery_budget (identity, hour_start, this_hour, last_hour, updated_at)
SELECT 'app:' || g, %(now)s, 0, 0, %(now)s FROM generate_series(1, %(hooks)s) g
"""
SEEDED = (
    "hub.github_delivery_raw",
    "hub.gh_hook_health",
    "hub.gh_delivery_gap",
    "hub.gh_redelivery",
    "hub.gh_redelivery_budget",
)
ASKED = 500_000
"""Redeliveries recorded before (S1c): the record is appended to only, so its size bounds no statement."""
PARKED = 72 * 240
"""`signature` gaps of the measured hook asked after the newest accepted delivery and parked (S1c): three days of the
App's hour bound (`redelivery.PER_HOUR`), the most a second wrong secret parks; they are newer than every other
`signature` gap, so an arm with an older accepted delivery passes over all of them first."""
GONE = -(-(WARM + CALLS) // (HOOKS - 1))
"""`failed` gaps of each of the 49 other hooks seeded asked and waiting for their answer (`ask_pending`, S1c), the
newest ones: every call of the measured `answered gone` closes one of them, none twice (`ANSWER_GAP` changes only a
pending gap)."""
ROUNDS = WARM + CALLS
"""Calls of each measured statement (`_measure`)."""
RECOVERED = ROUNDS * store.BATCH
"""Asks of the measured hook seeded pending (`pend-`, `ASKS_SEED`): every call of the measured
`recover_pending` records a full batch of them `unrecorded`, none twice."""
ASKS_SEED = (
    "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
    " attempt_id, ask_at, asks, asked_at, ask_pending)"
    " SELECT %(measured)s, 'pend-' || g, 'push', 0, 'failed', %(before)s, %(before)s,"
    " 4000000 + g, %(now)s + interval '2 minutes', 1, %(before)s, true"
    " FROM generate_series(1, %(recovered)s) g",
    "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
    " attempt_id, ask_at, asks)"
    " SELECT %(measured)s, 'take-' || g, 'push', 0, 'failed', %(before)s, %(before)s, 5000000 + g, %(before)s, 0"
    " FROM generate_series(1, %(rounds)s) g",
    "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
    " attempt_id, ask_at, asks, asked_at)"
    " SELECT %(measured)s, 'content-' || g, 'push', 0, 'failed', %(before)s, %(before)s, 6000000 + g, %(before)s,"
    f" {askstore.MAX_ASKS}, %(before)s FROM generate_series(1, %(rounds)s) g",
    "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
    " attempt_id, asks, asked_at)"
    " SELECT %(measured)s, 'spent-' || g, 'push', 0, 'failed', %(before)s - interval '1 hour', %(before)s, 7000000 + g,"
    f" {askstore.MAX_ASKS}, %(before)s FROM generate_series(1, %(spent)s) g",
    "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
    " attempt_id) SELECT %(measured)s, 'refused-' || g, 'push', 502, 'failed', %(before)s, %(before)s, 8000000 + g"
    " FROM generate_series(1, %(refused)s) g",
)
"""The measured hook's asks of `test_every_statement_of_the_job_stays_below_the_maximum` (L5 of
Review 2): `RECOVERED` pending ones (`pend-`) and `ROUNDS` open due ones (`take-`), each `take`
call counting one and each `answered` call recording its answer; `ROUNDS` whose content is due (`content-`), each read
counted and closed once; `redelivery.SPENT_ROWS` with spent asks that are due for nothing (`spent-`), a batch of them
made due by a call while one is left; and a page of open ones for every call that meets their refusal (`refused-`).
Sent and listed two days before, so no statement measured before them closes one: neither `close_stored` (no stored
delivery has their IDs), `close_for_import` (the last day) nor `close_expired` (three days)."""


def _seed(watch: Watch, owner: psycopg.Connection[Any], share: int = 1) -> None:
    """`1 / share` of the volume of the module docstring; every hook is there, whatever the share."""
    now = watch.hub.clock()
    values = {
        "hook_id": uuid.uuid4(),
        "now": now,
        "raw": RAW // share,
        "hooks": HOOKS,
        "measured": HOOK,
        "failed": FAILED // share,
        "signature": SIGNATURE // share,
        "closed": CLOSED // share,
        "asked": ASKED // share,
        "parked": PARKED // share,
        "gone": GONE,
    }
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values)


def _seed_asks(owner: psycopg.Connection[Any], now: datetime) -> None:
    """The measured hook's own asks (`ASKS_SEED`) of `test_every_statement_of_the_job_stays_below_the_maximum`."""
    seeded = {
        "measured": HOOK,
        "now": now,
        "before": now - timedelta(days=2),
        "recovered": RECOVERED,
        "rounds": ROUNDS,
        "spent": redelivery.SPENT_ROWS,
        "refused": ROUNDS * listing.PER_PAGE,
    }
    for statement in ASKS_SEED:
        owner.execute(statement, seeded)


def _assert_asks_changed(pool: Any) -> None:
    """After the measurement of `test_every_statement_of_the_job_stays_below_the_maximum`: every measured `take` counted
    its ask, every measured `answered` recorded it and every measured `recover_pending` recorded a full batch."""
    with pool.connection() as connection:
        [[unanswered]] = connection.execute(
            "SELECT count(*) FROM hub.gh_delivery_gap WHERE hook = %s AND delivery_id LIKE 'take-%%'"
            " AND (asks <> 1 OR ask_pending OR closed_at IS NOT NULL)",
            (HOOK,),
        ).fetchall()
        [[still_pending]] = connection.execute(
            "SELECT count(*) FROM hub.gh_delivery_gap WHERE hook = %s AND ask_pending", (HOOK,)
        ).fetchall()
        [[unrecorded]] = connection.execute(
            "SELECT count(*) FROM hub.gh_redelivery WHERE hook = %s AND outcome = 'unrecorded'", (HOOK,)
        ).fetchall()
        [[this_hour]] = connection.execute(
            "SELECT this_hour FROM hub.gh_redelivery_budget WHERE identity = %s", (HOOK,)
        ).fetchall()
    assert unanswered == 0  # every measured take counted its ask and every measured answer recorded it
    assert still_pending == 0
    assert unrecorded == RECOVERED  # every measured recover_pending recorded a full batch
    assert this_hour == 2 * ROUNDS  # the asks and the reads of a content count in the same hour


def _attempts(start: int) -> list[tuple[listing.Attempt, str]]:
    """One page of new failed attempts (`open_gaps`)."""
    return [
        (
            listing.Attempt(10_000_000 + start + n, f"new-{start}-{n}", _NOW[0], False, 502, "push", None, 1, 2),
            "failed",
        )
        for n in range(listing.PER_PAGE)
    ]


_NOW: list[Any] = [None]

HELD_FROM = 900_000
"""GitHub's ID of the first of the `listing.PER_PAGE` repositories the mirror holds (`_seed_held`)."""
HELD = (
    "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
    " fact_digest, seq, as_of, written_at, source) SELECT %(from)s + g, 'dfx-org', 70, 'dfx-org', 'dfx-org/held-' || g,"
    " false, false, false, 'main', sha256('r'), g + 1, now(), now(), 'delivery' FROM generate_series(0, %(n)s - 1) g"
)


def _seed_held(owner: psycopg.Connection[Any]) -> None:
    """The repositories the refusals of `_refusals` name, as the mirror holds them."""
    owner.execute(HELD, {"from": HELD_FROM, "n": listing.PER_PAGE})
    owner.execute("ANALYZE hub.gh_repo")


def _refusals(start: int, at: Any) -> list[tuple[listing.Attempt, str]]:
    """One page of attempts GitHub lists as refused for their owner the first time a walk sees them, each a check run
    of another repository the mirror holds: every one asks the mirror for its repository and closes as a loss."""
    first, rest = 20_000_000 + start, (at, False, 403, "check_run", "completed", 1)
    return [
        (listing.Attempt(first + n, f"refused-{start}-{n}", *rest, HELD_FROM + n), "owner")
        for n in range(listing.PER_PAGE)
    ]


class _Asked:
    """A connection that keeps a statement and its parameters instead of running it."""

    asked: tuple[str, Any]

    def execute(self, sql: str, params: Any) -> _Asked:
        self.asked = (sql, params)
        return self

    def fetchall(self) -> list[Any]:
        return []


def _measure(statements: dict[str, Callable[[], Any]]) -> dict[str, list[float]]:
    measured: dict[str, list[float]] = {}
    for name, statement in statements.items():
        for _ in range(WARM):
            statement()
        gc.collect()
        found = []
        for _ in range(CALLS):
            start = time.perf_counter()
            statement()
            found.append(time.perf_counter() - start)
        measured[name] = found
    return measured


def _report(measured: dict[str, list[float]]) -> None:
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in durations if v >= BOUND_SECONDS] for name, durations in measured.items()}
    assert not any(over.values()), {name: found for name, found in over.items() if found}


def _seed_a_share(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """`1 / SHARE` of the volume with its statistics, for a test of the plans."""
    _seed(watch, owner, SHARE)
    owner.execute("ANALYZE " + ", ".join(SEEDED))


def _route_plans(connection: Any) -> None:
    """The plan of every statement of the route but `NEWEST_GAPS` (asserted by `_gap_plans`), printed and asserted: the
    hooks' rows (`HEALTH`, one row per compared hook, at most `store.MAX_HOOKS`, which the planner may read whole), the
    newest stored delivery by the primary key, and the mirror's figures (ADR-2032 S3a): its position in `gh_position`
    (three rows, never more, which the planner reads whole once it has their statistics) and by the key of the stored
    deliveries, and the running totals of `hub.gh_total` (at most `totals.ROWS_MAX` rows, which the planner may read
    whole) - no row of `hub.gh_count`, `hub.gh_compare` or `hub.gh_sync_reason`, whatever they hold."""
    plans = {
        "store.HEALTH": mirror_timing._plan(connection, store.HEALTH, (store.MAX_HOOKS,)),
        "store.NEWEST_DELIVERY": mirror_timing._plan(connection, store.NEWEST_DELIVERY, ()),
        "figures.POSITION": mirror_timing._plan(connection, mirror_figures.POSITION, ()),
        "figures.TOTALS": mirror_timing._plan(connection, mirror_figures.TOTALS, ()),
        "askstore.BUDGETS": mirror_timing._plan(connection, askstore.BUDGETS, (store.MAX_HOOKS,)),
    }
    for name, plan in plans.items():
        print("plan", name, plan)
    assert "Limit" in plans["askstore.BUDGETS"]  # one row per identity, at most `store.MAX_HOOKS` (S1c)
    assert re.findall(r" on (\w+)", plans["askstore.BUDGETS"]) == ["gh_redelivery_budget"]
    assert set(mirror_figures.STATEMENTS) == {mirror_figures.POSITION, mirror_figures.TOTALS}
    assert "gh_hook_health" in plans["store.HEALTH"]
    assert "Limit" in plans["store.HEALTH"]
    newest = _scans(connection, store.NEWEST_DELIVERY, (), "github_delivery_raw")
    assert [(kind, found) for kind, found, _ in newest] == [("Index Scan", "github_delivery_raw_pkey")], newest
    assert "Limit" in plans["store.NEWEST_DELIVERY"]  # the key's last row alone, so the scan has no condition
    assert "Sort" not in plans["store.NEWEST_DELIVERY"]
    assert set(re.findall(r" on (\w+)", plans["figures.POSITION"])) == {"gh_position", "github_delivery_raw"}
    raw = _scans(connection, mirror_figures.POSITION, (), "github_delivery_raw")
    assert len(raw) == 2, raw  # the newest stored delivery and the first one behind the position
    assert all("Index" in kind and found == "github_delivery_raw_pkey" for kind, found, _ in raw), raw
    # the first one behind the position enters the key there; the newest one has at most `seq IS NOT NULL`
    assert [cond for _, _, cond in raw if "p.seq" in cond] == ["(seq > p.seq)"], raw
    assert connection.execute("SELECT count(*) FROM hub.gh_position").fetchall() == [(3,)]
    mirror_timing._uses(connection, mirror_figures.TOTALS, ())
    assert re.findall(r" on (\w+)", plans["figures.TOTALS"]) == ["gh_total"]
    assert mirror_timing._bounded_rows(connection) <= totals.ROWS_MAX


@pytest.mark.timing
def test_the_operator_route_stays_below_the_maximum(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the switch `github_mirror` on (the test hub's state) the route also reads the mirror's figures at the volume
    of the mirror's own timing test (`tests/platform/hub/ghmirror/test_timing.py`), beside the ledger's volume."""
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limit of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    _seed(watch, owner)
    mirror_timing._seed(owner, raw=False)
    quiet(migrated_db, *SEEDED, *mirror_timing.SEEDED)
    with watch.hub.app.state.hub.pool.connection() as connection:
        _route_plans(connection)
    browser = admin(watch).browser
    body = ok(browser.get("/v1/platform/github-mirror"))
    assert len(body["hooks"]) == HOOKS
    assert len(body["gaps"]) == store.MAX_GAPS
    assert body["truncated"]
    mirror = body["mirror"]
    assert mirror["behind"] == RAW - (mirror_timing.RAW - 100)
    assert (len(mirror["deliveries"]), mirror["deliveries_truncated"]) == (80, False)
    assert sum(item["count"] for item in mirror["differences"]) == (
        mirror_timing.PULLS + mirror_timing.REVIEWS_COMPARED
    )
    assert sum(item["count"] for item in mirror["reasons"]) == mirror_timing.REASONS // mirror_timing.REASONS_EVERY
    timer = Timer(watch.hub.app.middleware_stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", timer)

    def call() -> None:
        before = len(timer.seen)
        ok(browser.get("/v1/platform/github-mirror"))
        assert len(timer.seen) == before + 1

    for _ in range(WARM):
        call()
    gc.collect()
    start = len(timer.seen)
    for _ in range(CALLS):
        call()
    _report({"GET /v1/platform/github-mirror": timer.seen[start:]})


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _scans(connection: Any, sql: str, params: Any, table: str = "gh_delivery_gap") -> list[tuple[str, str, str]]:
    """`(node type, index, condition)` of every scan of `hub.<table>` in the plan of `sql`."""
    [[found]] = connection.execute("EXPLAIN (FORMAT JSON) " + sql, params).fetchall()
    scans = []
    for node in _nodes(found[0]["Plan"]):
        if node.get("Relation Name") != table or node["Node Type"] == "ModifyTable":
            continue
        if node["Node Type"] == "Bitmap Heap Scan":  # the index is named by its bitmap index scans
            scans += [
                (child["Node Type"], child.get("Index Name", ""), child.get("Index Cond", ""))
                for child in _nodes(node)
                if child["Node Type"] == "Bitmap Index Scan"
            ]
        else:
            scans.append((node["Node Type"], node.get("Index Name", ""), node.get("Index Cond", "")))
    return scans


def _plans(now: Any, share: int) -> dict[str, tuple[Any, ...]]:
    """Each gap statement of `store` with parameters of the measurement at `1 / share` of the volume and the index
    its rows are found by (each of them, where the database may choose between two that both hold only rows of the
    hook)."""
    newest = f"raw-{RAW // share - 1}"
    window = now - timedelta(seconds=ledger.WINDOW_SECONDS)
    after = {"after": (RAW - FAILED) // share, "n": store.STORED_BATCH, "hook": HOOK, "settled": now, "now": now}
    return {
        "CLOSE_STORED": (store.CLOSE_STORED, after, "gh_delivery_gap_hook_delivery_id_key"),
        "CLOSE_EXPIRED failed": (
            store.CLOSE_EXPIRED,
            {"hook": HOOK, "reason": "failed", "window": window, "now": now, "n": store.BATCH},
            "gh_delivery_gap_failed",
        ),
        "CLOSE_EXPIRED signature": (
            store.CLOSE_EXPIRED,
            {"hook": HOOK, "reason": "signature", "window": window, "now": now, "n": store.BATCH},
            "gh_delivery_gap_signature",
        ),
        "CLOSE_EXPIRED unstored": (
            store.CLOSE_EXPIRED,
            {"hook": HOOK, "reason": "unstored", "window": window, "now": now, "n": store.BATCH},
            "gh_delivery_gap_unstored",
        ),
        "CLOSE_FOR_IMPORT": (
            store.CLOSE_FOR_IMPORT,
            {"hook": HOOK, "since": now - timedelta(days=1), "until": now, "now": now, "n": store.BATCH},
            "gh_delivery_gap_listed",
        ),
        "CLOSE_SIGNATURE_FOR_IMPORT": (
            store.CLOSE_SIGNATURE_FOR_IMPORT,
            {"hook": HOOK, "before": now, "now": now, "n": store.BATCH},
            "gh_delivery_gap_signature",
        ),
        "ARM_SIGNATURE": (
            askstore.ARM_SIGNATURE,
            {"hook": HOOK, "accepted": now, "now": now, "n": store.BATCH, "waits": list(redelivery.WAITS)},
            "gh_delivery_gap_to_arm",
        ),
        "SETTLE_LISTED": (
            store.SETTLE_LISTED,
            {
                "hook": HOOK,
                "now": now,
                "ids": [f"sig-{n}" for n in range(1, listing.PER_PAGE + 1)],
                "reasons": ["owner"] * listing.PER_PAGE,
                "attempts": list(range(1, listing.PER_PAGE + 1)),
                "ats": [now] * listing.PER_PAGE,
            },
            KEY,
        ),
        **{
            f"ARM_SPENT {reason}": (
                askstore.ARM_SPENT,
                {
                    "hook": HOOK,
                    "reason": reason,
                    "now": now,
                    "wait": redelivery.CONTENT_SECONDS,
                    "most": redelivery.SPENT_ROWS,
                    "n": store.BATCH,
                },
                f"gh_delivery_gap_{reason}",
            )
            for reason in store.OPEN_REASONS
        },
        "TAKE_CONTENT": (askstore.TAKE_CONTENT, {"hook": HOOK, "delivery": newest, "next": now}, KEY),
        "CLOSE_CONTENT": (
            askstore.CLOSE_CONTENT,
            {"hook": HOOK, "delivery": newest, "reason": "owner", "by": "settled", "now": now},
            KEY,
        ),
        "DUE": (askstore.DUE, {"hook": HOOK, "now": now, "n": 1, "contents": True}, "gh_delivery_gap_due"),
        "DUE without contents": (
            askstore.DUE,
            {"hook": HOOK, "now": now, "n": 1, "contents": False},
            "gh_delivery_gap_due",
        ),
        "TAKE_GAP": (askstore.TAKE_GAP, {"hook": HOOK, "delivery": newest, "now": now, "next": now}, KEY),
        "ANSWER_GAP": (askstore.ANSWER_GAP, _answer(newest, now), "gh_delivery_gap_pending", KEY),
        "RECOVER_PENDING": (askstore.RECOVER_PENDING, {"hook": HOOK, "n": store.BATCH}, "gh_delivery_gap_pending"),
    }


KEY = "gh_delivery_gap_hook_delivery_id_key"
"""The unique `(hook, delivery_id)`: at most the one row of a delivery. `ANSWER_GAP` reads it or the hook's pending asks
(`gh_delivery_gap_pending`, the asks of one hook whose answer is not recorded: one while a pass waits for GitHub's
answer), as the statistics of the moment say."""


def _answer(delivery: str, now: Any, *, outcome: str = "asked", hook: str = HOOK) -> dict[str, Any]:
    """The parameters of `askstore.ANSWER_GAP` for one answer."""
    return {
        "hook": hook,
        "delivery": delivery,
        "back": False,
        "prev": None,
        "resume": now,
        "gone": outcome == "gone",
        "now": now,
    }


def _gap_plans(connection: Any, now: Any, share: int = 1) -> None:
    """No statement of a pass reads the open gaps of every hook (module docstring), nor does the route's list."""
    plans = _plans(now, share)
    for name, (sql, params, *indexes) in plans.items():
        scans = _scans(connection, sql, params)
        assert scans, name
        assert all(kind in ("Index Scan", "Index Only Scan", "Bitmap Index Scan") for kind, _, _ in scans), (
            name,
            scans,
        )
        assert any(found in indexes and "hook" in cond for _, found, cond in scans), (name, scans)
        others = [(found, cond) for _, found, cond in scans if found not in indexes]
        assert all(found == "gh_delivery_gap_pkey" and "id" in cond for found, cond in others), (name, scans)
    _, stored_params, _ = plans["CLOSE_STORED"]
    raw = _scans(connection, store.CLOSE_STORED, stored_params, "github_delivery_raw")
    assert [(kind, found) for kind, found, _ in raw] == [("Index Scan", "github_delivery_raw_pkey")], raw
    # it enters the key at the hook's cursor, the value bound as `after` (a small one is shown with quotes and its type)
    assert re.fullmatch(rf"\(seq > '?{stored_params['after']}'?(::\w+)?\)", raw[0][2]), raw
    # a listed page's IDs alone, as many of them as the share of the volume: of a small table many IDs read it whole
    page = [f"raw-{n}" for n in range(1, listing.PER_PAGE // share + 1)]
    held = _scans(connection, store.STORED_OF, (page,), "github_delivery_raw")
    assert [found for _, found, _ in held] == ["github_delivery_raw_delivery_id_key"], held
    assert all("Index" in kind and "delivery_id" in cond for kind, _, cond in held), held
    settled = _scans(connection, store.SETTLE_LISTED, plans["SETTLE_LISTED"][1], "github_delivery_raw")
    assert all("Index" in kind for kind, _, _ in settled), settled
    newest = _scans(connection, store.NEWEST_GAPS, {"hooks": store.MAX_HOOKS, "n": store.MAX_GAPS + 1})
    assert sorted(found for _, found, _ in newest) == [
        "gh_delivery_gap_failed",
        "gh_delivery_gap_signature",
        "gh_delivery_gap_unstored",
    ]
    assert all("Index" in kind and "hook" in cond for kind, _, cond in newest), newest  # the route's gaps
    first = _Asked()
    store.open_gaps(first, HOOK, _refusals(0, now), now)
    assert _scans(connection, *first.asked) == []  # a page of refusals first seen opens its gaps and reads none
    repos = _scans(connection, *first.asked, "gh_repo")  # the repositories the mirror holds, as few as GitHub has
    assert repos, first.asked
    # either index that starts with GitHub's ID finds the one repository; the planner may read the small table whole
    assert {found for kind, found, _ in repos if "Index" in kind} <= {"gh_repo_pkey", "gh_repo_newest"}, repos


def test_every_gap_statement_reads_only_the_hook_s_own_rows(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    _seed_a_share(watch, owner)
    with watch.hub.app.state.hub.pool.connection() as connection:
        _gap_plans(connection, watch.hub.clock(), SHARE)


def _reserve(now: Any) -> dict[str, Callable[[Any], Any]]:
    """The statements that close a gap by a listed refusal or by the read of its delivery's content."""
    read, closed_by, met = itertools.count(1), itertools.count(1), itertools.count(0)
    put_off = askstore.Due("content-1", 6_000_001, askstore.MAX_ASKS, now, "failed")
    ends = [now - timedelta(minutes=n) for n in range(signing.MAX_RUNS, 0, -1)]
    runs = [signing.Run(uuid.uuid4(), at, at + timedelta(seconds=30)) for at in ends]

    def took_content(connection: Any) -> None:
        """The read of the next `content-` gap, counted with the identity's hour."""
        n = next(read)
        gap = askstore.Due(f"content-{n}", 6_000_000 + n, askstore.MAX_ASKS, now, "failed")
        assert askstore.take_content(
            connection,
            HOOK,
            gap,
            identity=HOOK,
            bound=10**9,
            next_at=now + timedelta(seconds=redelivery.CONTENT_AGAIN_SECONDS),
            hour=redelivery.hour_of(now),
            rest=redelivery.rest_of(now),
            now=now,
        )

    def closed_content(connection: Any) -> None:
        delivery = f"content-{next(closed_by)}"
        assert askstore.close_content(connection, HOOK, delivery, by="settled", reason="owner", now=now) == ["failed"]

    def refused(connection: Any) -> None:
        """A page of listed attempts that all show the refusal of a delivery with an open gap."""
        first = next(met) * listing.PER_PAGE
        page = [
            listing.Attempt(9_000_000 + n, f"refused-{n}", now, True, 403, "push", None, 1, 2)
            for n in range(first + 1, first + listing.PER_PAGE + 1)
        ]
        assert len(store.settle_listed(connection, HOOK, page, now)) == listing.PER_PAGE

    return {
        "settle_listed (SETTLE_LISTED, 100 refusals)": refused,
        "arm_spent (ARM_SPENT of each reason)": lambda c: askstore.arm_spent(
            c, HOOK, now, wait=redelivery.CONTENT_SECONDS, most=redelivery.SPENT_ROWS
        ),
        "due without contents (DUE)": lambda c: askstore.due(c, HOOK, now, 1, contents=False),
        "set_signing (SET_SIGNING, 50 runs)": lambda c: store.set_signing(c, HOOK, runs, now),
        "signing_of (SIGNING, 50 runs)": lambda c: store.signing_of(c, HOOK) == runs or pytest.fail("other runs"),
        "content_later (TAKE_CONTENT)": lambda c: askstore.content_later(c, HOOK, put_off, now),
        "take_content (TAKE_CONTENT, BUDGET_ROW, TAKE_BUDGET)": took_content,
        "close_content (CLOSE_CONTENT)": closed_content,
        "active_hook (ACTIVE_HOOK)": lambda c: webhooks.active_hook(c, uuid.uuid4(), now),
        "repositories (REPOSITORIES)": lambda c: askstore.repositories(c, 7),
        "ours (OURS)": lambda c: askstore.ours(c, 7),
        "note_hold": lambda c: askstore.note_hold(c, HOOK, None, now),
    }


@pytest.mark.timing
def test_every_statement_of_the_job_stays_below_the_maximum(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(watch, owner)
    pool, now = watch.hub.app.state.hub.pool, watch.hub.clock()
    _seed_asks(owner, now)
    _seed_held(owner)
    quiet(migrated_db, *SEEDED)
    with pool.connection() as connection:
        _gap_plans(connection, now)
    _NOW[0] = now
    window = now - timedelta(seconds=ledger.WINDOW_SECONDS)
    pages = iter(range(0, 10_000_000, listing.PER_PAGE))
    refused = iter(range(0, 10_000_000, listing.PER_PAGE))
    cursors = itertools.cycle(range(RAW - FAILED, RAW, store.STORED_BATCH))
    listed = [f"raw-{RAW - n}" for n in range(listing.PER_PAGE // 2)] + [f"none-{n}" for n in range(50)]
    holder = uuid.uuid4()
    hooks = frozenset({HOOK, *(f"app:{n}" for n in range(1, HOOKS))})
    asked, taken = itertools.count(1), itertools.count(1)
    pending = iter([(hook, n) for n in range(1, GONE + 1) for hook in range(1, HOOKS)])

    def run(work: Callable[[Any], Any]) -> Callable[[], Any]:
        def call() -> Any:
            with pool.connection() as connection, connection.transaction():
                return work(connection)

        return call

    def answered_gone(connection: Any) -> None:
        """One of the `GONE` waiting gaps of another hook, closed `expired`: the closing form of `ANSWER_GAP`."""
        hook, n = next(pending)
        closed = askstore.answered(
            connection,
            f"app:{hook}",
            askstore.Due(f"raw-{RAW - n}", n, 1, now, "failed"),
            outcome="gone",
            status=404,
            sent_at=now,
            back=False,
            resume=now,
            hold=None,
            note_hook=False,
            log=True,
            now=now,
        )
        assert closed == ["failed"]

    def recovered(connection: Any) -> None:
        """A full batch of the measured hook's `RECOVERED` pending asks, recorded `unrecorded`."""
        assert askstore.recover_pending(connection, HOOK) == store.BATCH

    def took(connection: Any) -> None:
        """The ask of the next `take-` gap, counted with the identity's hour."""
        n = next(taken)
        gap = askstore.Due(f"take-{n}", 5_000_000 + n, 0, None, "failed")
        assert askstore.take(
            connection,
            HOOK,
            gap,
            identity=HOOK,
            bound=10**9,
            next_at=now + timedelta(seconds=redelivery.WAITS[0]),
            hour=redelivery.hour_of(now),
            rest=redelivery.rest_of(now),
            now=now,
        )

    def answer(connection: Any) -> None:
        """GitHub's `202` to the ask `took` counted for the same `take-` gap, which clears its pending mark."""
        n = next(asked)
        askstore.answered(
            connection,
            HOOK,
            askstore.Due(f"take-{n}", 5_000_000 + n, 1, now, "failed"),
            outcome="asked",
            status=202,
            sent_at=now,
            back=False,
            resume=now,
            hold=None,
            note_hook=True,
            log=True,
            now=now,
        )

    def claim_hold_release(connection: Any) -> None:
        until = now + timedelta(seconds=ledger.LEASE_SECONDS)
        assert store.claim(connection, HOOK, "app", holder=holder, until=until, now=now) is not None
        assert store.hold(connection, HOOK, holder, now)
        store.release(connection, HOOK, holder, now)

    statements: dict[str, Callable[[], Any]] = {
        "claim, hold and release (CLAIM, HOLD)": run(claim_hold_release),
        "stored_of (100 listed IDs)": run(lambda c: store.stored_of(c, listed)),
        "open_gaps (one page of 100)": run(lambda c: store.open_gaps(c, HOOK, _attempts(next(pages)), now)),
        "open_gaps (one page of 100 refusals first seen, of repositories the mirror holds)": run(
            lambda c: store.open_gaps(c, HOOK, _refusals(next(refused), now), now)
        ),
        "close_stored (CLOSE_STORED, 200 stored deliveries)": run(
            lambda c: store.close_stored(c, HOOK, after=next(cursors), settled=now, now=now)
        ),
        "set_stored": run(lambda c: store.set_stored(c, HOOK, RAW, now)),
        "close_for_import (CLOSE_FOR_IMPORT)": run(
            lambda c: store.close_for_import(c, HOOK, now - timedelta(days=1), now, now)
        ),
        "close_signature_for_import (CLOSE_SIGNATURE_FOR_IMPORT)": run(
            lambda c: store.close_signature_for_import(c, HOOK, now, now)
        ),
        "close_expired signature (CLOSE_EXPIRED)": run(
            lambda c: store.close_expired(c, HOOK, "signature", window, now)
        ),
        "close_expired failed (CLOSE_EXPIRED)": run(lambda c: store.close_expired(c, HOOK, "failed", window, now)),
        "close_expired unstored (CLOSE_EXPIRED)": run(lambda c: store.close_expired(c, HOOK, "unstored", window, now)),
        "count_open": run(lambda c: store.count_open(c, HOOK, ["failed"], ["failed"], now)),
        "import_done": run(lambda c: store.import_done(c, HOOK, failed=True, signature=True, now=now)),
        "save_walk": run(
            lambda c: store.save_walk(
                c,
                HOOK,
                cursor="v1_1",
                top_at=now,
                started_at=now,
                missing=1,
                floor=now,
                sweep=True,
                accepted_at=now,
                first_floor=now,
                budget_unknown=False,
                now=now,
            )
        ),
        "end_walk": run(
            lambda c: store.end_walk(
                c,
                HOOK,
                through_at=now,
                sweep=True,
                import_reason="missing",
                import_since=now - timedelta(minutes=1),
                import_before=now,
                first_floor=now,
                budget_unknown=False,
                consumed=now,
                now=now,
            )
        ),
        "failed": run(lambda c: store.failed(c, HOOK, "rate_limited", False, now)),
        "newest_delivery (a first walk's floor and cursor)": run(store.newest_delivery),
        "health and ledger.lines (textfile)": run(lambda c: ledger.lines(c, now, hooks, hooks)),
        "recover_pending (RECOVER_PENDING, a batch of pending asks)": run(recovered),
        "arm_signature behind 17 280 waiting gaps (ARM_SIGNATURE, worst case)": run(
            lambda c: askstore.arm_signature(c, HOOK, now - timedelta(minutes=30), now, redelivery.WAITS)
        ),
        "arm_signature (ARM_SIGNATURE, 50 of 250 000 to arm)": run(
            lambda c: askstore.arm_signature(c, HOOK, now - timedelta(hours=6), now, redelivery.WAITS)
        ),
        "note_armed": run(lambda c: askstore.note_armed(c, HOOK, now, now)),
        "due (DUE)": run(lambda c: askstore.due(c, HOOK, now, 1)),
        "take (TAKE_GAP, BUDGET_ROW, TAKE_BUDGET)": run(took),
        "answered (ANSWER_LOG, ANSWER_GAP, ANSWER_HOOK)": run(answer),
        "answered gone (closes a waiting gap)": run(answered_gone),
        **{name: run(work) for name, work in _reserve(now).items()},
        "note_address": run(lambda c: askstore.note_address(c, HOOK, "ours", now)),
        "budgets (the route's)": run(askstore.budgets),
    }
    measured = _measure(statements)
    _assert_asks_changed(pool)
    with pool.connection() as connection:
        [[lost, other]] = connection.execute(
            "SELECT count(*) FILTER (WHERE reason = 'failed' AND closed_by = 'expired'), count(*) FILTER (WHERE reason"
            " <> 'failed' OR closed_by IS DISTINCT FROM 'expired') FROM hub.gh_delivery_gap WHERE hook = %s"
            " AND delivery_id LIKE 'refused-%%'",
            (HOOK,),
        ).fetchall()
    assert lost >= listing.PER_PAGE  # every measured page of refusals first seen closed as a loss
    assert other == 0
    _report(measured)
