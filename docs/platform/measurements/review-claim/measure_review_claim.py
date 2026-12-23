# agent-resources: cpus=1 memory=2GiB
"""ADR-1191 section 2 measurement of `POST /v1/device/operations` for a review comment (check H3b,
`agent_hub.operations.reviews.claim`, DFXswiss/agent#1842) at a volume like production's.

A work VM has one core, 2 GiB RAM and 15 GiB disk (ADR-2054), of which about 7 GiB are free for PostgreSQL: the
12,000,000 audit rows of the measurement of #1842 filled it (`DiskFull` during the audit fill, run of 2026-12-23), so
the default is `BENCH_AUDIT=2000000`; the figures of `review-claim.md` were taken with `BENCH_AUDIT=12000000` on two
cores, and a repetition at that volume needs a host with more free disk.

The method of `tests/platform/hub/volume/test_hub_calls_at_volume.py`: the hub records every request and statement
itself (`agent_hub.http.timing`): the request from the hub's outermost middleware to the last body message of its
answer, each statement on the pool's connections with its owner. Before each request the process gets fresh figures
(`timing.TIMINGS`); after it the route's longest request and every statement shape the request owned are read. The
hub's pool has production's size (`open_pool`'s defaults, 10 connections).

Copied into `tests/platform/hub/operations/` to run (it needs the fixtures of that suite) and run alone with
`-m volume`; it works on the commit before #1842 (no `model`) and on #1842's head. Setup, figures and the commands:
`docs/platform/measurements/review-claim.md`.
"""

# ruff: noqa: PLR0915
# (a measurement script, outside the linted paths of the Makefile like `hot-55/`: the one test
# builds the scene and measures every case in order, so its body is long)

from __future__ import annotations

import hashlib
import json
import os
import statistics
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from agent_hub.http import limits, timing
from agent_hub.operations import reviews
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops, tag

pytestmark = [pytest.mark.volume, pytest.mark.timeout(3 * 3600)]

HAS_MODEL = "model" in reviews.ReviewFacts.model_fields
"""#1842's head names the model of a Review 2; the commit before it does not."""
OPERATIONS = int(os.environ.get("BENCH_OPERATIONS", "2000000"))
CLAIMS = int(os.environ.get("BENCH_CLAIMS", "200000"))
AUDIT = int(os.environ.get("BENCH_AUDIT", "2000000"))
"""The audit rows of the fill: 2,000,000 fit a work VM (module docstring); the figures of #1842 used 12,000,000."""
RUNS = int(os.environ.get("BENCH_RUNS", "300"))
WARM = 20
PAIRS = int(os.environ.get("BENCH_PAIRS", "50"))
SAME_PULL = 500
"""Live and released claims of other heads of the measured pull request (its range in `review_claim_live`)."""
POLICY = "model-policy-5-2"
OTHER = "model-other-5-5"
ROUTE = ("POST", "/v1/device/operations")
PULL = {"epoch": 1, "tag": tag("DFXswiss/agent#1842")}
OUT = os.environ.get("BENCH_OUT", "/root/bench/report.json")


def head_of(kind: str, index: int) -> str:
    return hashlib.sha1(f"{kind}-{index}".encode()).hexdigest()


def facts(head: str, posted: list[dict[str, Any]], *, model: bool) -> dict[str, Any]:
    found: dict[str, Any] = {
        "review": True,
        "run": "second",
        "head": head,
        "defects": 1,
        "blocks_merge": False,
        "posted": posted,
        "pull": PULL,
    }
    if model and HAS_MODEL:
        found["model"] = POLICY
    return found


