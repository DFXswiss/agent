"""The rows of several pull requests, and those of several repositories, are locked in one order by every writer, the
hub's triggers included (`agent_hub.pulls.locks`, points 2 and 5; ADR-3826, fourth amendment, points 2 and 3), proved
with transactions that wait for each other on a real PostgreSQL.

`test_pull_reader.test_every_writer_of_the_heads_takes_its_locks_in_one_order` reads the statements the hub's code
sends; the locks a trigger takes are in none of them. Here one transaction holds the first row, a writer waits for it,
and the holder then asks for each later row without waiting: a writer that already had one of them would be the second
half of a deadlock (Review 2 of #4721, findings 4, 5 and 7A).

An `UPDATE` of several rows locks them as its plan finds them, so whether an unordered one takes a later row first
depends on the planner. Each writer therefore runs under every plan of `PLANS`, and the rows are written the last one
first."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.automerge import heads
from agent_hub.db.pool import open_pool
from agent_hub.pulls import handoff, store, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.graphql import Branch
from agent_hub.records import contained
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.pulls.routes.support import SHA_B, Seed

HEAD = "9" * 40
NUMBERS = (30, 20, 10)
"""The pull requests of each test, in the order they are written: the last one first."""
PLANS = {
    "as planned": (),
    "nested loops": ("enable_hashjoin", "enable_mergejoin"),
    "hashes over whole tables": ("enable_nestloop", "enable_mergejoin", "enable_indexscan", "enable_bitmapscan"),
    "merges": ("enable_nestloop", "enable_hashjoin"),
}
"""The settings each plan switches off for the writer's transaction."""
BLOCKED = "SELECT %s = ANY(pg_catalog.pg_blocking_pids(%s))"
LIMIT = 20.0

Work = Callable[[Any], object]


@dataclass
class Rows:
    """The database of one test with its seed."""

    db: HubDatabase
    writer: psycopg.Connection[Any]
    seed: Seed
    org: UUID

    def pulls(self, repo: str, **values: Any) -> list[str]:
        """The pull requests `NUMBERS` of `repo`; their IDs in the order of their numbers."""
        found = {number: self.seed.pull(repo, number, head_sha=HEAD, **values) for number in NUMBERS}
        return [found[number] for number in sorted(found)]

    def task(self, state: str) -> str:
        return self.seed.task(str(uuid7()), str(uuid7()), state=state, session=None)

    def out_of_order(self, table: str, ordered: Sequence[Any], work: Work) -> list[str]:
        """The plans under which `work` holds a later row of `ordered` while it waits for the first one. Each writer
        is rolled back, so the next plan finds the same rows."""
        found = []
        for plan, off in PLANS.items():
            ended: list[BaseException] = []
            with (
                self.db.connect(self.db.writer_role) as holder,
                self.db.connect(self.db.writer_role) as other,
            ):
                holder.execute(f"SELECT id FROM hub.{table} WHERE id = %s FOR NO KEY UPDATE", (ordered[0],))
                for setting in off:
                    other.execute(f"SET LOCAL {setting} = off")

                def run(other: Any = other, ended: list[BaseException] = ended) -> None:
                    try:
                        work(other)
                    except BaseException as error:
                        ended.append(error)

                thread = threading.Thread(target=run, daemon=True)
                thread.start()
                pids = (holder.info.backend_pid, other.info.backend_pid)
                deadline = time.monotonic() + LIMIT
                while self.writer.execute(BLOCKED, pids).fetchone() != (True,):
                    assert not ended, ended
                    assert thread.is_alive(), "the writer never waited for the first row"
                    assert time.monotonic() < deadline
                    time.sleep(0.005)
                try:
                    for row in ordered[1:]:
                        holder.execute(f"SELECT id FROM hub.{table} WHERE id = %s FOR NO KEY UPDATE NOWAIT", (row,))
                except psycopg.errors.LockNotAvailable:
                    found.append(plan)
                holder.rollback()
                thread.join(LIMIT)
                assert not thread.is_alive()
                assert ended == []
                other.rollback()
        return found


