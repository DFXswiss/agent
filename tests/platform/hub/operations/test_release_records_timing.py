"""Check H3f for a release record of `POST /v1/device/operations` answers within the maximum in every single call (the
owner's rule for every Agent API endpoint, ADR-1191 section 6; docs/platform/pull-request-records.md, kind `release`).

Every registration of a `github.comment` asks what its task was started to review (`review_runs.of_task`, primary
key). The result of a started review stores the record (`store.insert_record`: the task, the pull request's row,
`INSERT_RELEASE`) and the review's result (`review_runs.finish`); a comment of any other task that names a
`release_record` reads the repository by its name (`review_records.REPO`) and the pull request's row
(`release_records.PULL`). Both states with the switch on are measured - `records_decide` off and on -; a repetition
reads what its registration decided with the audit row it reads anyway.

The scene of the per-call proof (ADR-1191; no measurement at production's volume, the owner's decision of 2026-12-23):
`REPOS` coordinated core repositories of `PULLS` pull requests each, every pull request with `LINKS` links of tasks and
`HEADS` heads of two review records and two release records each; the measured release pull request with `BUSY_HEADS`
earlier heads of the same and `BUSY_LINKS` links of other tasks; `REVIEWS` finished reviews of its earlier heads.

Measured, `ROUNDS` times, each on a new head of the measured pull request with a new review of each type: an accepted
result, its repetition, the same comment under a new operation ID and another result (both `release_recorded`), the
same session's comment without a record (`record_required`), the other type (accepted), and of a task nobody
started a review with a record of the head (`not_started`), of an earlier head (`stale_head`) and of a pull request the
hub keeps no row of (`not_kept`, `not_synced` while the record alone counts: the same statements) - every single
request through the hub app, and at the hub (`agent_hub.http.timing`): every request and every statement of the route
must hold the bound, no percentile and no second round (ADR-1191 section 2). The test prints the figures of the hub
call inventory. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.features import Switches
from agent_hub.http import maximum, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_release_records import (
    ALONE,
    TYPE,
    again,
    comment,
    refused,
    release_pull,
    start,
    stored_none,
    told,
)
from tests.platform.hub.operations.test_review_records import IN_ADDITION, REPO
from tests.platform.hub.operations.test_review_records_timing import LINKED, OTHERS
from tests.platform.hub.quiet import quiet

REPOS, PULLS, LINKS, HEADS = 5, 1000, 3, 3
BUSY_HEADS, BUSY_LINKS, REVIEWS = 300, 200, 20_000
ROUNDS = 20
BOUND_MS = maximum.of_ms("POST /v1/device/operations")
ROUTE = "POST /v1/device/operations"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
HEAD = "lpad(to_hex(h), 40, '0')"
HISTORY = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, p.number, 'review', {HEAD}, gen_random_uuid(), gen_random_uuid(),
  %(now)s - make_interval(mins => %(heads)s * 10 - h * 10 + k), k, 2, ARRAY['model-a', 'model-b'], 1, 1, 1
FROM hub.core_pull p CROSS JOIN generate_series(1, %(heads)s) h CROSS JOIN generate_series(1, 2) k
WHERE p.org_id = %(org)s AND (p.repo_id <> %(repo)s) = %(others)s;
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,
  release_type, release_outcome, release_findings, release_base)
SELECT {V7}, %(org)s, %(wg)s, p.repo_id, p.number, 'release', {HEAD}, gen_random_uuid(), gen_random_uuid(),
  %(now)s - make_interval(mins => %(heads)s * 10 - h * 10 + k + 2),
  (ARRAY['release_review', 'security_review'])[k], 'fail', 1, 'staging'
FROM hub.core_pull p CROSS JOIN generate_series(1, %(heads)s) h CROSS JOIN generate_series(1, 2) k
WHERE p.org_id = %(org)s AND (p.repo_id <> %(repo)s) = %(others)s
"""
"""Two review records and two release records per head: `HEADS` heads of every pull request of the other
repositories (`others` true), `BUSY_HEADS` of the measured one (`others` false)."""
STARTED = f"""
INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha, head_sha, from_sha,
  person_id, state, reason, created_at, updated_at)
SELECT {V7}, %(org)s, %(wg)s, %(repo)s, 7, (ARRAY['release_review', 'security_review'])[1 + h %% 2], 'main',
  repeat('e', 40), {HEAD}, repeat('e', 40), gen_random_uuid(), 'ended', 'session_idle',
  %(now)s - make_interval(mins => h), %(now)s - make_interval(mins => h)
FROM generate_series(1, %(reviews)s) h
"""
"""`REVIEWS` reviews of the measured pull request a person replaced."""
SEEDED = ("hub.core_repo", "hub.core_pull", "hub.core_pull_task", "hub.pull_record", "hub.release_review_run")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""
ANALYZED = "ANALYZE " + ", ".join(SEEDED)
CASES = (
    "accepted",
    "accepted repeated",
    "same comment",
    "release_recorded",
    "record_required",
    "other type",
    "not_started",
    "stale_head",
    "not_kept",
)


