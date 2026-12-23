"""Check H3f of `POST /v1/device/operations` for the visual review record answers within 100 ms at a production-like
volume (the owner's rule for every Agent API endpoint, ADR-1191 section 6; docs/platform/pull-request-records.md, "The
visual review as a record").

The registration of a `review.verdict` with `visual_record` adds the statements of check H3f: the repository by its
name (`REPO`), the pull request's row held with the link of the session's task (`PULL_HELD`) and, for an accepted one,
the organization of the task, the pull request's row locked, the record and the pull request's `changed_at`
(`store.insert_visual`). A `github.comment` with `visual_comment` adds one statement while `records_decide` is on
(`REPO`), none while it is off. Measured in the test hub's own state (every feature on, so the record decides and the
comment is refused) on the volume of `test_review_records_timing` - `REPOS` repositories of `PULLS` pull requests, the
measured pull request with `BUSY_HEADS` earlier heads of review records and comments - and `VISUALS` visual review
records of every earlier head of the measured pull request.

Measured, `ROUNDS` times, each on a new head: an accepted visual record (`decides`), its repetition, the same verdict
under a new operation ID (`duplicate`), a later rejection of the same head, a record of an earlier head (`stale_head`),
one out of the rules (`visual_facts`), the visual review comment (`visual_recorded`) and a plain comment - every single
request from the client's call to its answer, and at the hub every request and every statement of the route held to
the bound (ADR-1191 section 2). Beside them, timed in the test's own call: the visual records of `PER_PASS` due heads
(`store.visual_of_heads`, the facts build) and the review columns with the carry (`review_columns.COLUMNS`) of the
measured pull request, each statement held to the bound. Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import json
import time
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import review_columns, visual_carry
from agent_hub.automerge.hubfacts import PER_PASS
from agent_hub.http import timing
from agent_hub.records import store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import DUPLICATE, REPO, refused, told
from tests.platform.hub.operations import test_review_records_timing as review_timing
from tests.platform.hub.operations.test_visual_records import (
    COMMENT_REFUSED,
    DECIDES,
    PLAIN,
    REVIEWED,
    visual_comment,
    visual_verdict,
)
from tests.platform.hub.quiet import quiet

ROUNDS = 20
VISUALS = 3
BOUND_MS = 100.0
ROUTE = "POST /v1/device/operations"
HISTORY = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,
  visual_base_sha, visual_result, visual_defects, visual_files, visual_digest)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 7, 'visual_review', lpad(to_hex(h), 40, '0'), gen_random_uuid(),
  gen_random_uuid(), %(now)s - make_interval(mins => h * 10 - k), lpad(to_hex(h + 1), 40, '0'), 'approved', 0, 3,
  repeat('e', 64)
FROM generate_series(1, {review_timing.BUSY_HEADS}) h CROSS JOIN generate_series(1, {VISUALS}) k
"""
"""`VISUALS` visual review records of every earlier head of the measured pull request."""
SEEDED = (*review_timing.SEEDED, "hub.core_pull_facts")
CASES = (
    "decides",
    "decides repeated",
    "duplicate",
    "rejection",
    "stale_head",
    "visual_facts",
    "visual comment",
    "plain comment",
)


def _head(round_: int) -> str:
    return f"c{round_:039x}"


@pytest.mark.timing
def test_every_registration_of_a_visual_record_stays_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    repo = review_timing._seed(owner, ops, task)
    owner.execute(HISTORY, {"org": ops.desk.org, "wg": ops.desk.wg, "repo": repo, "now": ops.hub.clock()})
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    quiet(migrated_db, *SEEDED)
    review_timing._round(owner, ops, repo, ROUNDS + 1)  # the warm-up, not measured
    assert _timed(ops, visual_verdict(ops, session, head_sha=_head(ROUNDS + 1)))[0] == DECIDES
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        review_timing._round(owner, ops, repo, round_)
        for case, ms in _measured_round(ops, session, round_).items():
            took[case].append(ms)
    _report(figures, took)
    _timed_statements(owner, ops, repo)


def _timed(ops: Ops, body: dict[str, Any]) -> tuple[tuple[Any, ...], float]:
    start = time.perf_counter()
    response = ops.register(body)
    took = (time.perf_counter() - start) * 1000
    assert response.status_code == 200, response.text
    return told(response.json()), took


