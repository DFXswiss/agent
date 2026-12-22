"""U-HUB-delivery-ledger-timing (timing, ADR-1191, ADR-2032 S1): `GET /v1/platform/github-mirror` and every statement
of the job `deliveryledger.compare` stay below 100 ms on each call, on a real PostgreSQL, at the volume of a webhook
whose secret was wrong for GitHub's whole three days, beside 49 more hooks with open gaps of their own.

The volume: 200 000 stored deliveries (`hub.github_delivery_raw`, more than a day at the measured peak of 6 417 an
hour); 50 compared hooks; on the measured hook 250 000 open `signature` gaps (three days of refused deliveries at about
one a second), 2 000 open `failed` gaps, 100 of them asked; on each of the 49 other hooks 2 000 open `failed` gaps,
100 of them asked, whose deliveries are stored (98 000 open gaps a statement that read every hook's open gaps would
meet); and 500 000 closed gaps of every hook. Each route call is measured as ADR-1191 section 2 says, by the timer
around the hub app's whole stack (`Timer` of the auto-fix timing test); each statement by the wall clock around it, in
its own transaction, as the job runs it. Every one of the `CALLS` measured calls stays below 100 ms; the 99th
percentile and the median are printed as an aid for reports. Before the measurement each gap statement's plan is
asserted (`test_every_gap_statement_reads_only_the_hook_s_own_rows`): every scan of `hub.gh_delivery_gap` is an index
scan of the named index with a condition on `hook` (or on the primary key `id` of a row found so), never a sequential
scan, so its cost does not grow with the other hooks' gaps.
"""

from __future__ import annotations

import gc
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.deliveryledger import ledger, listing, store
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.quiet import quiet

HOOK = "app:6080269"
RAW, SIGNATURE, FAILED, ASKED, CLOSED, HOOKS = 200_000, 250_000, 2_000, 100, 500_000, 50
SEED = """
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers, body, size,
  digest, received_at)
SELECT g, 'raw-' || g, %(hook_id)s, 'push', NULL, 'dfx-org', 'dfx-org/agent', '{}'::jsonb, '{"a":1}'::bytea, 7,
  sha256(g::text::bytea), %(now)s - make_interval(secs => %(raw)s - g) FROM generate_series(1, %(raw)s) g;
INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_through, compared_at, open_failed,
  open_signature)
SELECT 'app:' || g, 'app', %(now)s, %(now)s, %(now)s, %(now)s, %(failed)s, 0 FROM generate_series(1, %(hooks)s - 1) g;
INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_through, compared_at, accepted_at,
  open_failed, open_signature)
VALUES (%(measured)s, 'app', %(now)s, %(now)s, %(now)s, %(now)s, %(now)s, %(failed)s, %(signature)s);
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, attempt_id, event, http_status, reason, delivered_at, listed_at,
  asks, asked_at, closed_at, closed_by)
SELECT 'app:' || (g %% %(hooks)s), 'closed-' || g, g, 'push', 502, 'failed', %(now)s - interval '10 days',
  %(now)s - interval '10 days', 1, %(now)s - interval '10 days', %(now)s - interval '9 days', 'expired'
  FROM generate_series(1, %(closed)s) g;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, attempt_id, event, http_status, reason, delivered_at, listed_at,
  asks, asked_at)
SELECT 'app:' || h, 'raw-' || (%(raw)s - g), 4000000 + h * 10000 + g, 'push', 0, 'failed',
  %(now)s - make_interval(secs => g), %(now)s - make_interval(secs => g), CASE WHEN g <= %(asked)s THEN 1 ELSE 0 END,
  CASE WHEN g <= %(asked)s THEN %(now)s - interval '1 hour' END
  FROM generate_series(1, %(hooks)s - 1) h, generate_series(1, %(failed)s) g;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, attempt_id, event, http_status, reason, delivered_at, listed_at)
SELECT %(measured)s, 'sig-' || g, 2000000 + g, 'push', 401, 'signature',
  %(now)s - interval '4 days' + make_interval(secs => g), %(now)s - interval '4 days' + make_interval(secs => g)
  FROM generate_series(1, %(signature)s) g;
INSERT INTO hub.gh_delivery_gap (hook, delivery_id, attempt_id, event, http_status, reason, delivered_at, listed_at,
  asks, asked_at)
SELECT %(measured)s, 'raw-' || (%(raw)s - g), 3000000 + g, 'push', 0, 'failed', %(now)s - make_interval(secs => g),
  %(now)s - make_interval(secs => g), CASE WHEN g <= %(asked)s THEN 1 ELSE 0 END,
  CASE WHEN g <= %(asked)s THEN %(now)s - interval '1 hour' END
  FROM generate_series(1, %(failed)s) g
"""
SEEDED = ("hub.github_delivery_raw", "hub.gh_hook_health", "hub.gh_delivery_gap")