def _head(round_: int) -> str:
    """The head of round `round_` of the measured pull request: none of the seeded ones."""
    return f"c{round_:039x}"


def _seed(owner: psycopg.Connection[Any], ops: Ops) -> Any:
    """The scene (module docstring) and the measured release pull request #7 of `REPO`."""
    repo = release_pull(ops, None)
    params = {"org": ops.desk.org, "wg": ops.desk.wg, "now": ops.hub.clock(), "repo": repo}
    for statement in OTHERS.split(";"):
        owner.execute(statement, params)
    owner.execute(LINKED, {**params, "links": LINKS, "others": True})
    owner.execute(LINKED, {**params, "links": BUSY_LINKS, "others": False})
    for statement in HISTORY.split(";"):
        owner.execute(statement, {**params, "heads": HEADS, "others": True})
        owner.execute(statement, {**params, "heads": BUSY_HEADS, "others": False})
    owner.execute(STARTED, {**params, "reviews": REVIEWS})
    owner.execute(ANALYZED)
    return repo


@pytest.mark.timing
@pytest.mark.parametrize("switches", [IN_ADDITION, None], ids=["records-in-addition", "records-decide"])
def test_every_registration_of_a_release_record_stays_below_the_maximum(
    ops: Ops,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    switches: Switches | None,
) -> None:
    decide = switches is None
    repo = _seed(owner, ops)
    quiet(migrated_db, *SEEDED)
    # the warm-up, not measured: one round on a head of its own
    _measured_round(ops, owner, repo, ROUNDS + 1, decide=decide)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        for case, ms in _measured_round(ops, owner, repo, round_, decide=decide).items():
            took[case].append(ms)
    stored = owner.execute(
        "SELECT count(*) FROM hub.pull_record WHERE repo_id = %s AND number = 7 AND head_sha LIKE 'c%%'", (repo,)
    ).fetchone()
    assert stored == (2 * ROUNDS + 2,)  # both types per round and the warm-up's
    _report(figures, took)


def _timed(ops: Ops, body: dict[str, Any]) -> tuple[tuple[Any, ...], float]:
    """What H3f decided of one registration (`told`) and its time from the client's call to its answer in ms."""
    start = time.perf_counter()
    response = ops.register(body)
    took = (time.perf_counter() - start) * 1000
    assert response.status_code == 200, response.text
    return told(response.json()), took


def _measured_round(
    ops: Ops, owner: psycopg.Connection[Any], repo: Any, round_: int, *, decide: bool
) -> dict[str, float]:
    """The cases of one round (`CASES`, module docstring), in their order, each with its time in ms."""
    head = _head(round_)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = 7", (head, repo))
    (task, session), (other_task, other), (_ordinary, unrelated) = ops.session(), ops.session(), ops.session()
    start(ops, repo, task, head=head)
    start(ops, repo, other_task, type="security_review", head=head)
    # no row of the pull request: posted without a record, or refused while the record alone counts (`not_synced`)
    unkept = refused("not_synced") if decide else stored_none("not_kept")
    first = comment(ops, session, head_sha=head, dedupe=f"round-{round_}")
    second = comment(ops, session, head_sha=head, outcome="fail", findings=1)
    cases: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = [
        ("accepted", first, ALONE),
        ("accepted repeated", first, again(ALONE)),
        ("same comment", comment(ops, session, head_sha=head, dedupe=f"round-{round_}"), refused("release_recorded")),
        ("release_recorded", second, refused("release_recorded")),
        ("record_required", ops.request(session, TYPE), refused("record_required")),
        ("other type", comment(ops, other, head_sha=head, type="security_review"), ALONE),
        ("not_started", comment(ops, unrelated, head_sha=head), refused("not_started")),
        ("stale_head", comment(ops, unrelated, head_sha=_head(ROUNDS + 2)), refused("stale_head")),
        ("not_kept", comment(ops, unrelated, number=8, head_sha=head), unkept),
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
