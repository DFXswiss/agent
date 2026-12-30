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
from typing import Any, get_args
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import features
from agent_hub.coordinator import light
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import jobs, live, plan, store
from agent_hub.prflow.assessors import Unassessed
from agent_hub.prflow.facts import FactsAssessor
from agent_hub.prflow.plan import Assessment, Intent
from agent_hub.prflow.routes import Chain
from agent_hub.pulls.core_repos import CoreRepo
from tests.platform.hub.conftest import FixedClock

REPO = "invented-org/invented-core"
OTHER = "invented-org/invented-other"
HEAD = "a" * 40
NEXT = "b" * 40
ON = features.Switches("local", frozenset({features.HUB_PR_ORCHESTRATION}))
OFF = features.Switches("local", frozenset())
CHAINS = {REPO: Chain.of(["develop", "staging", "main"]), OTHER: Chain.of(["develop", "main"])}

Pool = ConnectionPool[psycopg.Connection[Any]]
REAL_CHAINS = jobs.chains
"""`jobs.chains` itself, kept before the autouse fixture replaces it with the invented chains."""


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every test starts a cycle with the default assessor and the invented chains."""
    jobs._after[0] = store.FIRST
    monkeypatch.setattr(jobs, "chains", lambda entries=None: CHAINS)
    shipped = jobs.ASSESSOR[0]
    jobs.ASSESSOR[0] = Unassessed()
    yield
    jobs.ASSESSOR[0] = shipped


def _context(pool: Pool, clock: FixedClock, switches: features.Switches = ON) -> Any:
    return SimpleNamespace(pool=pool, clock=clock, config=SimpleNamespace(features=switches))


def _repo(owner: psycopg.Connection[Any], name: str = REPO, *, listed: bool = True, org: UUID | None = None) -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), %s, 'ok', 60, false)",
        (repo, org or ORG, name, None if listed else datetime(2026, 11, 1, tzinfo=FIXED.tzinfo)),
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
    # the pull request and its facts belong to the organization of their repository
    found = owner.execute("SELECT org_id FROM hub.core_repo WHERE id = %s", (repo,)).fetchone()
    org = ORG if found is None else found[0]
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', true, %s, 'develop', 'feature', %s, %s, %s, %s,"
        " 'draft', true, false, false, %s, 'reconcile')",
        (uuid7(), org, repo, number, state, head, FIXED, FIXED, closed_at, FIXED),
    )
    if fork is not None:
        _facts(owner, repo, number, head, fork=fork, org=org)


def _facts(
    owner: psycopg.Connection[Any], repo: UUID, number: int, head: str, *, fork: bool, org: UUID | None = None
) -> None:
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s)"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        (repo, number, org or ORG, head, json.dumps({"fork": fork, "heavy_rows_v2": "success"}), FIXED, FIXED),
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
OTHER_ORG = UUID("01930000-0000-7000-8000-000000000002")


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


def _head_change(owner: psycopg.Connection[Any], repo: UUID, left: str, head: str, at: datetime) -> None:
    """The reader's move of #7 from `left` to `head`: its row and its `head` change, as `agent_hub.pulls.store` does."""
    _move(owner, repo, 7, head, at)
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, 7, %s, 'head', %s, %s, 'reconcile')",
        (uuid7(), ORG, repo, at, left, head),
    )
    _facts(owner, repo, 7, head, fork=False)


def _cancels(owner: psycopg.Connection[Any]) -> list[tuple[str, str]]:
    rows = owner.execute(
        "SELECT head_sha, detail->>'reason' FROM hub.core_pull_intent WHERE kind = 'ci_cancel' ORDER BY recorded_at, id"
    ).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


def test_a_head_the_branch_returns_to_and_leaves_again_is_cancelled_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """ADR-1661 section 8: the heads the pull request left come from the reader's `head` changes, so A, B, A, C cancels
    A twice - once per departure - and B once; a further pass records nothing twice."""
    repo = _repo(owner)
    third = "c" * 40
    _pull(owner, repo, 7)
    jobs.sweep(_context(hub_pool, clock))
    for minute, (left, head) in enumerate(((HEAD, NEXT), (NEXT, HEAD), (HEAD, third)), start=1):
        _head_change(owner, repo, left, head, FIXED + timedelta(minutes=minute))
        clock.advance(60)
        jobs.sweep(_context(hub_pool, clock))
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert (pull.view.left, pull.view.previous_head) == ((HEAD, NEXT, HEAD), HEAD)
    expected = [(HEAD, "head_moved"), (NEXT, "head_moved"), (HEAD, "head_moved")]
    assert _cancels(owner) == expected
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    assert _cancels(owner) == expected


