"""U-HUB-pulls (timing, ADR-1191): every write of a core repository's row that moves its `decision_revision` (trigger
`core_repo_decision_revision`, migration `20261223230115_core_repo_decision_revision`, #2383) stays within the maximum
on each single call, on a real PostgreSQL, at the volume of `tests/platform/hub/evaluation/test_decide_timing.py`.

The writes run in the reader's and the list's own transactions (`agent_hub.pulls.store`, `agent_hub.pulls.sync`), not
in a request, but each holds the repository's row a request or the decision job may need, so each one is bounded like a
request's (ADR-1191 section 3). Seeded: the measured repository with `CLOSED` closed and `OPEN` open pull requests, the
live decision of every open one, and `FURTHER` repositories of another organization (the repository table the trigger's
row lives in). Measured, `CALLS` times each after a warm call, every call with its commit, never an average: the
reader's state (`store.set_reader`), the read error (`store.set_read_error`), the failed read
(`store.set_read_failure`), GitHub's facts with a changed default branch (`store.write_repo`), the same facts again (the
revision stays) and the list's passes (`sync.write_list`): `coordinated` turned (which also runs the title trigger
`core_repo_core_pull_titles` over the repository's pull requests), a repository unlisted and another listed again, and a
new repository listed while the one before is unlisted. Each call that changes a column the stored decision reads moves
the revision by one; the same facts again keep it. Beside them a pass that lists two branches of the measured repository
again (`_list_branches`), without a warm call and among `BRANCHES` branches of it and `FURTHER_BRANCHES` of each other
repository.

Marked `timing`: only a measuring run runs it (ADR-3753). The test of every run makes the same writes `FEW` times each
in a small seed and judges how far each moves the revision, no time."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from itertools import count
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.http import maximum
from agent_hub.mergepolicy import engine
from agent_hub.pulls import store, sync
from agent_hub.pulls.core_repos import CoreRepo
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.quiet import quiet

SEEDED = ("hub.core_repo", "hub.core_branch", "hub.core_pull", "hub.core_pull_decision")
"""The tables `_seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
BOUND = maximum.DEFAULT_SECONDS
CALLS = 20
FEW = 2
"""`CALLS` in the test of every run: each write once from either of the two states it turns between."""
OPEN = 3_000
CLOSED = 20_000
FURTHER = 2_000
BRANCHES = 1_000
FURTHER_BRANCHES = 20
AGAIN = ("main", "staging")
"""The branches of the measured repository a pass lists again (`_branches_again`), unlisted by the seed."""
ORG = UUID("01930000-0000-7000-8000-000000000003")
OTHER = UUID("01930000-0000-7000-8000-000000000004")
NAME = "invented-org/invented-volume"
SPARE = ("invented-org/spare-one", "invented-org/spare-two")
REVISION = "SELECT decision_revision FROM hub.core_repo WHERE id = %s"
LISTED = "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"


def _seed(owner: psycopg.Connection[Any], clock: FixedClock) -> UUID:
    """The measured repository with its pull requests and decisions, and the repository table (module docstring)."""
    repo = UUID(str(uuid7()))
    now = clock()
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private, coordinated,"
        " default_branch) VALUES (%s, %s, %s, now(), 'ok', 60, false, true, 'develop')",
        (repo, ORG, NAME),
    )
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, coordinated)"
        " SELECT gen_random_uuid(), %s, 'invented-org/further-' || n, now(), 'ok', 60, n %% 2 = 0"
        " FROM generate_series(1, %s::integer) AS n",
        (OTHER, FURTHER),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by, changed_at)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change ' || n, 'dev-one', false,"
        " CASE WHEN n > %s THEN 'open' ELSE 'closed' END, 'develop', 'feature', lpad(to_hex(n), 40, '0'), %s, %s,"
        " CASE WHEN n > %s THEN NULL ELSE %s::timestamptz END, 'waiting', true, false, false, %s, 'reconcile', %s"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, CLOSED, now, now, CLOSED, now, now, now, CLOSED + OPEN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, verdict, blockers, rule_version,"
        " assessed_at, repo_revision) SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'blocked', '{review2,checks}', %s,"
        " %s, 1 FROM generate_series(%s::integer, %s::integer) AS n",
        (repo, ORG, engine.VERSION, now, CLOSED + 1, CLOSED + OPEN),
    )
    branch = "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, unlisted_at)"
    before = now - timedelta(days=1)
    owner.execute(
        f"{branch} SELECT gen_random_uuid(), %s, %s, name, %s, CASE WHEN name <> 'develop' THEN %s::timestamptz END"
        " FROM (SELECT unnest(%s::text[]) UNION ALL SELECT 'release/' || n FROM generate_series(1, %s::integer) AS n)"
        " AS b(name)",
        (ORG, repo, before, now, ["develop", *AGAIN], BRANCHES),
    )
    owner.execute(
        f"{branch} SELECT gen_random_uuid(), %s, r.id, 'release/' || n, %s, NULL"
        " FROM hub.core_repo r CROSS JOIN generate_series(1, %s::integer) AS n WHERE r.org_id = %s",
        (OTHER, before, FURTHER_BRANCHES, OTHER),
    )
    owner.execute("ANALYZE hub.core_repo, hub.core_branch, hub.core_pull, hub.core_pull_decision")
    return repo


def _repo(repo: UUID, **values: Any) -> store.Repo:
    """The reader's view of the measured repository, with `values` in place of its listed fields."""
    fields: dict[str, Any] = {
        "id": repo,
        "org_id": ORG,
        "full_name": NAME,
        "alias": None,
        "default_branch": "develop",
        "read_error": None,
        "reader": "not_configured",
        "reconcile_seconds": None,
        "reader_reset_at": None,
        "branches": (),
    }
    return store.Repo(**{**fields, **values})


def _each_call(
    label: str,
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    repo: Callable[[], UUID],
    *,
    call: Callable[[int], object],
    moves: int,
    times: list[tuple[str, float]],
) -> None:
    """`call(i)` in a transaction of its own, a warm call first and then `CALLS` timed ones, each with its commit, its
    time in ms in `times`; after each the revision of the row `repo()` names is `moves` above the one before."""
    with writer.transaction():
        call(0)
    for index in range(1, CALLS + 1):
        row = repo()
        before = owner.execute(REVISION, (row,)).fetchone()
        started = time.perf_counter()
        with writer.transaction():
            call(index)
        times.append((f"{label} call {index}", (time.perf_counter() - started) * 1000))
        after = owner.execute(REVISION, (row,)).fetchone()
        assert before is not None
        assert after is not None
        assert after[0] == before[0] + moves, label


def _reader_writes(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    repo: UUID,
    clock: FixedClock,
    times: list[tuple[str, float]],
) -> None:
    """The reader's writes of `agent_hub.pulls.store` that move the revision, and its re-read that does not."""
    now = clock()

    def reader(index: int) -> None:
        # the reader's state turns between `ok` and `throttled`; the given view differs, so `set_reader` always writes
        throttled = index % 2 == 0
        state = ("throttled", None, now + timedelta(minutes=5)) if throttled else ("ok", 60, None)
        assert store.set_reader(writer, _repo(repo), *state)

    def read_error(index: int) -> None:
        store.set_read_error(writer, _repo(repo), "forbidden" if index % 2 == 0 else "not_installed", now)

    def read_failure(index: int) -> None:
        code = "rate_limited" if index % 2 == 0 else "unavailable"
        store.set_read_failure(writer, _repo(repo), store.Failure(code, 429, None, 0, now), now)

    def facts(branch: Callable[[int], str]) -> Callable[[int], object]:
        def write(index: int) -> None:
            store.write_repo(
                writer,
                _repo(repo),
                github_id=4242,
                private=False,
                default_branch=branch(index),
                open_issues=7,
                one_review_authors=(),
                now=now,
            )

        return write

    def measured() -> UUID:
        """The one row of the reader's writes."""
        return repo

    _each_call("set_reader", writer, owner, measured, call=reader, moves=1, times=times)
    _each_call("set_read_error", writer, owner, measured, call=read_error, moves=1, times=times)
    _each_call("set_read_failure", writer, owner, measured, call=read_failure, moves=1, times=times)
    # a changed default branch (the first call also clears the read error and the failed read above)
    changed = facts(lambda i: "main" if i % 2 == 0 else "develop")
    _each_call("write_repo", writer, owner, measured, call=changed, moves=1, times=times)
    unchanged = facts(lambda _i: "develop")
    _each_call("write_repo unchanged", writer, owner, measured, call=unchanged, moves=0, times=times)


def _branches_again(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    times: list[tuple[str, float]],
) -> None:
    """A pass that lists the branches `AGAIN` again, `CALLS` times with its commit and timed from the first one; the
    pass between two of them unlists them again and is not timed. Each leaves them listed later than before."""
    found = (
        "SELECT b.listed_at FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id WHERE r.org_id = %s"
        " AND r.full_name = %s AND b.name = ANY(%s) AND (b.unlisted_at IS NULL) = %s ORDER BY b.name"
    )

    def write(branches: tuple[str, ...]) -> None:
        with writer.transaction():
            sync.write_list(writer, str(ORG), (CoreRepo(NAME, None, branches),), {}, clock(), overview_names=SPARE)

    for index in range(1, CALLS + 1):
        before = owner.execute(found, (ORG, NAME, list(AGAIN), False)).fetchall()
        started = time.perf_counter()
        write(("develop", *AGAIN))
        times.append((f"write_list branches call {index}", (time.perf_counter() - started) * 1000))
        after = owner.execute(found, (ORG, NAME, list(AGAIN), True)).fetchall()
        assert len(before) == len(after) == len(AGAIN)
        assert all(new[0] > old[0] for old, new in zip(before, after, strict=True))
        write(("develop",))


def _list_passes(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    times: list[tuple[str, float]],
) -> None:
    """The list's passes of `agent_hub.pulls.sync.write_list` that move the revision of a row: the measured repository
    as an entry of `core_repos.json` and as a name of the overview setting by turns (`coordinated` turns), two spare
    repositories by turns (one unlisted, the other listed again) and a new repository each pass (listed, the one
    before unlisted)."""
    entry = CoreRepo(NAME, None, ("develop",))

    def listed(name: str) -> Callable[[], UUID]:
        def find() -> UUID:
            row = owner.execute(LISTED, (ORG, name)).fetchone()
            assert row is not None, name
            return UUID(str(row[0]))

        return find

    def turn(index: int) -> None:
        entries, names = ((entry,), ()) if index % 2 == 0 else ((), (NAME,))
        sync.write_list(writer, str(ORG), entries, {}, clock(), overview_names=names)

    def spare(index: int) -> None:
        sync.write_list(writer, str(ORG), (entry,), {}, clock(), overview_names=(SPARE[index % 2],))

    fresh = count()

    def new(_index: int) -> None:
        sync.write_list(writer, str(ORG), (entry,), {}, clock(), overview_names=(f"invented-org/new-{next(fresh)}",))

    with writer.transaction():
        sync.write_list(writer, str(ORG), (entry,), {}, clock(), overview_names=SPARE)  # both spares listed once
    _branches_again(writer, owner, clock, times)
    # the measured row: `coordinated` turns each pass (the claim locks and the title trigger over its pull requests)
    _each_call("write_list coordinated", writer, owner, listed(NAME), call=turn, moves=1, times=times)
    # the spare the pass lists again moves by one (its unlisting moved the other spare's row by one as well)
    _each_call("write_list relisted", writer, owner, partial(_unlisted, owner), call=spare, moves=1, times=times)
    # a new row per pass, inserted at revision 1; the measured row stays
    _each_call("write_list listed", writer, owner, listed(NAME), call=new, moves=0, times=times)
    assert owner.execute(
        "SELECT count(*) FROM hub.core_repo WHERE org_id = %s AND full_name LIKE 'invented-org/new-%%'"
        " AND decision_revision = CASE WHEN unlisted_at IS NULL THEN 1 ELSE 2 END",
        (ORG,),
    ).fetchone() == (CALLS + 1,)


def _unlisted(owner: psycopg.Connection[Any]) -> UUID:
    """The spare repository the next pass of `spare` lists again: the one that is unlisted now."""
    row = owner.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = ANY(%s) AND unlisted_at IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM hub.core_repo l WHERE l.org_id = %s AND l.full_name = hub.core_repo.full_name"
        " AND l.unlisted_at IS NULL) ORDER BY unlisted_at DESC LIMIT 1",
        (ORG, list(SPARE), ORG),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def _writes(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> list[tuple[str, float]]:
    """Every write after the seed, judged by the revision it leaves; the time of each call in ms."""
    times: list[tuple[str, float]] = []
    repo = _seed(owner, clock)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    assert owner.execute(REVISION, (repo,)).fetchone() == (1,)  # its insert
    _reader_writes(writer, owner, repo, clock, times)
    _list_passes(writer, owner, clock, times)
    # the decision job reads the revision the writes left by the repository's key
    found = writer.execute(decide._ROW_RECORDED, (repo, CLOSED + 1)).fetchone()
    stored = owner.execute(REVISION, (repo,)).fetchone()
    assert found is not None
    assert stored is not None
    assert found[decide.repo_revision_at(False)] == stored[0]  # where the job itself reads it
    return times


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def test_each_write_of_the_reader_and_the_list_moves_the_repository_revision_once_or_not_at_all(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    few = {"CALLS": FEW, "OPEN": 3, "CLOSED": 3, "FURTHER": 3, "BRANCHES": 3, "FURTHER_BRANCHES": 1}
    for name, small in few.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    # five writes of the reader and four passes of the list, `FEW` calls each
    assert len(_writes(writer, owner, clock, migrated_db)) == 9 * FEW


@pytest.mark.timing
def test_every_write_that_moves_the_repository_revision_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    times = _writes(writer, owner, clock, migrated_db)
    slowest: dict[str, float] = {}
    for call, took in times:
        label = call.rpartition(" call ")[0]
        slowest[label] = max(took, slowest.get(label, 0.0))
    for label, took in slowest.items():
        print(f"ms max {label}: {took:.1f}")
    over = [f"{call} took {took:.1f} ms" for call, took in times if took > BOUND * 1000]
    assert not over, over  # ADR-1191
