"""U-HUB-prflow shadow: the job `prflow.shadow` end to end against a real PostgreSQL (ADR-1661 step 2;
`agent_hub.prflow.jobs`, `agent_hub.prflow.store`, `agent_hub.prflow.assessors`).

The reader's rows (`hub.core_repo`, `hub.core_pull`, `hub.core_pull_facts`) are seeded as the reader writes them;
the job plans with the pure planner and records into `hub.core_pull_intent`. Covered: the switch, idempotent passes, a
moved head and a closed pull request (revalidation against the reader's newest row), an unknown fork state, stale and
failing assessors, a pull request whose decision fails, repositories that are no longer listed or have no chain, a
recorded transition the view has not caught up with, and the writer's rights on the table.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import jobs, store
from agent_hub.prflow.assessors import Unassessed
from agent_hub.prflow.plan import Assessment
from agent_hub.prflow.routes import Chain
from agent_hub.pulls.core_repos import CoreRepo
from tests.platform.hub.conftest import FixedClock

REPO = "invented-org/invented-core"
OTHER = "invented-org/invented-other"
HEAD = "a" * 40
NEXT = "b" * 40
ON = features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION}))
OFF = features.Switches("dev", frozenset())
CHAINS = {REPO: Chain.of(["develop", "staging", "main"]), OTHER: Chain.of(["develop", "main"])}

Pool = ConnectionPool[psycopg.Connection[Any]]
REAL_CHAINS = jobs.chains
"""`jobs.chains` itself, kept before the autouse fixture replaces it with the invented chains."""


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every test starts a cycle with the default assessor and the invented chains."""
    jobs._after[0] = store.FIRST
    monkeypatch.setattr(jobs, "chains", lambda entries=None: CHAINS)
    jobs.ASSESSOR[0] = Unassessed()
    yield
    jobs.ASSESSOR[0] = Unassessed()


def _context(pool: Pool, clock: FixedClock, switches: features.Switches = ON) -> Any:
    return SimpleNamespace(pool=pool, clock=clock, config=SimpleNamespace(features=switches))


def _repo(owner: psycopg.Connection[Any], name: str = REPO, *, listed: bool = True) -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), %s, 'ok', 60, false)",
        (repo, ORG, name, None if listed else datetime(2026, 11, 1, tzinfo=FIXED.tzinfo)),
    )
    return repo


def _pull(
    owner: psycopg.Connection[Any],
    repo: UUID,
    number: int,
    *,
    head: str = HEAD,
    state: str = "open",
    closed_at: datetime | None = None,
    fork: bool | None = False,
) -> None:
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', true, %s, 'develop', 'feature', %s, %s, %s, %s,"
        " 'draft', true, false, false, %s, 'reconcile')",
        (uuid7(), ORG, repo, number, state, head, FIXED, FIXED, closed_at, FIXED),
    )
    if fork is not None:
        _facts(owner, repo, number, head, fork=fork)


def _facts(owner: psycopg.Connection[Any], repo: UUID, number: int, head: str, *, fork: bool) -> None:
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s)"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        (repo, number, ORG, head, json.dumps({"fork": fork}), FIXED, FIXED),
    )


def _move(owner: psycopg.Connection[Any], repo: UUID, number: int, head: str, at: datetime) -> None:
    owner.execute(
        "UPDATE hub.core_pull SET head_sha = %s, updated_at = %s WHERE repo_id = %s AND number = %s",
        (head, at, repo, number),
    )


def _intents(owner: psycopg.Connection[Any], number: int | None = None) -> list[tuple[str, str, dict[str, Any]]]:
    rows = owner.execute(
        "SELECT kind, head_sha, detail FROM hub.core_pull_intent"
        " WHERE (%s::integer IS NULL OR number = %s) ORDER BY recorded_at, kind, head_sha",
        (number, number),
    ).fetchall()
    return [(str(row[0]), str(row[1]), dict(row[2])) for row in rows]


FIXED = datetime.fromisoformat("2026-11-21T12:00:00.123+00:00")
ORG = UUID("01930000-0000-7000-8000-000000000001")


class Fixed:
    """An assessor that answers one assessment for every head it is given, or another head's when `stale`."""

    def __init__(self, **changes: Any) -> None:
        self.changes = changes
        self.stale = False

    def assess(self, connection: Any, pull: store.Pull) -> Assessment | None:
        head = NEXT if self.stale else pull.view.head_sha
        base = {
            "review1": "clean",
            "review2": "clean",
            "light": "passed",
            "ready_allowed": True,
            "merge_allowed": True,
        }
        return Assessment(head_sha=head, **{**base, **self.changes})