def test_a_head_the_branch_returns_to_is_cancelled_when_the_pull_request_closes(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A, B, A and then closed: the close cancels A, although A's first departure was cancelled already."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    jobs.sweep(_context(hub_pool, clock))
    for minute, (left, head) in enumerate(((HEAD, NEXT), (NEXT, HEAD)), start=1):
        _head_change(owner, repo, left, head, FIXED + timedelta(minutes=minute))
        clock.advance(60)
        jobs.sweep(_context(hub_pool, clock))
    closed = FIXED + timedelta(minutes=3)
    owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s", (closed, repo))
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    jobs.sweep(_context(hub_pool, clock))
    assert _cancels(owner) == [(HEAD, "head_moved"), (NEXT, "head_moved"), (HEAD, "pull_closed")]


def test_the_view_keeps_the_newest_left_heads(owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The read is bounded: at most `LEFT_LIMIT` left heads, the newest, in the order the reader recorded them."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    heads = [f"{index:040x}" for index in range(1, 6)]
    for minute, (left, head) in enumerate(zip([HEAD, *heads[:-1]], heads, strict=True), start=1):
        _head_change(owner, repo, left, head, FIXED + timedelta(minutes=minute))
    monkeypatch.setattr(store, "LEFT_LIMIT", 3)
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    # the job never recorded anything of the pull request, so none of these departures is one it may cancel
    assert (pull.view.left, pull.view.previous_head) == (tuple(heads[1:4]), None)


def test_a_head_left_before_the_job_saw_the_pull_request_is_not_cancelled(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The first pass of a pull request whose last move is days old cancels nothing, nor does any later pass; a move
    after the job's first record is cancelled once."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    _head_change(owner, repo, NEXT, HEAD, FIXED - timedelta(days=3))
    jobs.sweep(_context(hub_pool, clock))
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    assert _cancels(owner) == []
    _head_change(owner, repo, HEAD, "c" * 40, FIXED + timedelta(minutes=2))
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    jobs.sweep(_context(hub_pool, clock))
    assert _cancels(owner) == [(HEAD, "head_moved")]


def test_a_recorded_head_is_cancelled_also_when_the_reader_stamped_its_move_earlier(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The reader stamps a change with the start of its read, the job an intent with the start of its pass: a move the
    reader commits after the job's first pass can carry an earlier time, and the head the job recorded is still
    cancelled once."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    jobs.sweep(_context(hub_pool, clock))
    _head_change(owner, repo, HEAD, NEXT, clock() - timedelta(seconds=1))
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    jobs.sweep(_context(hub_pool, clock))
    assert _cancels(owner) == [(HEAD, "head_moved")]


def test_a_reopen_cancels_no_departure_twice(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    """A to B (A cancelled), closed at B (B cancelled) and reopened at B: the departure from A is not cancelled again
    in the new open cycle."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    jobs.sweep(_context(hub_pool, clock))
    _head_change(owner, repo, HEAD, NEXT, FIXED + timedelta(minutes=1))
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    closed = FIXED + timedelta(minutes=2)
    owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s", (closed, repo))
    _change(owner, repo, "closed", "closed", closed)
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    owner.execute("UPDATE hub.core_pull SET state = 'open', closed_at = NULL WHERE repo_id = %s", (repo,))
    _change(owner, repo, "reopened", "open", closed + timedelta(minutes=1))
    clock.advance(60)
    jobs.sweep(_context(hub_pool, clock))
    jobs.sweep(_context(hub_pool, clock))
    assert _cancels(owner) == [(HEAD, "head_moved"), (NEXT, "pull_closed")]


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


@pytest.mark.parametrize("records", [True, False])
def test_with_records_the_pass_assesses_by_the_review_columns(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch, records: bool
) -> None:
    """Switch `records_decide` (docs/platform/pull-request-records.md, "The record decides"): the pass takes the shipped
    assessor of the hub's facts with its reviews from the review columns (`FactsAssessor.records`); off, as before - the
    shipped assessor follows the process switch, which is off here (`records_switch_unbound`), so it reads the
    statement from before the switch. Another assessor (the engine's, a test's) stays as it is. What is asserted is the
    assessor's effective choice (`FactsAssessor.recording`), not its field."""
    seen: list[bool] = []

    def assess(self: Any, connection: Any, pull: store.Pull) -> Assessment | None:
        seen.append(self.recording())
        return None

    monkeypatch.setattr(FactsAssessor, "assess", assess)
    _pull(owner, _repo(owner), 7)
    on = {features.HUB_PR_ORCHESTRATION, *([features.RECORDS_DECIDE] if records else [])}
    switches = features.Switches("local", frozenset(on))
    jobs.ASSESSOR[0] = FactsAssessor()
    jobs.sweep(_context(hub_pool, clock, switches))
    assert seen == [records]
    jobs.ASSESSOR[0] = Fixed()
    jobs._after[0] = store.FIRST
    jobs.sweep(_context(hub_pool, clock, switches))
    assert seen == [records]  # the other assessor was asked, not the facts' one


def test_review_orders_follow_the_assessment(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7)
    # just opened: an older one without a task gets its light checks before a review (`unled`)
    owner.execute("UPDATE hub.core_pull SET created_at = now() WHERE repo_id = %s", (repo,))
    jobs.ASSESSOR[0] = Fixed(review1="missing", review2="missing", light="missing")
    jobs.sweep(_context(hub_pool, clock))
    clock.advance(60)
    jobs.ASSESSOR[0] = Fixed(review2="missing", light="missing")
    jobs.sweep(_context(hub_pool, clock))
    assert [kind for kind, _, _ in _intents(owner)] == ["review_1", "status", "ci_dispatch", "status"]


class Available:
    """A writer the hub holds (`live.Writer`); the shadow job only asks whether it is there."""

    def available(self) -> bool:
        return True

    def write(self, write: Any) -> None:
        raise AssertionError("the shadow job never writes")


def _modes(owner: psycopg.Connection[Any]) -> list[tuple[str, str]]:
    rows = owner.execute("SELECT kind, mode FROM hub.core_pull_intent ORDER BY recorded_at, kind").fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


def test_intents_are_live_only_while_the_switch_is_on_and_the_writer_is_there(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1661 step 5: `prflow.live` carries out only `live` intents, so a pass records them only when it may."""
    live_on = features.Switches("local", frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}))
    _pull(owner, _repo(owner), 7)
    jobs.ASSESSOR[0] = Fixed(review2="missing", light="missing")
    jobs.sweep(_context(hub_pool, clock, live_on))
    assert {mode for _, mode in _modes(owner)} == {"shadow"}
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({ORG: Available()})])
    _pull(owner, _repo(owner, OTHER), 8)
    jobs.sweep(_context(hub_pool, clock, live_on))
    rows = owner.execute("SELECT number, mode FROM hub.core_pull_intent").fetchall()
    # what the pass without a writer recorded for 7 stands for no write: with the writer there it is planned `live`
    assert {(int(row[0]), str(row[1])) for row in rows} == {(7, "shadow"), (7, "live"), (8, "live")}


class Resting(Available):
    """A registered writer that is not ready (`live.OrgWriters.waits`)."""

    def available(self) -> bool:
        return False


def test_the_sweep_leaves_the_writes_of_a_writer_that_is_not_ready_to_the_next_pass(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before, such a pass recorded `shadow`, which nothing carries out: the write was lost for the head."""
    live_on = features.Switches("local", frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}))
    _pull(owner, _repo(owner), 7)
    jobs.ASSESSOR[0] = Fixed(review2="missing", light="missing")
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({ORG: Resting()})])
    jobs.sweep(_context(hub_pool, clock, live_on))
    assert _modes(owner) == []
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({ORG: Available()})])
    jobs._after[0] = store.FIRST
    jobs.sweep(_context(hub_pool, clock, live_on))
    assert _modes(owner) == [("ci_dispatch", "live"), ("status", "live")]