@pytest.fixture
def rows(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> Iterator[Rows]:
    pool = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=1)
    org = uuid7()
    try:
        yield Rows(migrated_db, writer, Seed(pool, str(org), FIXED_NOW), org)
    finally:
        pool.close()


def test_a_changed_check_locks_the_pull_requests_of_its_head_in_order(rows: Rows) -> None:
    """The trigger `core_check_changed`: a check of a commit several pull requests have as their head."""
    repo = rows.seed.repo("example-org/core")
    pulls = rows.pulls(repo)

    def check(connection: Any) -> None:
        connection.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
            " github_id, read_at) VALUES (%s, %s, %s, %s, 'check_run', 'CI', 'test', 'completed', 'success', 7, %s)",
            (uuid7(), rows.org, repo, HEAD, FIXED_NOW + timedelta(minutes=1)),
        )

    assert rows.out_of_order("core_pull", pulls, check) == []


LINK = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
    " VALUES (%s, %s, %s, %s, %s, %s, 'pushed', 'operation', %s)"
)


@pytest.mark.parametrize("state", ["working", "closed"], ids=["a close", "a reopening"])
def test_a_task_closed_or_opened_again_locks_its_pull_requests_in_order(rows: Rows, state: str) -> None:
    """Branch 3 of `hub.core_pull_claimed()`. It holds the global audit lock meanwhile, for which every audited route
    waits, so a deadlock here is the one that costs most."""
    repo = rows.seed.repo("example-org/core")
    pulls = rows.pulls(repo)
    task = rows.task(state)
    for number in NUMBERS:
        rows.writer.execute(LINK, (uuid7(), rows.org, repo, number, task, uuid7(), FIXED_NOW))
    change = "state = 'closed', closed_at = now()" if state == "working" else "state = 'working', closed_at = NULL"

    def turn(connection: Any) -> None:
        connection.execute(f"UPDATE hub.task SET {change} WHERE id = %s", (task,))

    assert rows.out_of_order("core_pull", pulls, turn) == []


def test_a_new_task_locks_the_pull_requests_of_its_prefix_in_order(rows: Rows) -> None:
    """Branch 4: the pull requests whose title names the task before it exists."""
    task = uuid7()
    repo = rows.seed.repo("example-org/core")
    pulls = rows.pulls(repo, title=f"{str(task)[:8]} - Invented change")

    def create(connection: Any) -> None:
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
            (task, rows.org, uuid7(), uuid7(), FIXED_NOW, FIXED_NOW, FIXED_NOW),
        )

    assert rows.out_of_order("core_pull", pulls, create) == []


def test_a_changed_coordination_locks_the_pull_requests_of_its_repository_in_order(rows: Rows) -> None:
    """Branch 5: the titles of a repository name their tasks once the hub coordinates it."""
    task = rows.task("working")
    repo = rows.seed.repo("example-org/core", coordinated=False)
    pulls = rows.pulls(repo, title=f"{task[:8]} - Invented change")

    def coordinate(connection: Any) -> None:
        connection.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", (repo,))

    assert rows.out_of_order("core_pull", pulls, coordinate) == []


def test_the_count_of_the_release_pull_requests_locks_them_in_order(rows: Rows) -> None:
    """`records.contained.COUNT`, whose rows the reconciliation reaches as those into a moved branch."""
    repo = rows.seed.repo("example-org/core")
    pulls = rows.pulls(repo, base="main", head="develop", release=True, contained_open_todos=4)

    def count(connection: Any) -> None:
        connection.execute(contained.COUNT, {"repo": repo})

    assert rows.out_of_order("core_pull", pulls, count) == []


NAMES = ("example-org/a", "example-org/b", "example-org/c")


