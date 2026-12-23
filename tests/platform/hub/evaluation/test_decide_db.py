"""U-HUB-evaluation on PostgreSQL (KONZEPT E-93 points 4 to 6, ADR-1869 part 1): the job `evaluation.decide` with a
real pool on the migrated schema - the stored rows of open pull requests with and without kept facts, the verdict CHECK
on real data, the hub-wide gate `merge_criteria`, a history version on a verdict change and none on a pass that changes
only the times, and the end batch on a pull request that is no longer open.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.features import E93_AGENT_DB_AUTHORITY, MERGE_CRITERIA_HUB, MERGE_EXECUTOR, RECORDS_DECIDE, Switches
from agent_hub.mergepolicy import engine
from agent_hub.mergepolicy.inputs import KEY, config_subset
from agent_hub.merging import freeze
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.mergepolicy.corpus import HEAD, NOW, REPOS, feature_facts

APP = REPOS[1]
ORG = UUID("01930000-0000-7000-8000-000000000002")
OPEN_WITH_FACTS, OPEN_WITHOUT, CLOSED = 7, 8, 9
ALL_ON = (E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB)


@pytest.fixture(autouse=True)
def fresh_position() -> Iterator[None]:
    decide._after[0] = decide.FIRST
    yield
    decide._after[0] = decide.FIRST


def _facts() -> dict[str, Any]:
    facts = feature_facts(APP, change_class="tests")
    data = dataclasses.asdict(facts)
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    data["head_at"] = format_time(facts.head_at)
    data["merge_methods"] = list(facts.merge_methods or ())
    data[KEY] = {"config": config_subset(APP.config()), "release_gate": None}
    return data


def _seed(owner: psycopg.Connection[Any]) -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, %s, 'ok', 60, false)",
        (repo, ORG, APP.name.lower(), NOW - timedelta(days=1)),  # the reader keeps the name in lower case
    )
    for number, state in ((OPEN_WITH_FACTS, "open"), (OPEN_WITHOUT, "open"), (CLOSED, "closed")):
        owner.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
            " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', false, %s, 'develop', 'feature/x', %s, %s, %s,"
            " %s, 'merge_ready', true, true, false, %s, 'reconcile')",
            (
                uuid7(),
                ORG,
                repo,
                number,
                state,
                HEAD,
                NOW - timedelta(hours=2),
                NOW - timedelta(hours=2),
                None if state == "open" else NOW - timedelta(hours=1),
                NOW - timedelta(minutes=5),
            ),
        )
    # the trigger `core_pull_changed` sets `changed_at` from `read_at`; the facts were built after it
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s)",
        (repo, OPEN_WITH_FACTS, ORG, HEAD, Jsonb(_facts()), NOW - timedelta(minutes=1), NOW - timedelta(minutes=1)),
    )
    # a decision of the pull request that closed since, still live
    owner.execute(
        "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, verdict, blockers, rule_version,"
        " assessed_at) VALUES (%s, %s, %s, %s, 'blocked', '{review2}', %s, %s)",
        (repo, CLOSED, ORG, HEAD, engine.VERSION, NOW - timedelta(hours=3)),
    )
    return repo


def _context(pool: Any, clock: FixedClock, *features: str) -> Any:
    switches = Switches("dev", frozenset(features))
    return SimpleNamespace(config=SimpleNamespace(features=switches), pool=pool, clock=clock)


def _rows(owner: psycopg.Connection[Any], repo: UUID) -> dict[int, tuple[Any, ...]]:
    found = owner.execute(
        "SELECT number, head_sha, assessed_sha, verdict, blockers, rule_version, assessed_at, facts_built_at"
        " FROM hub.core_pull_decision WHERE repo_id = %s",
        (repo,),
    ).fetchall()
    return {int(row[0]): tuple(row[1:]) for row in found}


def _versions(owner: psycopg.Connection[Any], number: int) -> int:
    row = owner.execute(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull_decision'"
        " AND (row_key ->> 'number')::integer = %s",
        (number,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _changed_at(owner: psycopg.Connection[Any], repo: UUID) -> Any:
    row = owner.execute(
        "SELECT changed_at FROM hub.core_pull WHERE repo_id = %s AND number = %s", (repo, OPEN_WITH_FACTS)
    ).fetchone()
    assert row is not None
    return row[0]


def _write(connection: psycopg.Connection[Any], repo: UUID, computed: tuple[Any, ...]) -> int:
    """`decide._WRITE_GUARDED` (the switch `records_decide` on) of one computation (`computed`: head, assessed head,
    verdict, blockers, the facts' build time and the pull request's `changed_at` it read); the rows it wrote."""
    head, assessed, verdict, blockers, built, changed = computed
    params = (repo, OPEN_WITH_FACTS, ORG, head, assessed, verdict, blockers, engine.VERSION, NOW, built, changed)
    return int(connection.execute(decide._WRITE_GUARDED, params).rowcount)


def _waiting(watch: psycopg.Connection[Any], backend: list[int]) -> None:
    """Wait until the backend in `backend` waits on a lock (`pg_stat_activity.wait_event_type` `Lock`; `watch` is of
    the same role, so it sees the wait); fails when it never waits within ten seconds. Each look is a transaction of its
    own: the activity a transaction reads is a snapshot taken at its first read."""
    deadline = time.monotonic() + 10.0
    while True:
        if backend:
            with watch.transaction():
                found = watch.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (backend[0],))
                row = found.fetchone()
            if row is not None and row[0] == "Lock":
                return
        assert time.monotonic() < deadline, "the older write never waited on the lock of the newer one"
        time.sleep(0.005)


def test_an_older_write_that_waited_on_the_lock_of_a_newer_one_writes_nothing(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """ADR-2363 under READ COMMITTED with two writers: the older computation's statement starts before the push, so
    its snapshot still finds its inputs current (the join of the inputs matches), and it waits on the decision row
    that the newer computation holds. The push commits, the newer decision is written and commits; the older statement
    then reads the conflicting row at its newest version, whose times are newer than its own, and writes nothing."""
    repo = _seed(owner)
    built = NOW - timedelta(minutes=1)
    older: tuple[Any, ...] = (HEAD, HEAD, "merge", [], built, _changed_at(owner, repo))
    assert _write(owner, repo, older) == 1  # the decision of the inputs before the push is stored
    backend: list[int] = []
    wrote: list[int] = []

    def write_older() -> None:
        with hub_pool.connection() as connection:
            backend.append(int(connection.info.backend_pid))
            wrote.append(_write(connection, repo, older))

    with hub_pool.connection() as newer, hub_pool.connection() as watch:
        with newer.transaction():
            newer.execute(  # the newer computation holds the decision row from here to its commit
                "SELECT 1 FROM hub.core_pull_decision WHERE repo_id = %s AND number = %s FOR UPDATE",
                (repo, OPEN_WITH_FACTS),
            )
            thread = threading.Thread(target=write_older)
            thread.start()
            _waiting(watch, backend)  # its snapshot is taken: it saw the inputs before the push
            owner.execute(  # the push commits while the older statement waits
                "UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE repo_id = %s AND number = %s",
                ("b" * 40, NOW, repo, OPEN_WITH_FACTS),
            )
            assert _write(newer, repo, ("b" * 40, None, "unknown", ["facts"], built, _changed_at(owner, repo))) == 1
        thread.join(timeout=10.0)
    assert not thread.is_alive()
    assert wrote == [0]
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == ("b" * 40, None, "unknown", ["facts"])


def _set_freeze(connection: psycopg.Connection[Any], frozen: bool) -> None:
    connection.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
        (ORG, frozen, ORG, NOW),
    )


@pytest.mark.parametrize("freezing", [True, False])
def test_a_change_of_the_freeze_waits_for_the_decision_computed_on_the_state_before_it(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], freezing: bool
) -> None:
    """ADR-2363 (Review 2): the same head and unchanged facts, so only the freeze differs between two computations. The
    older one reads the state before the change and holds the freeze lock shared until its commit; the change (a
    freeze, or a thaw) writes its row and then waits on the lock (`freeze.LOCK`, as `freeze.put` takes it) for that
    commit. A newer computation after the change reads the new state, and its decision is the one stored: the older
    decision can never be written after it."""
    repo = _seed(owner)
    _set_freeze(owner, not freezing)  # the state before: thawed for a freeze, frozen for a thaw
    switches = Switches("dev", frozenset((*ALL_ON, RECORDS_DECIDE)))
    backend: list[int] = []
    changed: list[bool] = []

    def change() -> None:  # the freeze route's change: its write, then the lock, held to its commit
        with hub_pool.connection() as connection, connection.transaction():
            backend.append(int(connection.info.backend_pid))
            connection.execute("UPDATE hub.merge_freeze SET frozen = %s WHERE org_id = %s", (freezing, ORG))
            connection.execute(freeze.LOCK, (ORG,))
        changed.append(True)

    with hub_pool.connection() as older, hub_pool.connection() as watch:
        with older.transaction():
            before = decide.decided(older, repo, OPEN_WITH_FACTS, NOW, switches)
            thread = threading.Thread(target=change)
            thread.start()
            _waiting(watch, backend)  # the change waits for the older decision's commit
            assert changed == []
        thread.join(timeout=10.0)
    assert not thread.is_alive()
    assert changed == [True]
    assert before is not None
    assert before.stored is True
    assert (before.blockers[:1] == (decide.FROZEN,)) is not freezing  # computed on the state before the change
    with hub_pool.connection() as newer, newer.transaction():
        after = decide.decided(newer, repo, OPEN_WITH_FACTS, NOW + timedelta(seconds=30), switches)
    assert after is not None
    assert after.stored is True
    assert (after.blockers[:1] == (decide.FROZEN,)) is freezing
    kept = _rows(owner, repo)[OPEN_WITH_FACTS]
    assert (kept[3][:1] == [decide.FROZEN]) is freezing  # the newer state's decision is the stored one
    assert kept[5] == NOW + timedelta(seconds=30)


@pytest.mark.parametrize("column", ["source_changed_at", "facts_built_at"])
def test_a_write_never_replaces_a_stored_decision_of_newer_times(owner: psycopg.Connection[Any], column: str) -> None:
    """ADR-2363: the guard on the stored decision's own times alone, while the join of the inputs matches. A stored
    decision whose time `column` is newer than the one the write read is kept (`rowcount` 0); a stored time of NULL is
    no bound, and the same inputs again still write."""
    repo = _seed(owner)
    current: tuple[Any, ...] = (HEAD, HEAD, "merge", [], NOW - timedelta(minutes=1), _changed_at(owner, repo))
    assert _write(owner, repo, current) == 1
    newer = sql.SQL("UPDATE hub.core_pull_decision SET {column} = {column} + interval '1 second'").format(
        column=sql.Identifier(column)
    )
    owner.execute(newer + sql.SQL(" WHERE repo_id = %s AND number = %s"), (repo, OPEN_WITH_FACTS))
    assert _write(owner, repo, current) == 0
    unbound = sql.SQL("UPDATE hub.core_pull_decision SET {column} = NULL").format(column=sql.Identifier(column))
    owner.execute(unbound + sql.SQL(" WHERE repo_id = %s AND number = %s"), (repo, OPEN_WITH_FACTS))
    assert _write(owner, repo, current) == 1
    assert _write(owner, repo, current) == 1


@pytest.mark.parametrize("newer_first", [False, True])
def test_an_older_computation_never_replaces_the_decision_of_a_newer_one(
    owner: psycopg.Connection[Any], newer_first: bool
) -> None:
    """ADR-2363: two computations of the same pull request, one on the inputs before a push (its head, `changed_at`
    and the facts' build time) and one after it, write in either order; the decision of the newer inputs stays. A
    write of the older computation after the newer one writes nothing (`rowcount` 0), and so does any write whose
    inputs are no longer the pull request's current ones."""
    repo = _seed(owner)
    built = NOW - timedelta(minutes=1)
    older: tuple[Any, ...] = (HEAD, HEAD, "merge", [], built, _changed_at(owner, repo))
    if not newer_first:
        assert _write(owner, repo, older) == 1  # its inputs were current when it wrote
    owner.execute(  # the push: a new head, read now (the trigger `core_pull_changed` moves `changed_at`)
        "UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE repo_id = %s AND number = %s",
        ("b" * 40, NOW, repo, OPEN_WITH_FACTS),
    )
    newer = ("b" * 40, None, "unknown", ["facts"], built, _changed_at(owner, repo))
    assert newer[5] != older[5]
    assert _write(owner, repo, newer) == 1
    assert _write(owner, repo, older) == 0  # the older computation writes last: nothing
    assert _rows(owner, repo)[OPEN_WITH_FACTS][:4] == ("b" * 40, None, "unknown", ["facts"])
    assert _write(owner, repo, newer) == 1  # the newer one's own repetition still writes


class _Moving:
    """A connection on which another writer moves the pull request's `changed_at` right before the decision's write,
    after the decision read its inputs (a check or a review record that arrived meanwhile)."""

    def __init__(self, connection: Any, owner: psycopg.Connection[Any], repo: UUID) -> None:
        self.connection = connection
        self.owner = owner
        self.repo = repo

    def execute(self, sql: str, params: Any = None) -> Any:
        if sql in (decide._WRITE, decide._WRITE_GUARDED):
            self.owner.execute(
                "UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second'"
                " WHERE repo_id = %s AND number = %s",
                (self.repo, OPEN_WITH_FACTS),
            )
        return self.connection.execute(sql, params)


@pytest.mark.parametrize("records", [True, False])
@pytest.mark.parametrize("swept", [True, False])
def test_a_decision_whose_inputs_moved_before_its_write_is_not_stored(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]], swept: bool, records: bool
) -> None:
    """ADR-2363 through `decide.decided` on PostgreSQL, switch `records_decide` on: the pull request changed between
    the decision's read and its write, so the write stores nothing, `decided` says so (`stored` false, the executor then
    waits instead of passing, `engine.held`) and the stored decision stays the earlier one until a computation of the
    current inputs writes. Without a stored decision (no pass before) the first insert is guarded the same way: no row
    is inserted. With the switch off the write is the one from before: it stores the decision as it did."""
    repo = _seed(owner)
    switched = (*ALL_ON, RECORDS_DECIDE) if records else ALL_ON
    if swept:
        decide.sweep(_context(hub_pool, FixedClock(NOW), *switched))
    before = _rows(owner, repo).get(OPEN_WITH_FACTS)
    assert (before is not None) is swept
    switches = Switches("dev", frozenset(switched))
    later = NOW + timedelta(seconds=30)
    with hub_pool.connection() as connection, connection.transaction():
        found = decide.decided(_Moving(connection, owner, repo), repo, OPEN_WITH_FACTS, later, switches)
    assert found is not None
    assert found.stored is not records
    kept = _rows(owner, repo).get(OPEN_WITH_FACTS)
    assert kept == before if records else (kept is not None and kept[5] == later)
    with hub_pool.connection() as connection, connection.transaction():
        current = decide.decided(connection, repo, OPEN_WITH_FACTS, later, switches)
    assert current is not None
    assert current.stored is True
    assert _rows(owner, repo)[OPEN_WITH_FACTS][5] == later