@pytest.mark.parametrize("environment", ["dev", "stg", "prd"])
def test_a_pull_request_is_live_only_where_its_own_organization_has_a_writer(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
    environment: str,
) -> None:
    """The same code in every environment (the owner's clarification of 2026-12-19): the shadow plans every pull
    request, and records `live` only those of an organization whose own writer the hub's start registered."""
    on = frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE})
    _pull(owner, _repo(owner), 7)
    _pull(owner, _repo(owner, OTHER, org=OTHER_ORG), 8)
    jobs.ASSESSOR[0] = Fixed(review2="missing", light="missing")
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({ORG: Available()})])
    jobs.sweep(_context(hub_pool, clock, features.Switches(environment, on)))
    rows = owner.execute("SELECT org_id, number, mode FROM hub.core_pull_intent").fetchall()
    assert {(row[0], int(row[1]), str(row[2])) for row in rows} == {(ORG, 7, "live"), (OTHER_ORG, 8, "shadow")}


def test_a_live_dispatch_counts_from_its_run_not_from_its_record(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A `live` intent counts from its run, whatever the outcome, or from its record once it can no longer run."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    jobs.ASSESSOR[0] = Fixed(review2="missing", light="missing")
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    with hub_pool.connection() as connection:
        decided = jobs.decide(
            connection, repo, 7, now=clock(), known=CHAINS, budget=10, assessor=jobs.ASSESSOR[0], mode=store.LIVE
        )
    assert decided[1] == 2
    assert store.read_done(owner, pull).dispatched_at is None
    key = owner.execute("SELECT key FROM hub.core_pull_intent WHERE kind = 'ci_dispatch'").fetchone()
    assert key is not None
    # not run yet: pending within the window, at its record once the window is over (it never runs then)
    recorded = clock()
    assert store.read_done(owner, pull, recorded).dispatched_at is None
    late = recorded + store.LIVE_WINDOW + timedelta(seconds=1)
    assert store.read_done(owner, pull, late).dispatched_at == recorded
    ran = recorded + timedelta(seconds=30)
    insert = "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)"
    owner.execute(insert, (uuid7(), ORG, key[0], "claimed", ran))
    # claimed and never recorded (the hub stopped after the call): carried out at its claim
    assert store.read_done(owner, pull).dispatched_at == ran
    owner.execute(insert, (uuid7(), ORG, key[0], "refused:github_502", ran + timedelta(seconds=2)))
    # a refused dispatch counts from its claim as well, so the recovery and the question to a person follow it; the
    # claim and the outcome are one intent, never two rows of it
    assert store.read_done(owner, pull).dispatched_at == ran
    assert store.read_done(owner, pull, late).dispatched_at == ran
    params = {"expired": None, "repo": repo, "number": 7, "heads": [HEAD], "org": ORG, "limit": store.KEYS_LIMIT}
    rows = owner.execute(store._DONE, params).fetchall()
    assert len(rows) == len({row[0] for row in rows})


TARGETS = ("platform-web", "platform-pr-check", "platform-runner", "test", "platform-web-e2e", "platform-static")
CHAIN = (
    "cancel older runs / test / platform-runner / platform-web / platform-web-e2e / platform-static / platform-pr-check"
)
CANCELLER = (*(f"cancel older runs ({target}) / nothing to run" for target in TARGETS), f"{CHAIN} / nothing to run")
"""The canceller's skipped runs on every head of DFXswiss/agent (ADR-957), as the reader keeps them: workflow
`ci cancel`, conclusion `skipped` - the six check runs of #2474 at e539dff8a, on which the record's start never
happened, and the one row of its chain (ADR-957, addendum "One canceller row"), seen on #2526 at 1bc6fda0."""


def _check(
    owner: psycopg.Connection[Any],
    repo: UUID,
    kind: str,
    workflow: str,
    name: str,
    *,
    status: str = "completed",
    conclusion: str | None = "skipped",
) -> None:
    """A check of `HEAD` as the reader keeps it (`hub.core_check`), with a GitHub ID of its own."""
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " (SELECT count(*) + 1 FROM hub.core_check), now())",
        (uuid7(), ORG, repo, HEAD, kind, workflow, name, status, conclusion),
    )


