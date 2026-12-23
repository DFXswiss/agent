"""Check H3f of `POST /v1/device/operations` answers within 100 ms at a production-like volume (the owner's rule for
every Agent API endpoint, ADR-1191 section 6; docs/platform/pull-request-records.md, "How a review is recorded").

The registration of a `review.verdict` with `review_record` adds the statements of check H3f
(`agent_hub.operations.review_records`): the repository by its name (`REPO`), the pull request's row held with the link
of the session's task (`PULL_HELD`), the probe of a review record of the run at the head (`store.review_recorded`), and
for an accepted one the record, its findings and the pull request's counts (`store.insert_record`), the comparison with
the review comment of the head (`store.compare_with_comment`, `AGREEMENT`) and, with `records_decide`, the review row
and columns from the record. A repetition answers what its registration decided, read with the audit row the repetition
reads anyway (no statement of its own); the same verdict under a new operation ID is the dedupe slot's `duplicate`.

The volume: `REPOS` coordinated core repositories of `PULLS` pull requests each, every pull request with `LINKS` links
of tasks, `HEADS` heads of two review records (both runs, three findings each) and two review comments each; and the
measured pull request with `BUSY_HEADS` earlier heads of the same, `BUSY_LINKS` links of other tasks and the link of the
session's task.

Measured, `ROUNDS` times, each on a new head of the measured pull request whose Review 1 comment the reader already
keeps: an accepted record, its repetition, the same verdict under a new operation ID (`duplicate`), a second record of
the same run and head (`review_recorded`), the repetition of that refusal, a record of an earlier head (`stale_head`)
and one of a pull request the hub keeps no row of (`not_kept`, accepted without a record) - every single request
through the hub app from the client's call to its answer, and at the hub (`agent_hub.http.timing`): every request and
every statement of the route must hold the bound, no percentile and no second round (ADR-1191 section 2). Both states
of the switch `records_decide` (the record decides, or the comment does and the record is stored in addition). The
test prints the figures of the hub call inventory. Marked `timing`: CI runs it without coverage tracing
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub import features
from agent_hub.features import Switches
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import (
    ACCEPTED,
    DUPLICATE,
    REPO,
    refused,
    seed,
    stored_none,
    told,
    verdict,
)
from tests.platform.hub.quiet import quiet

REPOS, PULLS, LINKS, HEADS = 5, 1000, 3, 3
BUSY_HEADS, BUSY_LINKS = 300, 200
ROUNDS = 20
BOUND_MS = 100.0
ROUTE = "POST /v1/device/operations"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
HEAD = "lpad(to_hex(h), 40, '0')"
OTHERS = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reconciled_at, reader, reconcile_seconds,
  coordinated)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s, %(now)s, %(now)s, 'ok', 60, true
FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author', false, 'open', 'develop', 'feature-' || n,
  lpad(to_hex({HEADS}), 40, '0'), %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n
WHERE r.org_id = %(org)s AND r.full_name LIKE 'example-org/repo-%%'
"""
"""The other repositories and their pull requests."""
LINKED = f"""
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number, gen_random_uuid(), NULL, gen_random_uuid(), 'reviewed', 'operation',
  %(now)s - make_interval(mins => k)
FROM hub.core_pull p CROSS JOIN generate_series(1, %(links)s) k
WHERE p.org_id = %(org)s AND (p.repo_id <> %(repo)s) = %(others)s
"""
"""The links of other tasks: `LINKS` per pull request of the other repositories (`others` true), `BUSY_LINKS` of the
measured one (`others` false)."""
HISTORY = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, p.number, 'review', {HEAD}, gen_random_uuid(), gen_random_uuid(),
  %(now)s - make_interval(mins => %(heads)s * 10 - h * 10 + k), k, 2, ARRAY['model-a', 'model-b'], 1, 1, 1
FROM hub.core_pull p CROSS JOIN generate_series(1, %(heads)s) h CROSS JOIN generate_series(1, 2) k
WHERE p.org_id = %(org)s AND (p.repo_id <> %(repo)s) = %(others)s;
INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm)
SELECT r.id, f, %(org)s, (ARRAY['merge_blocker', 'task_todo', 'hint'])[f], CASE WHEN f = 1 THEN 'regression' END
FROM hub.pull_record r CROSS JOIN generate_series(1, 3) f
WHERE r.org_id = %(org)s AND (r.repo_id <> %(repo)s) = %(others)s;
INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, %(org)s, p.repo_id, p.number, p.number * 10000 + h * 2 + k, k, {HEAD}, 'defects', 2, 'reviewer',
  %(now)s - make_interval(mins => %(heads)s * 10 - h * 10 + k), %(now)s