def _seed(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    now = watch.hub.clock()
    values = {
        "hook_id": uuid.uuid4(),
        "now": now,
        "raw": RAW,
        "hooks": HOOKS,
        "measured": HOOK,
        "failed": FAILED,
        "signature": SIGNATURE,
        "closed": CLOSED,
        "asked": ASKED,
    }
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values)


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


@pytest.mark.timing
def test_the_operator_route_stays_below_100_ms(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limit of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    _seed(watch, owner)
    quiet(migrated_db, *SEEDED)
    browser = admin(watch).browser
    body = ok(browser.get("/v1/platform/github-mirror"))
    assert len(body["hooks"]) == HOOKS
    assert len(body["gaps"]) == store.MAX_GAPS
    assert body["truncated"]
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


def _gap_scans(connection: Any, sql: str, params: Any) -> list[tuple[str, str, str]]:
    """`(node type, index, condition)` of every scan of `hub.gh_delivery_gap` in the plan of `sql`."""
    [[found]] = connection.execute("EXPLAIN (FORMAT JSON) " + sql, params).fetchall()
    scans = []
    for node in _nodes(found[0]["Plan"]):
        if node.get("Relation Name") != "gh_delivery_gap" or node["Node Type"] == "ModifyTable":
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


def _plans(now: Any) -> dict[str, tuple[str, Any, str | None]]:
    """Each gap statement of `store` with parameters of the measurement and the index its rows are found by (None for
    a statement that reads no gap but by its unique key or inserts)."""
    window = now - timedelta(seconds=ledger.WINDOW_SECONDS)
    reask = now - timedelta(seconds=ledger.REASK_SECONDS)
    due = {"hook": HOOK, "before": now, "window": window, "max": 3, "reask": reask, "n": 2}
    return {
        "CLOSE_STORED": (store.CLOSE_STORED, {"hook": HOOK, "now": now, "n": store.BATCH}, "gh_delivery_gap_asked"),
        "DUE failed": (store.DUE, {**due, "reason": "failed"}, "gh_delivery_gap_failed"),
        "DUE signature": (store.DUE, {**due, "reason": "signature"}, "gh_delivery_gap_signature"),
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
        "CLOSE_EXHAUSTED": (
            store.CLOSE_EXHAUSTED,
            {"hook": HOOK, "max": 3, "reask": reask, "now": now, "n": store.BATCH},
            "gh_delivery_gap_asked",
        ),
        "CLOSE_FOR_IMPORT": (
            store.CLOSE_FOR_IMPORT,
            {"hook": HOOK, "since": now - timedelta(days=1), "now": now, "n": store.BATCH},
            "gh_delivery_gap_listed",
        ),
        "CLOSE_SIGNATURE_FOR_IMPORT": (
            store.CLOSE_SIGNATURE_FOR_IMPORT,
            {"hook": HOOK, "before": now, "now": now, "n": store.BATCH},
            "gh_delivery_gap_signature",
        ),
        "ASKED_ONE": (store.ASKED_ONE, (now, HOOK, "raw-1"), "gh_delivery_gap_hook_delivery_id_key"),
        "CLOSE_GONE": (store.CLOSE_GONE, (now, HOOK, "raw-1"), "gh_delivery_gap_hook_delivery_id_key"),
    }


@pytest.mark.timing
def test_every_gap_statement_reads_only_the_hook_s_own_rows(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Finding 9 of Review 1: no statement of a pass reads the open gaps of every hook."""
    _seed(watch, owner)
    quiet(migrated_db, *SEEDED)
    with watch.hub.app.state.hub.pool.connection() as connection:
        for name, (sql, params, index) in _plans(watch.hub.clock()).items():
            scans = _gap_scans(connection, sql, params)
            assert scans, name
            assert all(kind in ("Index Scan", "Index Only Scan", "Bitmap Index Scan") for kind, _, _ in scans), (
                name,
                scans,
            )
            assert any(found == index and "hook" in cond for _, found, cond in scans), (name, scans)
            others = [(found, cond) for _, found, cond in scans if found != index]
            assert all(found == "gh_delivery_gap_pkey" and "id" in cond for found, cond in others), (name, scans)
        newest = _gap_scans(connection, store.NEWEST_GAPS, {"hooks": store.MAX_HOOKS, "n": store.MAX_GAPS + 1})
        assert sorted(found for _, found, _ in newest) == ["gh_delivery_gap_failed", "gh_delivery_gap_signature"]
        assert all("Index" in kind and "hook" in cond for kind, _, cond in newest), newest  # the route's gaps


@pytest.mark.timing
def test_every_statement_of_the_job_stays_below_100_ms(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(watch, owner)
    quiet(migrated_db, *SEEDED)
    pool, now = watch.hub.app.state.hub.pool, watch.hub.clock()
    _NOW[0] = now
    window = now - timedelta(seconds=ledger.WINDOW_SECONDS)
    reask = now - timedelta(seconds=ledger.REASK_SECONDS)
    pages = iter(range(0, 10_000_000, listing.PER_PAGE))
    listed = [f"raw-{RAW - n}" for n in range(listing.PER_PAGE // 2)] + [f"none-{n}" for n in range(50)]
    holder = uuid.uuid4()
    hooks = frozenset({HOOK, *(f"app:{n}" for n in range(1, HOOKS))})

    def run(work: Callable[[Any], Any]) -> Callable[[], Any]:
        def call() -> Any:
            with pool.connection() as connection, connection.transaction():
                return work(connection)

        return call

    def claim_hold_release(connection: Any) -> None:
        until = now + timedelta(seconds=ledger.LEASE_SECONDS)
        assert store.claim(connection, HOOK, "app", holder=holder, until=until, now=now) is not None
        assert store.hold(connection, HOOK, holder, now)
        store.release(connection, HOOK, holder, now)

    statements: dict[str, Callable[[], Any]] = {
        "claim, hold and release (CLAIM, HOLD)": run(claim_hold_release),
        "stored_of (100 listed IDs)": run(lambda c: store.stored_of(c, listed)),
        "open_gaps (one page of 100)": run(lambda c: store.open_gaps(c, HOOK, _attempts(next(pages)), now)),
        "close_stored (CLOSE_STORED)": run(lambda c: store.close_stored(c, HOOK, now)),
        "due failed (DUE)": run(
            lambda c: store.due(
                c, HOOK, "failed", before=now, window=window, max_asks=3, reask=reask, limit=ledger.REDELIVER_PER_PASS
            )
        ),
        "due signature (DUE)": run(
            lambda c: store.due(
                c,
                HOOK,
                "signature",
                before=now,
                window=window - timedelta(days=2),
                max_asks=3,
                reask=reask,
                limit=ledger.REDELIVER_PER_PASS,
            )
        ),
        "asked_one (ASKED_ONE)": run(lambda c: store.asked_one(c, HOOK, f"raw-{RAW - 1}", now)),
        "close_gone (CLOSE_GONE)": run(lambda c: store.close_gone(c, HOOK, f"raw-{RAW - 2}", now)),
        "close_exhausted (CLOSE_EXHAUSTED)": run(lambda c: store.close_exhausted(c, HOOK, 3, reask, now)),
        "close_for_import (CLOSE_FOR_IMPORT)": run(
            lambda c: store.close_for_import(c, HOOK, now - timedelta(days=1), now)
        ),
        "close_signature_for_import (CLOSE_SIGNATURE_FOR_IMPORT)": run(
            lambda c: store.close_signature_for_import(c, HOOK, now, now)
        ),
        "close_expired signature (CLOSE_EXPIRED)": run(
            lambda c: store.close_expired(c, HOOK, "signature", window, now)
        ),
        "close_expired failed (CLOSE_EXPIRED)": run(lambda c: store.close_expired(c, HOOK, "failed", window, now)),
        "count_open": run(lambda c: store.count_open(c, HOOK, ["failed"], ["failed"], now)),
        "save_walk": run(
            lambda c: store.save_walk(
                c, HOOK, cursor="v1_1", top_at=now, started_at=now, missing=1, floor=now, accepted_at=now, now=now
            )
        ),
        "end_walk": run(
            lambda c: store.end_walk(
                c, HOOK, through_at=now, accepted_at=now, import_reason=None, consumed=now, now=now
            )
        ),
        "failed": run(lambda c: store.failed(c, HOOK, "rate_limited", now)),
        "newest_delivery (a first walk's floor)": run(store.newest_delivery),
        "health and ledger.lines (textfile)": run(lambda c: ledger.lines(c, now, hooks)),
    }
    _report(_measure(statements))