def _seen(owner: psycopg.Connection[Any], repo: UUID) -> bool:
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    return pull.light_seen


def _canceller(owner: psycopg.Connection[Any], repo: UUID) -> None:
    """The canceller's six skipped runs of `HEAD` with their check suite, and the hub's own status `agent/hub`."""
    for name in CANCELLER:
        _check(owner, repo, "check_run", "ci cancel", name)
    _check(owner, repo, "check_suite", "ci cancel", "ci cancel")
    _check(owner, repo, "status", "", "agent/hub", status="pending", conclusion=None)


def test_neither_the_cancellers_skipped_runs_nor_a_status_are_a_light_check(owner: psycopg.Connection[Any]) -> None:
    """#2474 at e539dff8a: every head of DFXswiss/agent carries the six skipped `cancel older runs (<target>) / nothing
    to run`; they, a skipped run of a light workflow, a run of another workflow, a check suite and a commit status (the
    hub's own `agent/hub` among them) are no run of the light checks, so the record still starts them
    (`plan.record_dispatch`) and a lost dispatch is still recovered."""
    repo = _repo(owner, "dfxswiss/agent")
    _pull(owner, repo, 7)
    assert not _seen(owner, repo)
    _canceller(owner, repo)
    _check(owner, repo, "check_run", "platform-static", "static")  # a light workflow's run that was skipped
    _check(owner, repo, "check_run", "agent-core DEV", "build", conclusion="success")  # another workflow's run
    # a light workflow's check suite is no run
    _check(owner, repo, "check_suite", "platform-pr-check", "platform-pr-check", status="queued", conclusion=None)
    assert not _seen(owner, repo)


@pytest.mark.parametrize(
    ("workflow", "name", "status", "conclusion"),
    [
        ("platform-pr-check", "check", "queued", None),
        ("platform-pr-check", "check", "completed", "success"),
        ("platform-static", "static", "in_progress", None),
        ("platform-static", "static", "completed", "failure"),
        ("platform-static", "static", "completed", "cancelled"),
    ],
)
def test_a_light_workflows_run_that_was_not_skipped_is_a_seen_light_check(
    owner: psycopg.Connection[Any], workflow: str, name: str, status: str, conclusion: str | None
) -> None:
    """A run of `platform-pr-check` or `platform-static` (`light.RUNS`) beside the canceller's skipped runs is a run of
    the light checks in every state but `skipped`."""
    repo = _repo(owner, "dfxswiss/agent")
    _pull(owner, repo, 7)
    _canceller(owner, repo)
    _check(owner, repo, "check_run", workflow, name, status=status, conclusion=conclusion)
    assert _seen(owner, repo)