class Failing:
    def assess(self, connection: Any, pull: store.Pull) -> Assessment | None:
        raise RuntimeError("the decision engine is down")


class FailingSql:
    """An assessor whose own statement fails in the database: without a savepoint it would abort the transaction."""

    def assess(self, connection: Any, pull: store.Pull) -> Assessment | None:
        connection.execute("SELECT 1 / 0")
        return None


def test_off_the_job_reads_and_writes_nothing(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    _pull(owner, _repo(owner), 7)
    assert jobs.sweep(_context(hub_pool, clock, OFF)) == {}
    assert _intents(owner) == []


def test_unassessed_records_the_pending_status_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    _pull(owner, _repo(owner), 7)
    assert jobs.sweep(_context(hub_pool, clock)) == {"planned": 1, "recorded": 1}
    assert _intents(owner) == [("status", HEAD, {"description": "assessment_pending"})]
    assert jobs.sweep(_context(hub_pool, clock)) == {"planned": 1, "recorded": 0}
    assert len(_intents(owner)) == 1


def test_a_moved_head_cancels_the_head_it_left_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7)
    jobs.sweep(_context(hub_pool, clock))
    _move(owner, repo, 7, NEXT, FIXED + timedelta(minutes=1))
    _facts(owner, repo, 7, NEXT, fork=False)
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    jobs.sweep(_context(hub_pool, clock))
    kinds = [(kind, head) for kind, head, _ in _intents(owner)]
    assert kinds == [("status", HEAD), ("ci_cancel", HEAD), ("status", NEXT)]