def held(defects: int, blocks_merge: bool, comment_id: int, *, model: bool) -> dict[str, Any]:
    found: dict[str, Any] = {"comment_id": comment_id, "defects": defects, "blocks_merge": blocks_merge}
    if model and HAS_MODEL:
        found["model"] = OTHER
    return found


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[ConnectionPool[Any]]:
    """The hub's pool as the hub opens it (production's 10 connections), as the volume test does."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url))
    try:
        yield pool
    finally:
        pool.close()


def columns(admin: Any, table: str) -> list[tuple[str, bool]]:
    return [
        (str(name), nullable == "YES")
        for name, nullable in admin.execute(
            "SELECT column_name, is_nullable FROM information_schema.columns WHERE table_schema = 'hub'"
            " AND table_name = %s ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    ]


def timed(admin: Any, what: str, statement: str, params: Any = None) -> float:
    started = time.monotonic()
    admin.execute(statement, params)
    seconds = time.monotonic() - started
    print(f"  seed {what}: {seconds:.1f} s", flush=True)
    return seconds


def seed(admin: Any, template: str, wg: str, now: Any) -> dict[str, int]:
    """`OPERATIONS` operations (50 per task, a tenth in the measured workgroup, 20 workgroups), `CLAIMS` review claims
    on them (a tenth released), `SAME_PULL` claims of other heads of the measured pull request, `AUDIT` audit rows."""
    admin.execute("SET session_replication_role = replica")
    template_row = admin.execute("SELECT * FROM hub.operation WHERE id = %s", (template,)).fetchone()
    names = [c[0] for c in columns(admin, "operation")]
    nullable = dict(columns(admin, "operation"))
    values = dict(zip(names, template_row, strict=True))
    fixed = {
        "id": "gen_random_uuid()",
        "wg_id": "CASE WHEN g %%10 = 0 THEN %(wg)s::uuid ELSE md5('wg' || (g %%20))::uuid END",
        "task_id": "md5('task' || (g / 50))::uuid",
        "session_id": "md5('session' || (g / 25))::uuid",
        "type": "(ARRAY['github.comment','workvm.run','test.run','github.get_pull_request','github.commit'])"
        "[1 + g %%5]",
        "state": "'succeeded'",
        "created_at": "%(now)s::timestamptz - interval '1 day' - (%(n)s - g) * interval '2 seconds'",
        "decided_at": "%(now)s::timestamptz - interval '1 day' - (%(n)s - g) * interval '2 seconds'"
        " + interval '10 milliseconds'",
        "started_at": "%(now)s::timestamptz - interval '1 day' - (%(n)s - g) * interval '2 seconds'"
        " + interval '20 milliseconds'",
        "finished_at": "%(now)s::timestamptz - interval '1 day' - (%(n)s - g) * interval '2 seconds'"
        " + interval '5 seconds'",
        "attempt": "1",
        "retryable": "false",
    }
    params: dict[str, Any] = {"wg": wg, "now": now, "n": OPERATIONS}
    select = []
    for name in names:
        if name in fixed:
            select.append(fixed[name])
        elif nullable[name]:
            select.append("NULL")
        else:
            params[f"c_{name}"] = values[name]
            select.append(f"%(c_{name})s")
    timed(
        admin,
        f"operation {OPERATIONS:,}",
        f"INSERT INTO hub.operation ({', '.join(names)}) SELECT {', '.join(select)} FROM generate_series(1, %(n)s) g",
        params,
    )
    model_columns = ", model, model_read" if HAS_MODEL else ""
    model_values = (
        ", CASE WHEN n %%2 = 0 AND n %%3 <> 0 THEN 'model-' || (n %%3) END, n %%2 = 0 AND (n %%3 <> 0 OR n %%5 = 0)"
        if HAS_MODEL
        else ""
    )
    timed(
        admin,
        f"review_claim {CLAIMS:,}",
        "INSERT INTO hub.review_claim (operation_id, wg_id, epoch, tag, head, run, defects, blocks_merge"
        f"{model_columns}, created_at, released_at)"
        " SELECT o.id, o.wg_id, 1, translate(rtrim(encode(sha256(('pr' || (n %%20000))::bytea), 'base64'), '='),"
        " '+/', '-_'), encode(sha256(('h' || n)::bytea), 'hex'),"
        " CASE WHEN n %%2 = 0 THEN 'second' ELSE 'first' END, n %%4,"
        f" CASE WHEN n %%2 = 0 THEN n %%4 = 0 END{model_values}, o.created_at,"
        " CASE WHEN n %%10 = 0 THEN o.finished_at END"
        " FROM (SELECT id, wg_id, created_at, finished_at, row_number() OVER () AS n FROM hub.operation"
        "  WHERE type = 'github.comment' AND created_at < %(now)s::timestamptz - interval '12 hours'"
        "  LIMIT %(claims)s) o",
        {"claims": CLAIMS, "now": now},
    )
    timed(
        admin,
        f"review_claim of the measured pull request {SAME_PULL}",
        "INSERT INTO hub.review_claim (operation_id, wg_id, epoch, tag, head, run, defects, blocks_merge"
        f"{model_columns}, created_at, released_at)"
        " SELECT o.id, %(wg)s, 1, %(tag)s, encode(sha256(('same' || n)::bytea), 'hex'),"
        " CASE WHEN n %%2 = 0 THEN 'second' ELSE 'first' END, n %%4,"
        f" CASE WHEN n %%2 = 0 THEN n %%4 = 0 END{model_values}, o.created_at,"
        " CASE WHEN n %%10 = 0 THEN o.finished_at END"
        " FROM (SELECT id, created_at, finished_at, row_number() OVER () AS n FROM hub.operation"
        "  WHERE type = 'workvm.run' AND created_at < %(now)s::timestamptz - interval '12 hours' LIMIT %(same)s) o",
        {"wg": wg, "tag": PULL["tag"], "same": SAME_PULL, "now": now},
    )
    timed(
        admin,
        f"audit {AUDIT:,}",
        "INSERT INTO hub.audit (seq, at, actor_kind, action, result, target_kind, target_id, detail, prev_hash, hash)"
        " SELECT top.seq + g, date_trunc('milliseconds', %(now)s::timestamptz - interval '2 days'"
        " + g * interval '10 milliseconds'), 'anonymous', 'request.write', 'ok', 'route', 'POST /v1/device/operations',"
        " '{\"status\": 200}'::jsonb, md5((top.seq + g - 1)::text) || md5((-(top.seq + g - 1))::text),"
        " md5((top.seq + g)::text) || md5((-(top.seq + g))::text)"
        " FROM generate_series(1, %(n)s) g CROSS JOIN (SELECT max(seq) AS seq FROM hub.audit) top",
        {"now": now, "n": AUDIT},
    )
    admin.execute("SET session_replication_role = origin")
    return {
        table: int(admin.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0])
        for table in ("operation", "review_claim", "audit", "operation_transition", "event")
    }


def claim_for(admin: Any, operation: Any, wg: str, head: str, defects: int, *, unrecorded: bool) -> None:
    """A claim on `head` of the measured pull request whose operation (a seeded `test.run`, which no seeded claim
    names) succeeded a day ago: not live for the measured review - another result, or a never recorded model past
    `SETTLED`."""
    extra = ", model, model_read" if HAS_MODEL else ""
    extra_values = ", NULL, false" if HAS_MODEL else ""
    admin.execute(
        f"INSERT INTO hub.review_claim (operation_id, wg_id, epoch, tag, head, run, defects, blocks_merge{extra},"
        f" created_at) VALUES (%s, %s, 1, %s, %s, 'second', %s, false{extra_values}, now() - interval '1 day')",
        (operation, wg, PULL["tag"], head, defects),
    )
    assert unrecorded or defects != 1


class Recorder:
    def __init__(self) -> None:
        self.rows: dict[str, list[dict[str, Any]]] = {}

    def add(self, case: str, found: timing.Snapshot, answers: list[dict[str, Any]]) -> dict[str, Any]:
        assert found.failures == 0, f"{case}: the hub's measurement failed"
        routes = [r for r in found.routes if (r.method, r.route) == ROUTE]
        assert routes, f"{case}: no request of the route recorded: {[r.route for r in found.routes]}"
        owned = [s for s in found.statements if s.owner.startswith(f"{ROUTE[0]} {ROUTE[1]}")]

        def shape(*needles: str) -> float:
            hits = [s.largest for s in owned if all(n in s.shape.text for n in needles)]
            return max(hits) * 1000 if hits else -1.0

        row = {
            "ms": max(r.largest for r in routes) * 1000,
            "requests": sum(r.count for r in routes),
            "over": sum(r.over for r in routes),
            "statements": sum(s.count for s in owned),
            "statement_ms": sum(s.seconds for s in owned) * 1000,
            "longest_statement_ms": max((s.largest for s in owned), default=0.0) * 1000,
            "statements_over": sum(s.over for s in owned),
            "lock_ms": shape("pg_advisory_xact_lock", "hashtext"),
            "read_ms": shape("FROM hub.review_claim"),
            "insert_ms": shape("INSERT INTO hub.review_claim"),
            "answers": answers,
            "profile": [
                f"{s.count} x {s.shape.text[:110]}: {s.seconds * 1000:.2f} ms, longest {s.largest * 1000:.2f} ms"
                for s in sorted(owned, key=lambda s: s.seconds, reverse=True)[:8]
            ],
        }
        self.rows.setdefault(case, []).append(row)
        return row

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for case, rows in self.rows.items():
            measured = rows[WARM:] if case != "warm" and len(rows) > WARM and not case.startswith("pair") else rows
            entry: dict[str, Any] = {"n": len(measured)}
            for key in ("ms", "lock_ms", "read_ms", "insert_ms", "statement_ms", "longest_statement_ms"):
                values = sorted(r[key] for r in measured if r[key] >= 0)
                if not values:
                    continue
                entry[key] = {
                    "p50": round(statistics.median(values), 2),
                    "p95": round(values[min(len(values) - 1, int(len(values) * 0.95))], 2),
                    "max": round(values[-1], 2),
                }
            entry["over"] = sum(r["over"] for r in measured)
            entry["statements_over"] = sum(r["statements_over"] for r in measured)
            entry["slowest_profile"] = max(measured, key=lambda r: r["ms"])["profile"]
            out[case] = entry
        return out


def explain(admin: Any, wg: str, head: str, operation: str, now: Any) -> dict[str, str]:
    plans: dict[str, str] = {}
    model = POLICY if HAS_MODEL else None
    if HAS_MODEL:
        read = (
            "SELECT 1 FROM hub.review_claim c LEFT JOIN hub.operation o ON o.id = c.operation_id"
            " WHERE c.wg_id = %(wg)s AND c.tag = %(tag)s AND c.head = %(head)s AND c.run = %(run)s"
            " AND c.defects = %(defects)s AND c.blocks_merge IS NOT DISTINCT FROM %(flag)s AND c.released_at IS NULL"
            " AND (%(model)s::text IS NULL OR c.model = %(model)s OR (c.model IS NULL AND (c.model_read"
            " OR o.state IS DISTINCT FROM 'succeeded' OR o.finished_at IS NULL OR o.finished_at > %(settled)s)))"
            " LIMIT 1"
        )
        params = {
            "wg": wg,
            "tag": PULL["tag"],
            "head": head,
            "run": "second",
            "defects": 1,
            "flag": False,
            "model": model,
            "settled": now - reviews.SETTLED,
        }
        cases = (("read, Review 2 with model", params), ("read, unknown model", {**params, "model": None}))
        for label, values in cases:
            rows = admin.execute("EXPLAIN (ANALYZE, BUFFERS) " + read, values).fetchall()
            plans[label] = "\n".join(r[0] for r in rows)
        insert = (
            "INSERT INTO hub.review_claim"
            " (operation_id, wg_id, epoch, tag, head, run, defects, blocks_merge, model, model_read, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (wg_id, tag, head, run, defects, blocks_merge, model)"
            " WHERE released_at IS NULL DO NOTHING RETURNING operation_id"
        )
        insert_params: tuple[Any, ...] = (
            operation,
            wg,
            1,
            PULL["tag"],
            head,
            "second",
            1,
            False,
            model,
            True,
            now,
        )
    else:
        insert = (
            "INSERT INTO hub.review_claim"
            " (operation_id, wg_id, epoch, tag, head, run, defects, blocks_merge, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id, tag, head, run, defects, blocks_merge)"
            " WHERE released_at IS NULL DO NOTHING RETURNING operation_id"
        )
        insert_params = (operation, wg, 1, PULL["tag"], head, "second", 1, False, now)
    with admin.transaction(force_rollback=True):
        rows = admin.execute("EXPLAIN (ANALYZE, BUFFERS) " + insert, insert_params).fetchall()
        plans["insert"] = "\n".join(r[0] for r in rows)
    rows = admin.execute(
        "EXPLAIN (ANALYZE, BUFFERS) SELECT state, finished_at FROM hub.operation WHERE id = %s", (operation,)
    ).fetchall()
    plans["operation by primary key"] = "\n".join(r[0] for r in rows)
    return plans


def test_review_claim_registration_at_volume(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in list(limits.PER_MINUTE):
        monkeypatch.setitem(limits.PER_MINUTE, key, 10_000_000)
    _task, session = ops.session()
    wg = str(ops.desk.wg)
    # the template operation: one accepted review registration of the scene
    body = ops.request(session, "github.comment", review_once=facts(head_of("template", 0), [], model=True))
    response = ops.register(body)
    assert response.status_code == 200, response.text
    assert response.json() == {"state": "accepted"}, response.text
    now = ops.hub.clock()
    started = time.monotonic()
    with migrated_db.admin() as admin:
        counts = seed(admin, str(body["operation_id"]), wg, now)
        total = RUNS + WARM
        free = iter(
            row[0]
            for row in admin.execute(
                "SELECT id FROM hub.operation WHERE type = 'test.run' AND created_at < %s - interval '12 hours'"
                " LIMIT %s",
                (now, 2 * total),
            ).fetchall()
        )
        for index in range(total):
            claim_for(admin, next(free), wg, head_of("A", index), 3, unrecorded=False)
            if HAS_MODEL:
                claim_for(admin, next(free), wg, head_of("B", index), 1, unrecorded=True)
        timed(admin, "vacuum analyze", "VACUUM ANALYZE")
        settings = {
            name: admin.execute("SELECT current_setting(%s)", (name,)).fetchone()[0]
            for name in ("server_version", "shared_buffers", "work_mem", "fsync", "synchronous_commit")
        }
    built = time.monotonic() - started
    print(f"scene: {counts}, built in {built:.0f} s", flush=True)
    recorder = Recorder()

    def one(case: str, review_once: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
        sent = ops.request(session, "github.comment", review_once=review_once)
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        answer = ops.register(sent)
        assert answer.status_code == 200, answer.text
        assert answer.json() == expected, (case, answer.json())
        return recorder.add(case, figures.snapshot(), [answer.json()])

    accepted = {"state": "accepted"}
    refused = {"state": "rejected", "error_code": "review_duplicate"}
    # A: Review 2 with posted reviews of other results (with models on #1842's head); a claim of another result on the
    # head; accepted - the read and the insert run (on the commit before #1842: the insert alone)
    for index in range(RUNS + WARM):
        posted = [held(0, False, 10 + index, model=True), held(2, True, 20_000 + index, model=True)]
        one("A review 2, posted reviews, accepted", facts(head_of("A", index), posted, model=True), accepted)
    # C: the same review again while A's claim is live: refused by the claim
    for index in range(RUNS + WARM):
        one("C the same review again, refused by the live claim", facts(head_of("A", index), [], model=True), refused)
    if HAS_MODEL:
        # B: the owed Review 2 of the policy model next to a succeeded claim of the same result whose model was never
        # recorded (past SETTLED), the posted review of another model: the join reads the operation; accepted
        for index in range(RUNS + WARM):
            posted = [held(1, False, 40_000 + index, model=True)]
            one(
                "B owed review 2 next to an unrecorded settled claim",
                facts(head_of("B", index), posted, model=True),
                accepted,
            )
    # D: two registrations of the same pull request, head, kind and result at the same moment, from two sessions of
    # two tasks of the workgroup (two agents posting the same review), so nothing but the claim serializes them
    _other_task, other_session = ops.session()
    for index in range(PAIRS):
        review_once = facts(head_of("D", index), [], model=True)
        bodies = [ops.request(sender, "github.comment", review_once=review_once) for sender in (session, other_session)]
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        barrier = threading.Barrier(2)
        answers: list[Any] = [None, None]

        def send(
            slot: int, barrier: threading.Barrier = barrier, answers: list[Any] = answers, bodies: Any = bodies
        ) -> None:
            barrier.wait()
            answers[slot] = ops.register(bodies[slot])

        threads = [threading.Thread(target=send, args=(slot,)) for slot in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        found = sorted(json.dumps(a.json(), sort_keys=True) for a in answers)
        assert found == sorted([json.dumps(accepted, sort_keys=True), json.dumps(refused, sort_keys=True)]), found
        recorder.add("pair same pull request, head and kind at once", figures.snapshot(), [a.json() for a in answers])
    with migrated_db.admin() as admin:
        last = admin.execute("SELECT operation_id FROM hub.review_claim WHERE head = %s", (head_of("A", 5),)).fetchall()
        plans = explain(admin, wg, head_of("B", 7) if HAS_MODEL else head_of("A", 7), str(last[0][0]), now)
    report = {
        "has_model": HAS_MODEL,
        "machine": f"{os.cpu_count()} CPUs, {os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2**30:.1f} GiB",
        "postgres": settings,
        "scene": counts,
        "built_s": round(built),
        "cases": recorder.summary(),
        "plans": plans,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as sink:
        json.dump(report, sink, indent=1)
    print(json.dumps(report, indent=1))
    for case, entry in report["cases"].items():
        assert entry["over"] == 0, (case, entry)
        assert entry["statements_over"] == 0, (case, entry)