def test_a_repository_without_known_light_runs_has_no_seen_light_check(owner: psycopg.Connection[Any]) -> None:
    """A repository whose light runs `light.RUNS` does not name: no run is taken for a light check's, so its start is
    recorded once per head instead of being held back on a guess."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    _check(owner, repo, "check_run", "platform-pr-check", "check", conclusion="success")
    assert not _seen(owner, repo)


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
    recorded = store.record_new

    def flaky(connection: Any, pull: store.Pull, intents: Any, now: datetime, mode: str) -> list[Any]:
        added = recorded(connection, pull, intents, now, mode)
        if pull.view.number == 7:
            raise RuntimeError("the write failed after the insert")
        return added

    monkeypatch.setattr(store, "record_new", flaky)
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


def test_a_full_pass_goes_on_after_its_last_pull_request_and_reads_no_ended_ones(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _repo(owner)
    for number in (7, 8, 9):
        _pull(owner, repo, number)
    _pull(owner, repo, 3, state="closed", closed_at=clock() - timedelta(minutes=5))
    first, ended = store.candidates(owner, 2, clock())
    assert (first, ended) == ([(repo, 7), (repo, 8)], [(repo, 3)])
    # a later position of the cycle: the open ones after it, and the closed ones only at the start of a cycle
    assert store.candidates(owner, 2, clock(), first[-1]) == ([(repo, 9)], [])


def test_an_intent_recorded_twice_is_new_only_once(owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7)
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    intent = Intent("status", "e" * 64, HEAD, {"description": "assessment_pending"})
    other = Intent("status", "f" * 64, HEAD, {"description": "review1_missing"})
    assert store.record_new(owner, pull, [intent], clock()) == [intent]
    assert store.record_new(owner, pull, [intent, other], clock()) == [other]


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
    recorded = store.record_new

    def spy(connection: Any, pull: store.Pull, intents: Any, now: datetime, mode: str) -> list[Any]:
        planned[-1].append(pull.view.number)
        return recorded(connection, pull, intents, now, mode)

    monkeypatch.setattr(store, "record_new", spy)
    for _ in range(4):
        planned.append([])
        jobs.sweep(_context(hub_pool, clock))
    assert planned == [[1, 3], [2], [], [1, 3]]


def test_what_was_recorded_reads_back_as_done(
    owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every field of `plan.Done` from the recorded rows of the head, and the head it left: a recorded intent counts as
    carried out when it was recorded (the shadow carries nothing out)."""
    repo = _repo(owner)
    _pull(owner, repo, 7, head=NEXT)
    # a running check run of a light workflow of the repository is a seen light check (`store.read_pull`)
    monkeypatch.setattr(light, "RUNS", {REPO: ("lint",)})
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'lint', 'lint', 'in_progress', 1, now())",
        (uuid7(), ORG, repo, NEXT),
    )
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


def _change(owner: psycopg.Connection[Any], repo: UUID, kind: str, value: str, at: datetime) -> None:
    """A row of the reader's change feed of #7, as `agent_hub.pulls.store` writes it."""
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'reconcile')",
        (uuid7(), ORG, repo, 7, at, kind, value),
    )


def _decide(pool: Pool, repo: UUID, now: datetime, assessor: Any) -> None:
    with pool.connection() as connection:
        jobs.decide(connection, repo, 7, now=now, known=CHAINS, budget=10, assessor=assessor)


def _kinds(owner: psycopg.Connection[Any], kind: str) -> list[dict[str, Any]]:
    return [detail for found, _, detail in _intents(owner, 7) if found == kind]


def test_a_pull_request_reopened_on_the_same_head_is_dispatched_and_cancelled_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """ADR-1661 section 8: the open cycle comes from the reader's `reopened` changes, so a pull request closed (its runs
    cancelled) and reopened on the same head gets a new dispatch and, closed again, a new cancel; what was dispatched
    in an earlier cycle is not this cycle's dispatch."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    owner.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", (repo,))
    missing = Fixed(light="missing")
    _decide(hub_pool, repo, FIXED, missing)
    assert [detail["cycle"] for detail in _kinds(owner, "ci_dispatch")] == ["0"]

    def close_and_reopen(cycle: int, at: datetime) -> None:
        owner.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s", (at, repo))
        _change(owner, repo, "closed", "closed", at)
        _decide(hub_pool, repo, at, missing)
        assert [detail["cycle"] for detail in _kinds(owner, "ci_cancel")] == [str(n) for n in range(cycle + 1)]
        owner.execute("UPDATE hub.core_pull SET state = 'open', closed_at = NULL WHERE repo_id = %s", (repo,))
        _change(owner, repo, "reopened", "open", at + timedelta(minutes=1))

    close_and_reopen(0, FIXED + timedelta(minutes=5))
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert pull.view.cycle == 1
    assert store.read_done(owner, pull).dispatched_at is None  # the dispatch of cycle 0 is not this cycle's
    _decide(hub_pool, repo, FIXED + timedelta(minutes=7), missing)
    assert [detail["cycle"] for detail in _kinds(owner, "ci_dispatch")] == ["0", "1"]
    assert store.read_done(owner, pull).dispatched_at == FIXED + timedelta(minutes=7)
    close_and_reopen(1, FIXED + timedelta(minutes=10))
    assert len(_kinds(owner, "ci_cancel")) == 2


def test_a_second_ready_click_on_a_held_head_is_held_back_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """ADR-1661 section 8: a recorded hold is not repeated until the reader showed the draft (`transition_shown`);
    once it has, a bot that takes the same held head out of draft again sends it back once more (a person's Ready ends
    the hold, so the assessment holds nothing then)."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    owner.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", (repo,))
    held = Fixed(holds=("draft_hold:held",))
    _decide(hub_pool, repo, FIXED, held)
    _decide(hub_pool, repo, FIXED + timedelta(minutes=1), held)  # the view still shows Ready: no second hold
    assert [detail["reason"] for detail in _kinds(owner, "draft_hold")] == ["draft_hold:held"]
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert store.read_done(owner, pull).transition_shown is False
    # the reader shows the draft, then the bot marks the pull request Ready again
    owner.execute("UPDATE hub.core_pull SET draft = true WHERE repo_id = %s", (repo,))
    _change(owner, repo, "draft", "true", FIXED + timedelta(minutes=2))
    shown = store.read_pull(owner, repo, 7)
    assert shown is not None
    assert store.read_done(owner, shown).transition_shown is True
    owner.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", (repo,))
    _change(owner, repo, "draft", "false", FIXED + timedelta(minutes=3))
    _decide(hub_pool, repo, FIXED + timedelta(minutes=4), held)
    assert len(_kinds(owner, "draft_hold")) == 2
    # a draft change from before the hold shows nothing of it
    again = store.read_pull(owner, repo, 7)
    assert again is not None
    assert store.read_done(owner, again).transition_shown is False


