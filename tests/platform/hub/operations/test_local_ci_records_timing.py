"""Check H3g of `POST /v1/device/operations` and the reads of a local CI record answer within 100 ms at a
production-like volume (the owner's rule for every Agent API endpoint, ADR-1191 section 6;
docs/platform/pull-request-records.md, "The local CI record").

The registration of a `github.comment` with `local_ci_record` adds the statements of check H3g
(`agent_hub.operations.local_ci_records`): the repository by its name and the pull request's row held with the link of
the session's task (the statements of H3f), the probe of a local CI record of the session's run at the head
(`RECORDED`), and for an accepted one the record row (`store.INSERT_LOCAL_CI`). The runner version comes from the read
of the device's features the registration does anyway. A repetition answers what its registration decided, read with
the audit row the repetition reads anyway; the same report under a new operation ID is the dedupe slot's `duplicate`.
The reads of the records name the new columns in the statements they had (`store.head_records`,
`store.records_of_pull`).

The volume: the review records, comments and links of `test_review_records_timing` (its `_seed`), and on every one of
`BUSY_HEADS` earlier heads of the measured pull request `LOCAL_RUNS` local CI records of `JOBS` jobs each.

Measured, `ROUNDS` times, each on a new head of the measured pull request: an accepted record, its repetition, the same
report under a new operation ID (`duplicate`), the same run under another tag (`local_ci_recorded`), the repetition of
that, a record of an earlier head (`stale_head`) and one of a pull request the hub keeps no row of (`not_kept`) - every
single request through the hub app from the client's call to its answer, and at the hub (`agent_hub.http.timing`):
every request and every statement of the route must hold the bound, no percentile and no second round (ADR-1191 section
2). Then every execution of the two reads of the records at that volume. Both states that store records are measured:
`pull_records` alone, and `records_decide`, where the same statements answer `post: false` or refuse the registration
after the dedupe slot. The test prints the figures of the hub call
inventory. Marked `timing`: CI runs it without coverage tracing (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.features import RECORDS_DECIDE, Switches
from agent_hub.http import timing
from agent_hub.records import store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_local_ci_records import (
    ALONE,
    DECIDING,
    DUPLICATE,
    STORED,
    rejected,
    report,
    stored_none,
    told,
)
from tests.platform.hub.operations.test_review_records import IN_ADDITION
from tests.platform.hub.operations.test_review_records_timing import BOUND_MS, BUSY_HEADS, ROUTE, SEEDED, V7, _seed
from tests.platform.hub.quiet import quiet

ROUNDS = 20
LOCAL_RUNS, JOBS = 3, 12
LOCAL_HISTORY = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, base_sha,
  ran_at, runner_version, ci_private, ci_jobs, ci_outcomes, ci_exits, ci_durations_ms, ci_timeouts_ms)
SELECT {V7}, %(org)s, %(wg)s, %(repo)s, 7, 'local_ci', lpad(to_hex(h), 40, '0'), gen_random_uuid(), gen_random_uuid(),
  %(now)s - make_interval(mins => %(heads)s * 10 - h * 10 + k), repeat('e', 40),
  %(now)s - make_interval(mins => %(heads)s * 10 - h * 10 + k), 47, true,
  ARRAY(SELECT 'job-' || j FROM generate_series(1, {JOBS}) j), array_fill('pass'::text, ARRAY[{JOBS}]),
  array_fill(0, ARRAY[{JOBS}]), array_fill(1000, ARRAY[{JOBS}]), array_fill(600000, ARRAY[{JOBS}])
FROM generate_series(1, %(heads)s) h CROSS JOIN generate_series(1, {LOCAL_RUNS}) k
"""
"""`LOCAL_RUNS` local CI records of other sessions on every earlier head of the measured pull request."""
CASES = (
    "accepted",
    "accepted repeated",
    "duplicate",
    "local_ci_recorded",
    "local_ci_recorded repeated",
    "stale_head",
    "not_kept",
)
READS = 20
"""Executions of each read of the records."""


def _head(round_: int) -> str:
    """The head of round `round_` of the measured pull request: none of the seeded ones."""
    return f"c{round_:039x}"


def _timed(ops: Ops, body: dict[str, Any]) -> tuple[tuple[Any, ...], float]:
    """What H3g decided of one registration (`told`) and its time from the client's call to its answer in ms."""
    start = time.perf_counter()
    response = ops.register(body)
    took = (time.perf_counter() - start) * 1000
    assert response.status_code == 200, response.text
    return told(response.json()), took


