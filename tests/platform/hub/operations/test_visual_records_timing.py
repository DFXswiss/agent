"""Check H3f of `POST /v1/device/operations` for the visual review record answers every single request within the
maximum (the owner's rule for every Agent API endpoint, ADR-1191 section 6; docs/platform/pull-request-records.md, "The
visual review as a record").

The registration of a `review.verdict` with `visual_record` adds the statements of check H3f: the repository by its
name (`REPO`), the pull request's row held with the link of the session's task (`PULL_HELD`) and, for an accepted one,
the organization of the task, the pull request's row locked, the record and the pull request's `changed_at`
(`store.insert_visual`). A `github.comment` with `visual_comment` adds one statement while `records_decide` is on
(`REPO`), none while it is off. Measured in the test hub's own state (every feature on, so the record decides and the
comment is refused) on the scene of `test_review_records.seed`: no volume is seeded, by the owner's decision of
2026-12-23 that the records need no measurement at production's volume (docs/platform/pull-request-records.md, "The one
activation"); the plans are held to their indexes by `tests/platform/hub/automerge/test_visual_carry.py`.

Measured, `ROUNDS` times, each on a new head: an accepted visual record (`decides`), its repetition, the same verdict
under a new operation ID (`duplicate`), a later rejection of the same head, a record of an earlier head, which
waits for the reader's next reconciliation (`503`, ADR-4405) and is `stale_head` after it,
one out of the rules (`visual_facts`), the visual review comment (`visual_recorded`) and a plain comment - every single
request from the client's call to its answer, and at the hub every request and every statement of the route held to
the bound (ADR-1191 section 2). Beside them, timed in the test's own call: the visual records of the measured pull
request's head (`store.visual_of_heads`, the facts build) and its review columns with the carry and the auto-merge
classes their records confirm and the time of the Review 1 record of the head, which ends a person's draft hold
(`review_columns.COLUMNS`, #2425), each statement held to the bound. Marked `timing`: it
runs only in a measuring run."""

from __future__ import annotations

import json
import time
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import review_columns, visual_carry
from agent_hub.http import maximum, timing
from agent_hub.records import store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import DUPLICATE, PLAIN, REPO, refused, seed, told
from tests.platform.hub.operations.test_review_records_timing import another_head
from tests.platform.hub.operations.test_visual_records import (
    COMMENT_REFUSED,
    DECIDES,
    REVIEWED,
    visual_comment,
    visual_verdict,
)
from tests.platform.hub.quiet import quiet

ROUNDS = 20
BOUND_MS = maximum.of_ms("POST /v1/device/operations")
ROUTE = "POST /v1/device/operations"
SEEDED = ("hub.core_repo", "hub.core_pull", "hub.core_pull_task", "hub.pull_record")
"""The tables the scene fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""
CASES = (
    "decides",
    "decides repeated",
    "duplicate",
    "rejection",
    "stale_head waits",
    "stale_head",
    "visual_facts",
    "visual comment",
    "plain comment",
)


def _head(round_: int) -> str:
    return f"c{round_:039x}"


def _round(owner: psycopg.Connection[Any], repo: Any, round_: int) -> None:
    """The measured pull request moves to the round's head (not measured)."""
    owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s AND number = 7", (_head(round_), repo))


@pytest.mark.timing
def test_every_registration_of_a_visual_record_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = ops.session()
    repo = seed(ops, task)
    quiet(migrated_db, *SEEDED)
    _round(owner, repo, ROUNDS + 1)  # the warm-up, not measured
    assert _timed(ops, visual_verdict(ops, session, head_sha=_head(ROUNDS + 1)))[0] == DECIDES
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    took: dict[str, list[float]] = {case: [] for case in CASES}
    for round_ in range(ROUNDS):
        _round(owner, repo, round_)
        for case, ms in _measured_round(ops, session, round_, owner, repo).items():
            took[case].append(ms)
    _report(figures, took)
    _timed_statements(owner, ops, repo)


def _timed(ops: Ops, body: dict[str, Any]) -> tuple[tuple[Any, ...], float]:
    start = time.perf_counter()
    response = ops.register(body)
    took = (time.perf_counter() - start) * 1000
    assert response.status_code == 200, response.text
    return told(response.json()), took


def _measured_round(ops: Ops, session: str, round_: int, owner: psycopg.Connection[Any], repo: Any) -> dict[str, float]:
    head = _head(round_)
    first = visual_verdict(ops, session, head_sha=head, dedupe=f"visual-{round_}")
    cases: list[tuple[str, dict[str, Any], tuple[Any, ...]]] = [
        ("decides", first, DECIDES),
        ("decides repeated", first, (*DECIDES[:3], True)),
        ("duplicate", visual_verdict(ops, session, head_sha=head, dedupe=f"visual-{round_}"), DUPLICATE),
        ("rejection", visual_verdict(ops, session, head_sha=head, result="rejected", defects=1), DECIDES),
        ("visual_facts", visual_verdict(ops, session, head_sha=head, base_sha=head), refused("visual_facts")),
        ("visual comment", visual_comment(ops, session), COMMENT_REFUSED),
        ("plain comment", ops.request(session, "github.comment"), PLAIN),
    ]
    took: dict[str, float] = {}
    for case, body, expected in cases:
        answer, ms = _timed(ops, body)
        assert answer == expected, case
        took[case] = ms
    earlier = visual_verdict(ops, session, head_sha=_head(ROUNDS + 1))
    return {**took, **another_head(ops, earlier, owner, repo)}


def _report(figures: timing.Timings, took: dict[str, list[float]]) -> None:
    snapshot = figures.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner == ROUTE]
    longest = max(statements, key=lambda kept: kept.largest)
    hub = max(found.largest for found in snapshot.routes if f"{found.method} {found.route}" == ROUTE)
    # the figures of the hub call inventory
    print(
        f"{ROUTE} visual ({REPO} #7): slowest {hub * 1000:.1f} ms at the hub;"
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
    """The visual records of the measured head and the review columns with the carry, the classes and the time of the
    Review 1 record of the head, each run `ROUNDS` times."""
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
        store.visual_of_heads(owner, [(repo, 7)])
        took["visual_of_heads"].append((time.perf_counter() - start) * 1000)
        start = time.perf_counter()
        found_row = owner.execute(columns, (repo,)).fetchone()
        assert found_row is not None
        assert len(found_row) == review_columns.COUNT
        took["review columns"].append((time.perf_counter() - start) * 1000)
    for name, found_ms in took.items():
        median = sorted(found_ms)[ROUNDS // 2]
        print(f"{name}: {len(found_ms)} runs, slowest {max(found_ms):.2f} ms, median {median:.2f}")
        assert max(found_ms) <= BOUND_MS, f"{name}: a statement took {max(found_ms):.1f} ms"