class Kept:
    """A writer of the live job that keeps every write."""

    def __init__(self) -> None:
        self.writes: list[live.Write] = []

    def available(self) -> bool:
        return True

    def write(self, write: live.Write) -> None:
        self.writes.append(write)


HELD = {"holds": ("draft_hold:held",), "send_back": True}
"""A person's hold that stands although a bot took the pull request out of draft (`facts.send_back`)."""


def _live(pool: Pool, repo: UUID, now: datetime, assessor: Any, waits: bool = False) -> None:
    """One decision while the organization's writer is registered; `waits` while it is not ready."""
    with pool.connection() as connection:
        jobs.decide(
            connection,
            repo,
            7,
            now=now,
            known=CHAINS,
            budget=10,
            assessor=assessor,
            mode=store.LIVE,
            waits=lambda _org: waits,
        )


def _ready_pull(owner: psycopg.Connection[Any]) -> UUID:
    """A pull request out of draft with the node ID the central reader keeps, so a hold could be written."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    owner.execute("UPDATE hub.core_pull SET draft = false, node_id = 'PR_node' WHERE repo_id = %s", (repo,))
    return repo


def test_the_planners_ready_is_a_record_while_the_hub_writes(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """`prflow.ready` alone writes a Ready, on auto-merge's or a session's decision: the planner reads neither the
    setting `off` of the pull request, the workgroup's switch nor the rule whose pull requests the hub marks ready."""
    repo = _repo(owner)
    _pull(owner, repo, 7)  # a draft every condition allows Ready for
    _live(hub_pool, repo, FIXED, Fixed())
    modes = dict(_modes(owner))
    assert (modes.pop("ready"), set(modes.values())) == ("shadow", {"live"})
    writer = Kept()
    assert live.run_pass(hub_pool, FIXED, live.OrgWriters({ORG: writer}), Fixed()) == {"done": 1}
    assert [write.kind for write in writer.writes] == ["status"]