FROM hub.core_pull p CROSS JOIN generate_series(1, %(heads)s) h CROSS JOIN generate_series(1, 2) k
WHERE p.org_id = %(org)s AND (p.repo_id <> %(repo)s) = %(others)s
"""
"""Two review records of three findings and two review comments per head: `HEADS` heads of every pull request of the
other repositories (`others` true), `BUSY_HEADS` of the measured one (`others` false)."""
SEEDED = (
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_task",
    "hub.pull_record",
    "hub.pull_finding",
    "hub.core_review",
)
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""
ANALYZED = "ANALYZE " + ", ".join(SEEDED)
IN_ADDITION = Switches("dev", frozenset(features.FEATURES) - {features.RECORDS_DECIDE})
"""`pull_records` on, `records_decide` off: the comment decides and the record is stored in addition."""
CASES = (
    "accepted",
    "accepted repeated",
    "duplicate",
    "review_recorded",
    "review_recorded repeated",
    "stale_head",
    "not_kept",
)


def _head(round_: int) -> str:
    """The head of round `round_` of the measured pull request: none of the seeded ones."""
    return f"c{round_:039x}"


def _seed(owner: psycopg.Connection[Any], ops: Ops, task: str) -> Any:
    """The volume (module docstring) and the measured pull request #7 of `REPO`, linked to `task`; its repository."""
    repo = seed(ops, task)
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "now": ops.hub.clock(), "repo": repo}
    for statement in OTHERS.split(";"):
        owner.execute(statement, params)
    owner.execute(LINKED, {**params, "links": LINKS, "others": True})
    owner.execute(LINKED, {**params, "links": BUSY_LINKS, "others": False})
    for statement in HISTORY.split(";"):
        owner.execute(statement, {**params, "heads": HEADS, "others": True})
        owner.execute(statement, {**params, "heads": BUSY_HEADS, "others": False})
    owner.execute(ANALYZED)
    return repo


def _round(owner: psycopg.Connection[Any], ops: Ops, repo: Any, round_: int) -> None:
    """The measured pull request moves to the round's head, whose Review 1 comment the reader keeps (not measured)."""
    head = _head(round_)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = 7", (head, repo))
    owner.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (gen_random_uuid(), %s, %s, 7, %s, 1, %s, 'defects', 2, 'reviewer', now(), now())",
        (ops.desk.org, repo, 900_000 + round_, head),
    )


@pytest.mark.timing
@pytest.mark.parametrize("switches", [None, IN_ADDITION], ids=["records-decide", "records-in-addition"])
def test_every_registration_of_a_review_record_stays_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    repo = _seed(owner, ops, task)
    quiet(migrated_db, *SEEDED)
    # the warm-up, not measured: one accepted record on a head of its own
    _round(owner, ops, repo, ROUNDS + 1)
    assert _timed(ops, verdict(ops, session, head_sha=_head(ROUNDS + 1)))[0] == ACCEPTED
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        _round(owner, ops, repo, round_)
        for case, ms in _measured_round(ops, session, round_).items():
            took[case].append(ms)
    stored = owner.execute(
        "SELECT count(*) FROM hub.pull_record WHERE repo_id = %s AND number = 7 AND head_sha LIKE 'c%%'", (repo,)
    ).fetchone()
    agreed = owner.execute(
        "SELECT record_agreed, record_differed FROM hub.core_pull WHERE repo_id = %s AND number = 7", (repo,)
    ).fetchone()
    # one record per round and the warm-up's, each compared with the round's comment, which agrees
    assert stored == (ROUNDS + 1,)
    assert agreed == (ROUNDS + 1, 0)
    _report(figures, took)


def _timed(ops: Ops, body: dict[str, Any]) -> tuple[tuple[Any, ...], float]:
    """What H3f decided of one registration (`told`) and its time from the client's call to its answer in ms."""
    start = time.perf_counter()
    response = ops.register(body)
    took = (time.perf_counter() - start) * 1000
    assert response.status_code == 200, response.text
    return told(response.json()), took


def _measured_round(ops: Ops, session: str, round_: int) -> dict[str, float]:
    """The cases of one round (`CASES`, module docstring), in their order, each with its time in ms."""
    head = _head(round_)
    first = verdict(ops, session, head_sha=head, dedupe=f"round-{round_}")
    second = verdict(ops, session, head_sha=head, findings=[])
    cases: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = [
        ("accepted", first, ACCEPTED),
        ("accepted repeated", first, (*ACCEPTED[:3], True)),
        ("duplicate", verdict(ops, session, head_sha=head, dedupe=f"round-{round_}"), DUPLICATE),
        ("review_recorded", second, refused("review_recorded")),
        ("review_recorded repeated", second, (*refused("review_recorded")[:3], True)),
        ("stale_head", verdict(ops, session, head_sha=_head(ROUNDS + 1), run=2), refused("stale_head")),
        ("not_kept", verdict(ops, session, number=8, head_sha=head), stored_none("not_kept")),
    ]
    took: dict[str, float] = {}
    for case, body, expected in cases:
        answer, ms = _timed(ops, body)
        assert answer == expected, case
        took[case] = ms
    return took


def _report(figures: timing.Timings, took: dict[str, list[float]]) -> None:
    """Print the figures of the hub call inventory and hold every request and statement to the bound."""
    snapshot = figures.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    hub = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == ROUTE)
    # the figures of the hub call inventory
    print(
        f"{ROUTE} ({REPO} #7, {BUSY_HEADS} earlier heads): slowest {hub * 1000:.1f} ms at the hub;"
        f" {sum(kept.count for kept in statements)} statements, the longest {longest.largest * 1000:.1f} ms"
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