@pytest.mark.parametrize("writes", ["the list", "the signs"])
def test_the_writers_of_several_repositories_lock_them_in_the_order_of_their_ids(rows: Rows, writes: str) -> None:
    """`sync.write_list` and `heads.expire` (finding 7A): the repositories were listed in the opposite order of their
    IDs. The pass of the reader is `test_pull_reader.test_a_pass_locks_the_repositories_in_the_order_of_their_ids`."""
    listed = [
        rows.seed.repo(name, listed_at=FIXED_NOW - timedelta(minutes=place), ancestry_read_at=FIXED_NOW)
        for place, name in enumerate(NAMES)
    ]
    assert listed == sorted(listed)

    def write(connection: Any) -> None:
        if writes == "the signs":
            heads.expire(connection, FIXED_NOW + timedelta(days=1))
        else:
            entries = [CoreRepo(name, None, ("main",)) for name in (*NAMES, "example-org/d")]
            sync.write_list(connection, str(rows.org), entries, {}, FIXED_NOW)

    assert rows.out_of_order("core_repo", listed, write) == []


@pytest.mark.parametrize("writes", ["a check", "a page", "the list", "a repository that leaves the list"])
def test_the_writers_of_several_branches_lock_them_in_the_order_of_their_names(rows: Rows, writes: str) -> None:
    """Review 2 of #4884, finding G: the sync of the list takes no lock of the heads, so beside a check of a commit that
    is the head of several branches, or the first page of a reconciliation, each could hold a branch the other one waits
    for. Red while each took them as its plan or its list had them."""
    repo = rows.seed.repo("example-org/core")
    names = ("staging", "main", "develop")
    for name in names:  # the last one of the order first
        rows.seed.branch(repo, name, head_sha=HEAD, ci="failure")
    found = rows.writer.execute("SELECT id FROM hub.core_branch ORDER BY name").fetchall()

    def write(connection: Any) -> None:
        if writes == "a check":
            core = handoff.Repo(UUID(repo), rows.org, "main", frozenset(names))
            handoff.recompute_head(connection, core, HEAD, 1, FIXED_NOW)
        elif writes == "a page":
            kept = store.Repo(
                UUID(repo), rows.org, "example-org/core", None, None, None, "ok", 60, None, names
            )
            store.lock_pulls(connection, kept, [Branch(name, SHA_B, None, ()) for name in names])
        elif writes == "the list":
            sync._list_branches(connection, str(rows.org), repo, (), FIXED_NOW)
        else:
            sync.write_list(connection, str(rows.org), (), {}, FIXED_NOW)

    assert rows.out_of_order("core_branch", [row[0] for row in found], write) == []


def test_a_pull_request_joins_no_head_whose_checks_another_writer_writes(rows: Rows) -> None:
    """The order of the numbers holds only for the pull requests a writer saw: one that got the head after they were
    locked would be locked out of order by the next check. The delivery that gives it the head waits for the lock of
    the commit (`handoff.write_pull`), before it holds any row."""
    repo = rows.seed.repo("example-org/core")
    pull = rows.seed.pull(repo, 10, head_sha=SHA_B)
    payload = {
        "action": "synchronize",
        "repository": {"full_name": "example-org/core"},
        "pull_request": {
            **{"number": 10, "title": "Pull 10", "draft": False, "state": "open", "labels": []},
            **{"user": {"login": "someone"}, "base": {"ref": "develop"}, "head": {"ref": "feature-10", "sha": HEAD}},
            **{"created_at": "2026-01-01T00:00:00Z", "updated_at": "2099-01-01T00:00:00Z"},
        },
    }

    def deliver() -> None:
        with rows.db.connect(rows.db.writer_role) as connection:
            handoff.hand_off(connection, "pull_request", payload, 1, FIXED_NOW)
            connection.commit()

    thread = threading.Thread(target=deliver, daemon=True)
    with rows.db.connect(rows.db.writer_role) as holder:
        sync.lock_head(holder, UUID(repo), HEAD)
        thread.start()
        until_waiting(rows.seed.pool, what="the delivery")
        holder.execute("SELECT id FROM hub.core_pull WHERE id = %s FOR NO KEY UPDATE NOWAIT", (pull,))
    thread.join(LIMIT)
    assert not thread.is_alive()
    found = rows.writer.execute("SELECT head_sha FROM hub.core_pull WHERE id = %s", (pull,)).fetchone()
    assert found == (HEAD,)
