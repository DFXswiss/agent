"""Check H3f for a release record of `POST /v1/device/operations` answers within 100 ms in every single call (the
owner's rule for every Agent API endpoint, ADR-1191 section 6; docs/platform/pull-request-records.md, kind `release`).

The registration of a `github.comment` with `release_record` adds the statements of check H3f
(`agent_hub.operations.release_records`): the repository by its name (`review_records.REPO`), the pull request's row
held with the link of the session's task (`release_records.PULL`), the probe of a release record of the type at the head
(`store.RELEASE_RECORDED`) and for an accepted one the record (`store.insert_record`: the task, the pull request's row,
`INSERT_RELEASE`). Both states with the switch on are measured - `records_decide` off (the comment is posted) and on
(the record alone counts) - since they run the same statements; a repetition reads what its registration decided with
the audit row it reads anyway.

The scene of the per-call proof (ADR-1191; no measurement at production's volume, the owner's decision of 2026-12-23):
`REPOS` coordinated core repositories of `PULLS` pull requests each, every pull request with `LINKS` links of tasks and
`HEADS` heads of two review records and two release records each; the measured release pull request with `BUSY_HEADS`
earlier heads of the same, `BUSY_LINKS` links of other tasks and the link of the session's task.

Measured, `ROUNDS` times, each on a new head of the measured pull request: an accepted record, its repetition, the same
comment under a new operation ID (`duplicate`), a second record of the same type and head (`release_recorded`), the
other type (accepted), a record of an earlier head (`stale_head`) and one of a pull request the hub keeps no row of
(`not_kept`, `not_synced` while the record alone counts: the same statements) - every single request through the hub
app, and at the hub (`agent_hub.http.timing`): every request and every statement of the route must hold the bound, no
percentile and no second round (ADR-1191 section 2). The test
prints the figures of the hub call inventory. Marked `timing`: CI runs it without coverage tracing (CONTRIBUTING,
"Tests marked `timing`")."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.features import Switches
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_release_records import (
    ALONE,
    DUPLICATE,
    POSTED,
    comment,
    refused,
    release_pull,
    stored_none,
    told,
)
from tests.platform.hub.operations.test_review_records import IN_ADDITION, REPO
from tests.platform.hub.operations.test_review_records_timing import LINKED, OTHERS
from tests.platform.hub.quiet import quiet

REPOS, PULLS, LINKS, HEADS = 5, 1000, 3, 3
BUSY_HEADS, BUSY_LINKS = 300, 200
ROUNDS = 20
BOUND_MS = 100.0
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
SEEDED = ("hub.core_repo", "hub.core_pull", "hub.core_pull_task", "hub.pull_record")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""
ANALYZED = "ANALYZE " + ", ".join(SEEDED)
CASES = (
    "accepted",
    "accepted repeated",
    "duplicate",
    "release_recorded",
    "other type",
    "stale_head",
    "not_kept",
)


def _head(round_: int) -> str:
    """The head of round `round_` of the measured pull request: none of the seeded ones."""
    return f"c{round_:039x}"


def _seed(owner: psycopg.Connection[Any], ops: Ops, task: str) -> Any:
    """The scene (module docstring) and the measured release pull request #7 of `REPO`, linked to `task`."""
    repo = release_pull(ops, task)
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


@pytest.mark.timing
@pytest.mark.parametrize("switches", [IN_ADDITION, None], ids=["records-in-addition", "records-decide"])
def test_every_registration_of_a_release_record_stays_below_100_ms(
    ops: Ops,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    switches: Switches | None,
) -> None:
    accepted = POSTED if switches is not None else ALONE
    task, session = ops.session()
    repo = _seed(owner, ops, task)
    quiet(migrated_db, *SEEDED)
    move = "UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = 7"
    # the warm-up, not measured: one accepted record on a head of its own
    owner.execute(move, (_head(ROUNDS + 1), repo))
    assert _timed(ops, comment(ops, session, head_sha=_head(ROUNDS + 1)))[0] == accepted
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        owner.execute(move, (_head(round_), repo))
        for case, ms in _measured_round(ops, session, round_, accepted).items():
            took[case].append(ms)
    stored = owner.execute(
        "SELECT count(*) FROM hub.pull_record WHERE repo_id = %s AND number = 7 AND head_sha LIKE 'c%%'", (repo,)
    ).fetchone()
    assert stored == (2 * ROUNDS + 1,)  # both types per round and the warm-up's
    _report(figures, took)


def _timed(ops: Ops, body: dict[str, Any]) -> tuple[tuple[Any, ...], float]:
    """What H3f decided of one registration (`told`) and its time from the client's call to its answer in ms."""
    start = time.perf_counter()
    response = ops.register(body)
    took = (time.perf_counter() - start) * 1000
    assert response.status_code == 200, response.text
    return told(response.json()), took


def _measured_round(ops: Ops, session: str, round_: int, accepted: tuple[Any, ...]) -> dict[str, float]:
    """The cases of one round (`CASES`, module docstring), in their order, each with its time in ms."""
    head = _head(round_)
    # no row of the pull request: posted without a record, or refused while the record alone counts (`not_synced`)
    unkept = stored_none("not_kept") if accepted == POSTED else refused("not_synced")
    first = comment(ops, session, head_sha=head, dedupe=f"round-{round_}")
    second = comment(ops, session, head_sha=head, outcome="fail", findings=1)
    cases: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = [
        ("accepted", first, accepted),
        ("accepted repeated", first, (*accepted[:3], True)),
        ("duplicate", comment(ops, session, head_sha=head, dedupe=f"round-{round_}"), DUPLICATE),
        ("release_recorded", second, refused("release_recorded")),
        ("other type", comment(ops, session, head_sha=head, type="security_review"), accepted),
        ("stale_head", comment(ops, session, head_sha=_head(ROUNDS + 1)), refused("stale_head")),
        ("not_kept", comment(ops, session, number=8, head_sha=head), unkept),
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