def _measured_round(ops: Ops, session: str, round_: int, *, deciding: bool) -> dict[str, float]:
    """The cases of one round (`CASES`, module docstring), in their order, each with its time in ms; while the record
    alone counts (`deciding`) a stored record answers `ALONE` and every reason a rejection."""
    head = _head(round_)
    first = report(ops, session, head_sha=head, dedupe=f"round-{round_}")
    again = report(ops, session, head_sha=head, dedupe=f"again-{round_}")
    stored = ALONE if deciding else STORED
    refused = rejected if deciding else stored_none
    cases: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = [
        ("accepted", first, stored),
        ("accepted repeated", first, (*stored[:3], True)),
        ("duplicate", report(ops, session, head_sha=head, dedupe=f"round-{round_}"), DUPLICATE),
        ("local_ci_recorded", again, refused("local_ci_recorded")),
        ("local_ci_recorded repeated", again, (*refused("local_ci_recorded")[:3], True)),
        ("stale_head", report(ops, session, head_sha=_head(ROUNDS + 1)), refused("stale_head")),
        ("not_kept", report(ops, session, number=8, head_sha=head), refused("not_kept")),
    ]
    took: dict[str, float] = {}
    for case, body, expected in cases:
        answer, ms = _timed(ops, body)
        assert answer == expected, case
        took[case] = ms
    return took


@pytest.mark.timing
@pytest.mark.parametrize("switches", [IN_ADDITION, DECIDING], ids=["records-in-addition", "records-decide"])
def test_every_registration_of_a_local_ci_record_stays_below_100_ms(
    ops: Ops,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    switches: Switches,
) -> None:
    deciding = switches.enabled(RECORDS_DECIDE)
    task, session = ops.session()
    repo = _seed(owner, ops, task)
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "now": ops.hub.clock(), "repo": repo, "heads": BUSY_HEADS}
    owner.execute(LOCAL_HISTORY, params)
    owner.execute("ANALYZE hub.pull_record")
    quiet(migrated_db, *SEEDED)
    # the warm-up, not measured: one accepted record on a head of its own
    owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = 7", (_head(ROUNDS + 1), repo))
    assert _timed(ops, report(ops, session, head_sha=_head(ROUNDS + 1)))[0] == (ALONE if deciding else STORED)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = 7", (_head(round_), repo))
        for case, ms in _measured_round(ops, session, round_, deciding=deciding).items():
            took[case].append(ms)
    stored = owner.execute(
        "SELECT count(*) FROM hub.pull_record WHERE repo_id = %s AND number = 7 AND kind = 'local_ci'"
        " AND head_sha LIKE 'c%%'",
        (repo,),
    ).fetchone()
    assert stored == (ROUNDS + 1,)  # one record per round and the warm-up's
    _report(figures, took)
    _reads(ops, UUID(str(repo)))


def _report(figures: timing.Timings, took: dict[str, list[float]]) -> None:
    """Print the figures of the hub call inventory and hold every request and statement to the bound."""
    snapshot = figures.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    hub = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == ROUTE)
    # the figures of the hub call inventory
    print(
        f"{ROUTE} (local CI record, {BUSY_HEADS} earlier heads of {LOCAL_RUNS} runs): slowest {hub * 1000:.1f} ms"
        f" at the hub; {sum(kept.count for kept in statements)} statements, the longest {longest.largest * 1000:.1f} ms"
        f" ({longest.shape.text[:150]!r})"
    )
    for case, found in took.items():
        median = sorted(found)[len(found) // 2]
        print(f"{case}: {len(found)} requests, slowest {max(found):.1f} ms, median {median:.1f}")
    for kept in sorted(statements, key=lambda item: -item.largest)[:8]:
        print(f"statement {kept.largest * 1000:.2f} ms x{kept.count}: {kept.shape.text[:150]}")
    assert snapshot.failures == 0
    assert hub * 1000 <= BOUND_MS, f"{ROUTE}: a request took {hub * 1000:.1f} ms at the hub"
    assert longest.largest * 1000 <= BOUND_MS, f"{ROUTE}: a statement over {BOUND_MS} ms: {longest}"
    slowest = max(max(found) for found in took.values())
    assert slowest <= BOUND_MS, f"a request took {slowest:.1f} ms ({took})"


def _reads(ops: Ops, repo: UUID) -> None:
    """Every execution of the reads of the records, which name the new columns, at the seeded volume: the records of
    the head (`store.head_records`) and the first page of the pull request's records (`store.records_of_pull`)."""
    org = UUID(str(ops.desk.org))
    took: dict[str, list[float]] = {"head_records": [], "records_of_pull": []}
    with ops.hub.pool.connection() as connection:
        for _ in range(READS):
            start = time.perf_counter()
            found = store.head_records(connection, org, repo, 7, _head(0))
            took["head_records"].append((time.perf_counter() - start) * 1000)
            assert [record.kind for record in found] == ["local_ci"]
            start = time.perf_counter()
            page = store.records_of_pull(connection, org, repo, 7)
            took["records_of_pull"].append((time.perf_counter() - start) * 1000)
            assert page.rows
    for read, found in took.items():
        print(f"{read}: {len(found)} executions, slowest {max(found):.2f} ms")
    over = {read: [round(ms, 1) for ms in found if ms > BOUND_MS] for read, found in took.items()}
    assert over == {"head_records": [], "records_of_pull": []}, over