def test_the_job_stores_decisions_keeps_versions_and_ends_the_ended(
    owner: psycopg.Connection[Any], hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    repo = _seed(owner)
    clock = FixedClock(NOW)
    counted = decide.sweep(_context(hub_pool, clock, *ALL_ON))
    assert (counted.pop("merge"), counted.pop("ended"), sum(counted.values())) == (1, 1, 1)
    rows = _rows(owner, repo)
    assert rows[OPEN_WITH_FACTS][:5] == (HEAD, HEAD, "merge", [], engine.VERSION)
    assert rows[OPEN_WITH_FACTS][5:] == (NOW, NOW - timedelta(minutes=1))
    without = rows[OPEN_WITHOUT]
    assert (without[0], without[1], without[4]) == (HEAD, None, engine.VERSION)
    assert without[2] not in ("merge", "person")
    assert without[3]  # the missing facts block
    assert rows[CLOSED][2:4] == ("ended", [])
    assert _versions(owner, CLOSED) == 1  # the end overwrote the live decision: its old row is kept
    assert _versions(owner, OPEN_WITH_FACTS) == 0

    # the verdict CHECK holds on the stored rows: a `merge` with a blocker or another head is refused
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "UPDATE hub.core_pull_decision SET blockers = '{checks}' WHERE repo_id = %s AND number = %s",
            (repo, OPEN_WITH_FACTS),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        owner.execute(
            "UPDATE hub.core_pull_decision SET assessed_sha = %s WHERE repo_id = %s AND number = %s",
            ("b" * 40, repo, OPEN_WITH_FACTS),
        )
    with pytest.raises(psycopg.errors.CheckViolation):  # a `merge` without an assessed head
        owner.execute(
            "UPDATE hub.core_pull_decision SET assessed_sha = NULL WHERE repo_id = %s AND number = %s",
            (repo, OPEN_WITH_FACTS),
        )

    # a later pass on the same data changes only the times: no version
    clock.advance(60)
    decide.sweep(_context(hub_pool, clock, *ALL_ON))
    assert _rows(owner, repo)[OPEN_WITH_FACTS][5] == NOW + timedelta(seconds=60)
    assert (_versions(owner, OPEN_WITH_FACTS), _versions(owner, OPEN_WITHOUT), _versions(owner, CLOSED)) == (0, 0, 1)

    # the owner's switch merge_criteria_hub off: the executor refuses every request, so the decision is no `merge`
    clock.advance(60)
    counted = decide.sweep(_context(hub_pool, clock, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR))
    assert counted.get("merge", 0) == 0
    gated = _rows(owner, repo)[OPEN_WITH_FACTS]
    assert gated[1:4] == (HEAD, "blocked", [engine.CRITERIA])
    assert _rows(owner, repo)[OPEN_WITHOUT][3][0] == engine.CRITERIA
    assert _versions(owner, OPEN_WITH_FACTS) == 1  # the verdict changed: the merge decision is kept

    # the pull request closes: the end batch ends its decision, the other open one stays live
    owner.execute(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s AND number = %s",
        (NOW, repo, OPEN_WITH_FACTS),
    )
    clock.advance(60)
    assert decide.sweep(_context(hub_pool, clock, *ALL_ON)).get("ended") == 1
    rows = _rows(owner, repo)
    assert rows[OPEN_WITH_FACTS][1:4] == (None, "ended", [])
    assert rows[OPEN_WITHOUT][2] != "ended"
    assert _versions(owner, OPEN_WITH_FACTS) == 2