def test_a_draft_hold_is_a_record_while_the_hub_writes(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Review 2 of #3240: a person may return the pull request to draft and mark it Ready while the hold is pending,
    and no write of it asks for that. The hub records the hold once and says it in its status alone."""
    repo = _ready_pull(owner)
    for minutes in (0, 1, 2):
        _live(hub_pool, repo, FIXED + timedelta(minutes=minutes), Fixed(**HELD))
    assert _modes(owner) == [("draft_hold", "shadow"), ("status", "live")]
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    done = store.read_done(owner, pull, FIXED + timedelta(minutes=2), live=True)
    assert (done.transitions, done.last_transition) == (1, "draft_hold")
    writer = Kept()
    at = FIXED + timedelta(minutes=2)
    assert live.run_pass(hub_pool, at, live.OrgWriters({ORG: writer}), Fixed(**HELD)) == {"done": 1}
    assert [write.kind for write in writer.writes] == ["status"]


def test_no_write_is_lost_while_the_registered_writer_is_not_ready(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Right after a restart: the writes stay unrecorded and are planned again, however long the writer needs; only the
    cancellation of a head the pull request left is recorded, since the next pass may no longer name that head, and the
    draft hold, which waits for no writer."""
    repo = _ready_pull(owner)
    for minutes in (0, 30, 90):  # longer than `LIVE_WINDOW`
        _live(hub_pool, repo, FIXED + timedelta(minutes=minutes), Fixed(**HELD), waits=True)
    assert _modes(owner) == [("draft_hold", "shadow")]
    later = FIXED + timedelta(minutes=91)
    _live(hub_pool, repo, later, Fixed(**HELD))
    assert _modes(owner) == [("draft_hold", "shadow"), ("status", "live")]
    writer = Kept()
    assert live.run_pass(hub_pool, later, live.OrgWriters({ORG: writer}), Fixed(**HELD)) == {"done": 1}
    _move(owner, repo, 7, NEXT, later + timedelta(minutes=1))
    _facts(owner, repo, 7, NEXT, fork=False)
    _live(hub_pool, repo, later + timedelta(minutes=2), Fixed(**HELD), waits=True)
    assert [(kind, head) for kind, head, _ in _intents(owner)][2:] == [("ci_cancel", HEAD), ("draft_hold", NEXT)]


def test_what_the_shadow_recorded_never_stands_for_a_live_write(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The activation: the head has its shadow records - a hold, its status, a hundred more statuses - and every write
    of the live job is planned anew, once; the shadow records stay as they are, and the hold stands."""
    repo = _ready_pull(owner)
    with hub_pool.connection() as connection:
        jobs.decide(connection, repo, 7, now=FIXED, known=CHAINS, budget=10, assessor=Fixed(**HELD))
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, 7, %s, 'status', lpad(to_hex(n), 64, '0'), 'shadow',"
        " jsonb_build_object('description', 'held:draft_hold:held'), %s FROM generate_series(1, 100) AS n",
        (ORG, repo, HEAD, FIXED),
    )
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    before = store.read_done(owner, pull, FIXED)
    assert (before.status_writes, before.last_transition) == (101, "draft_hold")
    live_now = store.read_done(owner, pull, FIXED, live=True)
    assert (live_now.status, live_now.status_writes) == (None, 0)
    assert (live_now.last_transition, live_now.transitions) == ("draft_hold", 1)
    for minutes in (1, 2):
        _live(hub_pool, repo, FIXED + timedelta(minutes=minutes), Fixed(**HELD))
    assert [kind for kind, mode in _modes(owner) if mode == "live"] == ["status"]
    assert len(_kinds(owner, "draft_hold")) == 1
    writer = Kept()
    at = FIXED + timedelta(minutes=2)
    assert live.run_pass(hub_pool, at, live.OrgWriters({ORG: writer}), Fixed(**HELD)) == {"done": 1}


def test_the_shadow_ready_still_counts_while_the_hub_writes(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7)
    with hub_pool.connection() as connection:
        jobs.decide(connection, repo, 7, now=FIXED, known=CHAINS, budget=10, assessor=Fixed())
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert store.read_done(owner, pull, FIXED, live=True).last_transition == "ready"
    _live(hub_pool, repo, FIXED + timedelta(minutes=1), Fixed())
    assert [kind for kind, _ in _modes(owner)].count("ready") == 1


def test_a_status_that_never_reached_github_is_planned_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The switch went off and on again: the `live` status expired unrun, so the head does not carry it."""
    repo = _ready_pull(owner)
    _live(hub_pool, repo, FIXED, Fixed(**HELD))
    late = FIXED + store.LIVE_WINDOW + timedelta(seconds=1)
    assert live.run_pass(hub_pool, late, live.OrgWriters({ORG: Kept()}), Fixed(**HELD)) == {}
    _live(hub_pool, repo, late, Fixed(**HELD))
    assert (len(_kinds(owner, "status")), len(_kinds(owner, "draft_hold"))) == (2, 1)


class Down(Kept):
    """A writer whose calls never leave the hub while `down`."""

    down = True

    def write(self, write: live.Write) -> None:
        if self.down:
            raise live.WriteRefused("timeout", unsent=True)
        super().write(write)


def test_an_outage_loses_no_write_and_records_a_bounded_number_of_attempts(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """GitHub cannot be reached for 18 hours: the start of the light checks and the status are planned again after a
    wait that grows to half an hour, more often than `plan.TRIES`, no recovery follows a start that never left the hub,
    and each is written once after the outage."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    named = {"fork": False, "merge_policy": {"config": {"lifecycle": {"light_workflows": [".github/workflows/a.yml"]}}}}
    owner.execute("UPDATE hub.core_pull_facts SET facts = %s WHERE repo_id = %s", (json.dumps(named), repo))
    missing = Fixed(light="missing", review2="missing")
    writer = Down()
    orgs = live.OrgWriters({ORG: writer})

    def both(minute: int) -> None:
        now = FIXED + timedelta(minutes=minute)
        _live(hub_pool, repo, now, missing)
        for _ in range(2):  # a write that never left the hub ends the pass
            live.run_pass(hub_pool, now, orgs, missing)

    for minute in (*range(60), *range(60, 18 * 60, 10)):
        both(minute)
    dispatches, statuses = len(_kinds(owner, "ci_dispatch")), len(_kinds(owner, "status"))
    assert plan.TRIES < dispatches <= 48
    assert plan.TRIES < statuses <= 48
    assert _kinds(owner, "ci_recover") == []
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    done = store.read_done(owner, pull, FIXED + timedelta(hours=18), live=True)
    assert (done.dispatched_at, done.status, done.status_unsent) == (None, None, done.status_writes)
    writer.down = False
    for minute in range(18 * 60, 18 * 60 + 40):
        both(minute)
    # the recovery follows the start that was sent, as for any head whose light checks stay missing
    assert sorted(write.kind for write in writer.writes if write.kind != "ci_recover") == ["ci_dispatch", "status"]


class Unclear(Kept):
    """A writer that does not know the result of the `lost` writes after the first."""

    def __init__(self, lost: int) -> None:
        super().__init__()
        self.lost = lost

    def write(self, write: live.Write) -> None:
        if self.writes and self.lost:
            self.lost -= 1
            raise live.WriteRefused("timeout")
        super().write(write)


@pytest.mark.parametrize(
    ("lost", "written", "recorded"),
    [(1, 2, 3), (1000, 1, 2 + plan.AGAIN_TRIES)],  # B alone was unclear; every write after the first is
)
def test_a_status_is_written_again_after_a_newer_one_that_may_have_arrived(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    *,
    lost: int,
    written: int,
    recorded: int,
) -> None:
    """A, then B whose result is unknown, then A again: GitHub may show B, so A is written once more, and the attempts
    end after `plan.AGAIN_TRIES` repeats also when none is ever confirmed."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    writer = Unclear(lost)
    orgs = live.OrgWriters({ORG: writer})
    for minute in range(120):
        now, found = FIXED + timedelta(minutes=minute), Fixed(review1="defects" if minute == 1 else "missing")
        _live(hub_pool, repo, now, found)
        live.run_pass(hub_pool, now, orgs, found)
    texts = [detail["description"] for detail in _kinds(owner, "status")]
    assert texts == ["review1_missing", "review1_defects", *["review1_missing"] * (recorded - 2)]
    assert [write.detail["description"] for write in writer.writes] == ["review1_missing"] * written
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    done = store.read_done(owner, pull, FIXED + timedelta(minutes=120), live=True)
    assert (done.status, done.status_unknown) == ("review1_missing", False)


def test_a_write_that_left_the_hub_ends_the_wait_of_the_ones_before(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The waits count the attempts in a row that never left the hub, of one kind and head."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    waits = []
    for minute, outcome in enumerate(("refused:unsent_timeout", "refused:unsent_timeout", "done", "refused:unsent_x")):
        at, key = FIXED + timedelta(minutes=minute), f"{minute:064x}"
        owner.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, 'status', %s, 'live', '{}', %s)",
            (uuid7(), ORG, repo, HEAD, key, at),
        )
        for found in ("claimed", outcome):
            owner.execute(live._RUN, (uuid7(), ORG, key, found, at))
        pull = store.read_pull(owner, repo, 7)
        assert pull is not None
        until = store.read_done(owner, pull, at, live=True).waits.get((HEAD, "status"))
        waits.append(None if until is None else (until - at) / timedelta(minutes=1))
        assert store.read_done(owner, pull, at).waits == {}  # only while the hub writes
    assert waits == [1, 2, None, 1]


def test_a_head_with_more_intents_than_the_limit_keeps_its_newest(
    owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`read_done` reads the newest `KEYS_LIMIT` intents of the head: the oldest beyond the limit drop out, never the
    newest status or transition."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    monkeypatch.setattr(store, "KEYS_LIMIT", 3)
    rows = [
        ("status", {"description": "oldest"}),
        ("ready", {}),
        ("status", {"description": "older"}),
        ("draft_hold", {"reason": "held"}),
        ("status", {"description": "newest"}),
    ]
    for index, (kind, detail) in enumerate(rows):
        owner.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, 'shadow', %s, %s)",
            (uuid7(), ORG, repo, HEAD, kind, f"{index:064x}", json.dumps(detail), FIXED + timedelta(minutes=index)),
        )
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    done = store.read_done(owner, pull)
    assert done.keys == frozenset(f"{index:064x}" for index in (2, 3, 4))
    assert (done.status, done.status_writes) == ("newest", 2)
    assert (done.last_transition, done.transitions) == ("draft_hold", 1)


@pytest.mark.parametrize("numbered", [True, False])
def test_a_start_that_left_the_window_is_never_planned_under_its_old_key(
    owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, *, numbered: bool
) -> None:
    """Review 2 of #3801: a head whose start ends `stale` again and again. Red before: once the first start was older
    than the newest `KEYS_LIMIT` intents, its key was planned again, which the unique key refuses for ever. Not
    `numbered`: the starts were recorded before they named their number (Review 2 of #3852)."""
    repo = _repo(owner)
    _pull(owner, repo, 7)
    monkeypatch.setattr(store, "KEYS_LIMIT", 3)
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assessment = Assessment(HEAD, "clean", "missing", "missing", ready_allowed=False, merge_allowed=False)
    keys = []
    for number in range(6):
        at = FIXED + timedelta(hours=number)
        done = store.read_done(owner, pull, at, records=True)
        intent = plan.record_dispatch(pull.view, CHAINS[REPO], HEAD, assessment, now=at, light_seen=False, done=done)
        assert intent is not None, number
        assert intent.detail.get(plan.TRY) == (str(number) if number else None)
        if not numbered:
            detail = {name: value for name, value in intent.detail.items() if name != plan.TRY}
            intent = Intent(intent.kind, intent.key, intent.head_sha, detail)
        assert store.record_new(owner, pull, [intent], at) == [intent], number
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, 'stale', %s)",
            (uuid7(), ORG, intent.key, at),
        )
        for other in range(3):  # what else the hub records for the head
            status = Intent("status", f"{number}{other}".zfill(64), HEAD, {"description": str(other)})
            store.record_new(owner, pull, [status], at + timedelta(minutes=1 + other))
        keys.append(intent.key)
    assert len(set(keys)) == 6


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


def test_the_table_takes_every_kind_of_the_planner(owner: psycopg.Connection[Any]) -> None:
    """The CHECK of `kind` names every intent of `plan.IntentKind`, `ci_approve` since hub migration
    `20261219092435_core_pull_intent_approve`."""
    repo = _repo(owner)
    kinds = get_args(plan.IntentKind)
    assert "ci_approve" in kinds
    for index, kind in enumerate(kinds):
        owner.execute(
            "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
            " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, 'shadow', '{}', now())",
            (uuid7(), ORG, repo, HEAD, kind, f"{index:064x}"),
        )
    assert {kind for kind, _, _ in _intents(owner)} == set(kinds)


@pytest.mark.parametrize(
    ("column", "value"),
    [("kind", "merge"), ("key", "x" * 64), ("mode", "act"), ("head_sha", "A" * 40), ("detail", '"text"')],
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