def _measured_round(ops: Ops, session: str, round_: int) -> dict[str, float]:
    head = _head(round_)
    first = visual_verdict(ops, session, head_sha=head, dedupe=f"visual-{round_}")
    cases: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = [
        ("decides", first, DECIDES),
        ("decides repeated", first, (*DECIDES[:3], True)),
        ("duplicate", visual_verdict(ops, session, head_sha=head, dedupe=f"visual-{round_}"), DUPLICATE),
        ("rejection", visual_verdict(ops, session, head_sha=head, result="rejected", defects=1), DECIDES),
        ("stale_head", visual_verdict(ops, session, head_sha=_head(ROUNDS + 1)), refused("stale_head")),
        ("visual_facts", visual_verdict(ops, session, head_sha=head, base_sha=head), refused("visual_facts")),
        ("visual comment", visual_comment(ops, session), COMMENT_REFUSED),
        ("plain comment", ops.request(session, "github.comment"), PLAIN),
    ]
    took: dict[str, float] = {}
    for case, body, expected in cases:
        answer, ms = _timed(ops, body)
        assert answer == expected, case
        took[case] = ms
    return took


def _report(figures: timing.Timings, took: dict[str, list[float]]) -> None:
    snapshot = figures.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    hub = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == ROUTE)
    # the figures of the hub call inventory
    print(
        f"{ROUTE} visual ({REPO} #7, {review_timing.BUSY_HEADS} heads): slowest {hub * 1000:.1f} ms at the hub;"
        f" {sum(kept.count for kept in statements)} statements, the longest {longest.largest * 1000:.1f} ms"
        f" ({longest.shape.text[:150]!r})"
    )
    for case, found in took.items():
        median = sorted(found)[len(found) // 2]
        print(f"{case}: {len(found)} requests, slowest {max(found):.1f} ms, median {median:.1f}")
    assert snapshot.failures == 0
    assert hub * 1000 <= BOUND_MS, f"{ROUTE}: a request took {hub * 1000:.1f} ms at the hub"
    assert longest.largest * 1000 <= BOUND_MS, f"{ROUTE}: a statement over {BOUND_MS} ms: {longest}"
    slowest = max(max(found) for found in took.values())
    assert slowest <= BOUND_MS, f"a request took {slowest:.1f} ms ({took})"


def _timed_statements(owner: psycopg.Connection[Any], ops: Ops, repo: Any) -> None:
    """The visual records of `PER_PASS` due heads and the review columns with the carry, each run `ROUNDS` times."""
    pulls = [(repo, 7)] + [
        (row[0], row[1])
        for row in owner.execute(
            "SELECT repo_id, number FROM hub.core_pull WHERE org_id = %s AND repo_id <> %s ORDER BY repo_id, number"
            " LIMIT %s",
            (ops.desk.org, repo, PER_PASS - 1),
        ).fetchall()
    ]
    [found] = store.visual_of_heads(owner, [(repo, 7)])[(repo, 7)][:1]
    fact = json.dumps({visual_carry.KEY: [{"base": REVIEWED, "record": str(found.id)}]})
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'develop', %s, true, now(), now()) ON CONFLICT (repo_id, number)"
        " DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        (repo, ops.desk.org, found.head, fact),
    )
    columns = "SELECT " + review_columns.COLUMNS + " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = 7"
    took: dict[str, list[float]] = {"visual_of_heads": [], "review columns": []}
    for _ in range(ROUNDS):
        start = time.perf_counter()
        store.visual_of_heads(owner, pulls)
        took["visual_of_heads"].append((time.perf_counter() - start) * 1000)
        start = time.perf_counter()
        assert owner.execute(columns, (repo,)).fetchone() is not None
        took["review columns"].append((time.perf_counter() - start) * 1000)
    for name, found_ms in took.items():
        median = sorted(found_ms)[ROUNDS // 2]
        print(f"{name}: {len(found_ms)} runs, slowest {max(found_ms):.2f} ms, median {median:.2f}")
        assert max(found_ms) <= BOUND_MS, f"{name}: a statement took {max(found_ms):.1f} ms"