def test_a_second_move_cancels_the_head_just_left_whatever_the_order_of_ids(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A pass records the cancellation of the left head and the new head's intents at the same instant; the previous
    head is never taken from that cancellation, so the second move still cancels the head it left."""
    repo = _repo(owner)
    third = "c" * 40
    _pull(owner, repo, 7, head=NEXT)
    for kind, head, ident in (("status", NEXT, UUID(int=1)), ("ci_cancel", HEAD, UUID(int=2))):
        owner.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, 'shadow', '{}', %s)",
            (ident, ORG, repo, head, kind, f"{ident.int:064x}", FIXED),
        )
    _move(owner, repo, 7, third, FIXED + timedelta(minutes=1))
    _facts(owner, repo, 7, third, fork=False)
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert pull.view.previous_head == NEXT
    jobs.sweep(_context(hub_pool, clock))
    assert ("ci_cancel", NEXT) in [(kind, head) for kind, head, _ in _intents(owner)]


def test_an_unknown_fork_state_cancels_nothing(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Without facts of exactly the new head the hub does not know it is no fork: nothing is cancelled on a guess."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    jobs.sweep(_context(hub_pool, clock))
    _move(owner, repo, 7, NEXT, FIXED + timedelta(minutes=1))
    jobs.sweep(_context(hub_pool, clock))
    assert [kind for kind, _, _ in _intents(owner)] == ["status", "status"]


def test_a_closed_pull_request_is_cancelled_once_within_the_window(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7, state="closed", closed_at=FIXED - timedelta(minutes=5))
    _pull(owner, repo, 8, state="merged", closed_at=FIXED - store.ENDED_WINDOW - timedelta(minutes=1))
    assert jobs.sweep(_context(hub_pool, clock)) == {"planned": 1, "recorded": 1}
    assert _intents(owner) == [("ci_cancel", HEAD, {"cycle": "0", "reason": "pull_closed"})]
    jobs.sweep(_context(hub_pool, clock))
    assert len(_intents(owner)) == 1


def test_an_assessment_plans_the_process_and_a_lagging_view_gets_no_second_ready(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Revalidation: the recorded `ready` counts as carried out; while the reader's row still shows a draft, no pass
    plans a second one."""
    _pull(owner, _repo(owner), 7)
    jobs.ASSESSOR[0] = Fixed()
    jobs.sweep(_context(hub_pool, clock))
    jobs.sweep(_context(hub_pool, clock))
    assert [kind for kind, _, _ in _intents(owner)] == ["ready", "status"]


def test_review_orders_follow_the_assessment(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    _pull(owner, _repo(owner), 7)
    jobs.ASSESSOR[0] = Fixed(review1="missing", review2="missing", light="missing")
    jobs.sweep(_context(hub_pool, clock))
    clock.advance(60)
    jobs.ASSESSOR[0] = Fixed(review2="missing", light="missing")
    jobs.sweep(_context(hub_pool, clock))
    assert [kind for kind, _, _ in _intents(owner)] == ["review_1", "status", "ci_dispatch", "status"]


def test_a_stale_assessment_is_dropped(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    _pull(owner, _repo(owner), 7)
    stale = Fixed()
    stale.stale = True
    jobs.ASSESSOR[0] = stale
    assert jobs.sweep(_context(hub_pool, clock)) == {"stale_assessment": 1, "recorded": 1}
    assert _intents(owner) == [("status", HEAD, {"description": "assessment_pending"})]


def test_a_failing_assessor_plans_only_what_needs_no_assessment(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7)
    _pull(owner, repo, 8)
    jobs.ASSESSOR[0] = Failing()
    assert jobs.sweep(_context(hub_pool, clock)) == {"assessor_failed": 2, "recorded": 2}
    assert {detail["description"] for _, _, detail in _intents(owner)} == {"assessment_pending"}


def test_an_assessor_failing_in_the_database_still_counts_as_none(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    _pull(owner, _repo(owner), 7)
    jobs.ASSESSOR[0] = FailingSql()
    assert jobs.sweep(_context(hub_pool, clock)) == {"assessor_failed": 1, "recorded": 1}
    assert _intents(owner) == [("status", HEAD, {"description": "assessment_pending"})]


def test_a_failing_decision_rolls_back_and_the_pass_goes_on(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7)
    _pull(owner, repo, 8)
    recorded = store.record

    def flaky(connection: Any, pull: store.Pull, intents: Any, now: datetime) -> int:
        added = recorded(connection, pull, intents, now)
        if pull.view.number == 7:
            raise RuntimeError("the write failed after the insert")
        return added

    monkeypatch.setattr(store, "record", flaky)
    assert jobs.sweep(_context(hub_pool, clock)) == {"failed": 1, "planned": 1, "recorded": 1}
    assert _intents(owner, 7) == []
    assert len(_intents(owner, 8)) == 1


def test_unlisted_and_unchained_repositories_are_skipped(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pull(owner, _repo(owner, "invented-org/unchained"), 7)
    _pull(owner, _repo(owner, OTHER), 8)
    assert jobs.sweep(_context(hub_pool, clock)) == {"planned": 1, "recorded": 1, "unchained": 1}
    gone = _repo(owner)
    _pull(owner, gone, 9)
    opened, _ = store.candidates(owner, 10, clock())
    owner.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", (gone,))
    with hub_pool.connection() as connection:
        assert jobs.decide(connection, gone, 9, now=clock(), known=CHAINS, budget=10, assessor=jobs.ASSESSOR[0]) == (
            "gone",
            0,
            0,
        )
    assert (gone, 9) in opened


def test_the_chains_come_from_the_core_repositories_by_name_and_by_alias() -> None:
    entries = (
        CoreRepo(repo="Invented-Org/Named", alias=None, branches=("develop", "main"), heavy_suites=()),
        CoreRepo(repo=None, alias="internal", branches=("main",), heavy_suites=()),
        CoreRepo(repo="invented-org/branchless", alias=None, branches=(), heavy_suites=()),
    )
    found = REAL_CHAINS(entries)
    assert found == {"invented-org/named": Chain.of(["develop", "main"]), "alias:internal": Chain.of(["main"])}
    shipped = REAL_CHAINS()
    assert shipped["dfxswiss/agent"] == Chain.of(["develop", "staging", "main"])


def test_a_repository_listed_by_its_alias_takes_the_alias_chain(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row of an alias entry carries the mapped name and the alias; the chain is found by the alias alone."""
    repo = _repo(owner, "invented-org/mapped-internal")
    owner.execute("UPDATE hub.core_repo SET alias = 'internal' WHERE id = %s", (repo,))
    _pull(owner, repo, 7)
    owner.execute("UPDATE hub.core_pull SET base = 'main' WHERE repo_id = %s", (repo,))
    monkeypatch.setattr(jobs, "chains", lambda entries=None: {"alias:internal": Chain.of(["main"])})
    jobs.ASSESSOR[0] = Fixed(review2="missing")
    assert jobs.sweep(_context(hub_pool, clock)) == {"planned": 1, "recorded": 2}
    assert [kind for kind, _, _ in _intents(owner)] == ["review_2", "status"]


def test_a_full_pass_goes_on_where_it_stopped_and_a_short_one_starts_a_new_cycle(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one pull request a pass: pass 1 plans #1 and the pull request closed within the hour, pass 2 goes on with
    #2 alone (no closed read in the middle of a cycle), pass 3 finds no open one after #2 and so is short, and pass 4
    starts a new cycle with #1 and the closed one again."""
    monkeypatch.setattr(jobs, "SWEEP_LIMIT", 1)
    repo = _repo(owner)
    _pull(owner, repo, 1)
    _pull(owner, repo, 2)
    _pull(owner, repo, 3, state="closed", closed_at=FIXED - timedelta(minutes=5))
    planned: list[list[int]] = []
    recorded = store.record

    def spy(connection: Any, pull: store.Pull, intents: Any, now: datetime) -> int:
        planned[-1].append(pull.view.number)
        return recorded(connection, pull, intents, now)

    monkeypatch.setattr(store, "record", spy)
    for _ in range(4):
        planned.append([])
        jobs.sweep(_context(hub_pool, clock))
    assert planned == [[1, 3], [2], [], [1, 3]]


def test_what_was_recorded_reads_back_as_done(owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    """Every field of `plan.Done` from the recorded rows of the head, and the head it left: a recorded intent counts as
    carried out when it was recorded (the shadow carries nothing out)."""
    repo = _repo(owner)
    _pull(owner, repo, 7, head=NEXT)
    owner.execute("UPDATE hub.core_pull SET ci = 'pending' WHERE repo_id = %s", (repo,))
    rows = [
        (HEAD, "status", {"description": "older head"}, 0),
        (NEXT, "ci_dispatch", {}, 1),
        (NEXT, "ci_recover", {}, 2),
        (NEXT, "ci_rerun", {}, 3),
        (NEXT, "ready", {}, 4),
        (NEXT, "draft_hold", {"reason": "hard_fail"}, 5),
        (NEXT, "status", {"description": "light_missing"}, 6),
        (NEXT, "status", {"description": "held:hard_fail"}, 7),
    ]
    for index, (head, kind, detail, minutes) in enumerate(rows):
        owner.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, 'shadow', %s, %s)",
            (uuid7(), ORG, repo, head, kind, f"{index:064x}", json.dumps(detail), FIXED + timedelta(minutes=minutes)),
        )
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert pull.view.previous_head == HEAD
    done = store.read_done(owner, pull)
    assert done.keys == frozenset(f"{index:064x}" for index in range(len(rows)))
    assert (done.dispatched_at, done.recovered, done.rerun_at) == (
        FIXED + timedelta(minutes=2),
        True,
        FIXED + timedelta(minutes=3),
    )
    assert (done.transitions, done.last_transition) == (2, "draft_hold")
    assert (done.status, done.status_writes, done.light_seen) == ("held:hard_fail", 2, True)


def test_a_head_without_records_reads_back_as_nothing_done(owner: psycopg.Connection[Any]) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7)
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    done = store.read_done(owner, pull)
    assert (done.keys, done.dispatched_at, done.recovered, done.rerun_at) == (frozenset(), None, False, None)
    assert (done.transitions, done.last_transition, done.status, done.status_writes, done.light_seen) == (
        0,
        None,
        None,
        0,
        False,
    )


def test_the_writer_may_only_read_and_insert(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]) -> None:
    repo = _repo(owner)
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, 7, %s, 'status', %s, 'shadow', '{}', now())",
        (uuid7(), ORG, repo, HEAD, "c" * 64),
    )
    for statement in ("UPDATE hub.core_pull_intent SET number = 8", "DELETE FROM hub.core_pull_intent"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(statement)


@pytest.mark.parametrize(
    ("column", "value"),
    [("kind", "merge"), ("key", "x" * 64), ("mode", "live"), ("head_sha", "A" * 40), ("detail", '"text"')],
)
def test_the_table_refuses_rows_out_of_form(owner: psycopg.Connection[Any], column: str, value: str) -> None:
    repo = _repo(owner)
    row = {"kind": "status", "key": "c" * 64, "mode": "shadow", "head_sha": HEAD, "detail": "{}", column: value}
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s, now())",
            (uuid7(), ORG, repo, row["head_sha"], row["kind"], row["key"], row["mode"], row["detail"]),
        )
