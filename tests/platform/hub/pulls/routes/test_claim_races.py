"""U-HUB-pulls-claim-races (ADR-1137 section 7): `hub.core_pull.claimed` stays the rule's answer when two transactions
write at the same time - the pull request and a link of it, a link and the close of its task, in either order, and the
close of one task while a working row of another arrives (migration 20261214231556_core_pull_claimed, its advisory
locks). Each test holds the first write uncommitted on one writer connection, runs the second on another one until it
committed or waits for a lock, then commits the first; without the locks the second never waits and the claim stays
wrong (each race test fails on its claim without them)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.pulls import sync, tasks
from agent_hub.pulls.core_repos import CoreRepo
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, Seed

Connection = Any
Write = Callable[[Connection], None]


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def pull_row(seed: Seed, repo: str, number: int, title: str = "Pull") -> Write:
    def write(connection: Connection) -> None:
        connection.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%(id)s,"
            " %(org)s, %(repo)s, %(number)s, %(title)s, 'someone', false, 'open', 'develop', 'feature', %(sha)s,"
            " %(now)s, %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile')",
            {
                "id": seed.id(),
                "org": seed.org,
                "repo": repo,
                "number": number,
                "title": title,
                "sha": SHA_A,
                "now": seed.now,
            },
        )

    return write


def link_row(seed: Seed, repo: str, number: int, task: str, role: str) -> Write:
    def write(connection: Connection) -> None:
        connection.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " VALUES (%(id)s, %(org)s, %(repo)s, %(number)s, %(task)s, %(op)s, %(role)s, 'operation', %(at)s)",
            {
                "id": seed.id(),
                "org": seed.org,
                "repo": repo,
                "number": number,
                "task": task,
                "op": seed.id(),
                "role": role,
                "at": seed.now + timedelta(minutes=1),
            },
        )

    return write


def close_task(task: str) -> Write:
    def write(connection: Connection) -> None:
        connection.execute("UPDATE hub.task SET state = 'closed', closed_at = state_at WHERE id = %s", (task,))

    return write


def touch_task(task: str) -> Write:
    """An update of the task that is no change of its state (`sessions.taskstate.refresh_task`'s activity)."""

    def write(connection: Connection) -> None:
        connection.execute("UPDATE hub.task SET last_activity_at = now() WHERE id = %s", (task,))

    return write


def hold_audit(connection: Connection) -> None:
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))


def restoring(write: Write) -> Write:
    """`write` in a transaction of the backup restore (`agent_hub.backup.restore._lock`'s setting)."""

    def run(connection: Connection) -> None:
        connection.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        write(connection)

    return run


def settle(worker: Future[Any], workers: ThreadPoolExecutor, cancel: Callable[[], object], timeout: float = 10) -> None:
    """Wait for the second write: its own error, if any, is raised here. A write still running after `timeout` seconds
    is cancelled (`cancel`, so its statement ends and its connection goes back to the pool) and the executor is left
    without waiting for it, so the timeout fails the test instead of hanging it."""
    try:
        worker.result(timeout)
    except TimeoutError:
        cancel()
        workers.shutdown(wait=False, cancel_futures=True)
        raise


def race(desk: Desk, first: Write, second: Write) -> bool:
    """Write `first` uncommitted, `second` on another connection until it committed or waits for a lock, then commit
    `first` and wait for `second`; True when `second` waited (the locks serialised the two)."""
    pool = desk.hub.pool
    # not a context manager: leaving one waits for a stuck write, and `settle` must be able to give up on it
    workers = ThreadPoolExecutor(max_workers=1)
    try:
        with pool.connection() as one, pool.connection() as two, pool.connection() as watch:
            pid = two.info.backend_pid

            def run() -> None:
                with two.transaction():
                    second(two)

            with one.transaction():
                first(one)
                worker = workers.submit(run)
                waited = False
                deadline = time.monotonic() + 10
                while not worker.done() and time.monotonic() < deadline:
                    state = "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s"
                    row = watch.execute(state, (pid,)).fetchone()
                    watch.commit()
                    if row is not None and row[0] == "Lock":
                        waited = True
                        break
                    time.sleep(0.01)
            settle(worker, workers, two.cancel)
    finally:
        workers.shutdown(wait=False, cancel_futures=True)
    return waited


def test_a_write_that_does_not_end_fails_the_race_instead_of_hanging_it() -> None:
    """`settle` with a write that never ends: the timeout cancels it, raises and leaves the executor at once."""
    workers = ThreadPoolExecutor(max_workers=1)
    release = threading.Event()
    worker = workers.submit(release.wait)
    cancelled: list[bool] = []

    def cancel() -> None:
        cancelled.append(True)
        release.set()

    with pytest.raises(TimeoutError):
        settle(worker, workers, cancel, timeout=0.05)
    assert cancelled == [True]
    assert worker.result(10) is True


def claimed(desk: Desk, repo: str, number: int) -> bool:
    rows = desk.fleet.rows("SELECT claimed FROM hub.core_pull WHERE repo_id = %s AND number = %s", repo, number)
    return bool(rows[0][0])


def test_a_pull_request_written_while_its_created_link_is_not_committed_is_claimed(desk: Desk, seed: Seed) -> None:
    """The normal start of a pull request: the device reports `created` while GitHub's `opened` delivery is written."""
    scene = desk.scene
    repo, task = seed.repo("dfxswiss/races"), seed.task(scene.wg, scene.writer.id)
    waited = race(desk, link_row(seed, repo, 1, task, "created"), pull_row(seed, repo, 1))
    assert claimed(desk, repo, 1)
    assert waited


def test_a_created_link_written_while_its_pull_request_is_not_committed_claims_it(desk: Desk, seed: Seed) -> None:
    scene = desk.scene
    repo, task = seed.repo("dfxswiss/races"), seed.task(scene.wg, scene.writer.id)
    waited = race(desk, pull_row(seed, repo, 1), link_row(seed, repo, 1, task, "created"))
    assert claimed(desk, repo, 1)
    assert waited


def test_a_working_link_written_while_its_task_closes_claims_nothing(desk: Desk, seed: Seed) -> None:
    scene = desk.scene
    repo, task = seed.repo("dfxswiss/races"), seed.task(scene.wg, scene.writer.id)
    seed.pull(repo, 1)
    waited = race(desk, close_task(task), link_row(seed, repo, 1, task, "pushed"))
    assert not claimed(desk, repo, 1)
    assert waited


def test_a_task_closed_while_its_working_link_is_not_committed_claims_nothing(desk: Desk, seed: Seed) -> None:
    scene = desk.scene
    repo, task = seed.repo("dfxswiss/races"), seed.task(scene.wg, scene.writer.id)
    seed.pull(repo, 1)
    waited = race(desk, link_row(seed, repo, 1, task, "pushed"), close_task(task))
    assert not claimed(desk, repo, 1)
    assert waited


def test_a_working_link_of_another_task_written_while_a_worker_closes_keeps_the_claim(desk: Desk, seed: Seed) -> None:
    """The close of the only open worker sets the claim false; a working row of a second open task arriving meanwhile
    must leave it true."""
    scene = desk.scene
    repo = seed.repo("dfxswiss/races")
    gone, other = seed.task(scene.wg, scene.writer.id), seed.task(scene.wg, scene.writer.id)
    seed.pull(repo, 1)
    with desk.hub.pool.connection() as connection, connection.transaction():
        link_row(seed, repo, 1, gone, "pushed")(connection)
    assert claimed(desk, repo, 1)
    waited = race(desk, close_task(gone), link_row(seed, repo, 1, other, "pushed"))
    assert claimed(desk, repo, 1)
    assert waited


def test_writes_of_another_repository_or_task_never_wait(desk: Desk, seed: Seed) -> None:
    """The locks are per repository and per task: a pull request of another repository, a link of another one and the
    close of a task without working rows pass at once while a working row is not committed. Since the stored responsible
    task (migration `20261222190503_core_pull_responsible_task`) a `created` link takes its task's lock shared like a
    working row - the rule `created` depends on the task's state -, so the close of its own task waits for it, and the
    stored task is the rule's after both."""
    scene = desk.scene
    repo, elsewhere = seed.repo("dfxswiss/races"), seed.repo("dfxswiss/elsewhere")
    task, other, idle, creator = (seed.task(scene.wg, scene.writer.id) for _ in range(4))
    seed.pull(repo, 1)
    seed.pull(elsewhere, 1)
    assert not race(desk, link_row(seed, repo, 1, task, "pushed"), pull_row(seed, elsewhere, 2))
    assert not race(desk, link_row(seed, repo, 1, task, "pushed"), link_row(seed, elsewhere, 1, other, "pushed"))
    assert not race(desk, link_row(seed, repo, 1, task, "pushed"), close_task(idle))
    assert race(desk, link_row(seed, repo, 1, creator, "created"), close_task(creator))
    assert [claimed(desk, *pull) for pull in ((repo, 1), (elsewhere, 1), (elsewhere, 2))] == [True, True, False]
    # the close saw the committed `created` link: repo#1's working row is of an open task, which takes it (`working`)
    with desk.hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT responsible_task FROM hub.core_pull WHERE repo_id = %s AND number = 1", (repo,)
        ).fetchone()
    assert row is not None
    assert str(row[0]) == str(task)


def titled_pull(seed: Seed, repo: str, number: int, title: str) -> Write:
    """A new pull request with `title` as the hub's writers write it: the claim locks with the title first
    (`tasks.lock_claims`), then the row."""

    def write(connection: Connection) -> None:
        tasks.lock_claims(connection, UUID(repo), org_id=UUID(seed.org), title=title)
        pull_row(seed, repo, number, title)(connection)

    return write


def retitle(seed: Seed, repo: str, number: int, title: str) -> Write:
    """A changed title, written by the trigger's locks alone (no `tasks.lock_claims`)."""

    def write(connection: Connection) -> None:
        connection.execute(
            "UPDATE hub.core_pull SET title = %s WHERE repo_id = %s AND number = %s", (title, repo, number)
        )

    return write


def new_task(desk: Desk, seed: Seed, task: str) -> Write:
    def write(connection: Connection) -> None:
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%(id)s, %(org)s, %(wg)s, %(owner)s, 'working', %(now)s, %(now)s, %(now)s)",
            {"id": task, "org": seed.org, "wg": desk.scene.wg, "owner": desk.scene.writer.id, "now": seed.now},
        )

    return write


def stored(desk: Desk, repo: str, number: int) -> str | None:
    rows = desk.fleet.rows(
        "SELECT responsible_task, hub.core_pull_responsible_now(repo_id, number, org_id, title) FROM hub.core_pull"
        " WHERE repo_id = %s AND number = %s",
        repo,
        number,
    )
    found, rule = rows[0]
    assert found == rule  # the stored task is the rule's at this moment
    return None if found is None else str(found)


def test_a_task_created_while_a_title_of_its_prefix_is_not_committed_takes_the_pull_request(
    desk: Desk, seed: Seed
) -> None:
    """Migration `20261222190503_core_pull_responsible_task`, the lock of the organization and prefix: the title is
    written first and not committed, the task of its prefix is created meanwhile; the task waits for the title, then
    finds the pull request by its committed title. Without the lock the task's probe misses the title and the title's
    writer misses the task: the stored task stays null."""
    repo, task = seed.repo("dfxswiss/titles"), "cafe0003-0000-7000-8000-000000000001"
    seed.pull(repo, 1)
    waited = race(desk, retitle(seed, repo, 1, "cafe0003 - later"), new_task(desk, seed, task))
    assert stored(desk, repo, 1) == task
    assert waited


def test_a_pull_request_of_a_prefix_written_while_its_task_is_not_committed_takes_the_task(
    desk: Desk, seed: Seed
) -> None:
    """The other order: the task is created first and not committed, a pull request whose title has its prefix is
    written meanwhile (as the hub's writers do, `tasks.lock_claims` with the title); it waits for the task, then names
    it."""
    repo, task = seed.repo("dfxswiss/titles"), "cafe0004-0000-7000-8000-000000000001"
    waited = race(desk, new_task(desk, seed, task), titled_pull(seed, repo, 1, "cafe0004 - early"))
    assert stored(desk, repo, 1) == task
    assert waited
    # the same by the trigger's lock alone: a title changed to another prefix while that prefix's task is not committed
    other = "cafe0005-0000-7000-8000-000000000001"
    waited = race(desk, new_task(desk, seed, other), retitle(seed, repo, 1, "cafe0005 - moved"))
    assert stored(desk, repo, 1) == other
    assert waited


def beef_prefix(desk: Desk, seed: Seed, prefix: str, *, shares_lock: bool) -> str:
    """Another prefix (`beef....`) whose lock is the same as `prefix`'s, or is not. The lock is one of 256, chosen by
    the organization and the prefix (`hub.core_pull_title_lock`): two fixed prefixes share it in some organizations."""
    with desk.hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT c FROM (SELECT 'beef' || pg_catalog.lpad(pg_catalog.to_hex(i), 4, '0') AS c"
            " FROM pg_catalog.generate_series(0, 65535) i) candidates"
            " WHERE (hub.core_pull_title_lock(%(org)s::uuid, c) = hub.core_pull_title_lock(%(org)s::uuid, %(prefix)s))"
            " = %(shares)s ORDER BY c LIMIT 1",
            {"org": seed.org, "prefix": prefix, "shares": shares_lock},
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_a_title_of_another_prefix_never_waits_for_a_new_task(desk: Desk, seed: Seed) -> None:
    """The lock is per organization and prefix: a title without a prefix or with one of another lock passes at once
    while a task is created (one of the same lock waits, `test_a_prefix_of_the_same_bucket_only_waits`)."""
    repo = seed.repo("dfxswiss/titles")
    seed.pull(repo, 1)
    task = "cafe0006-0000-7000-8000-000000000001"
    other = beef_prefix(desk, seed, task[:8], shares_lock=False)
    assert not race(desk, new_task(desk, seed, task), retitle(seed, repo, 1, f"{other} - another"))
    assert not race(desk, new_task(desk, seed, "cafe0007-0000-7000-8000-000000000001"), retitle(seed, repo, 1, "None"))


def claim_key(desk: Desk, repo: str) -> int:
    rows = desk.fleet.rows("SELECT pg_catalog.hashtextextended('core_pull_claimed:' || %s::uuid, 0)", repo)
    return int(rows[0][0])


def holds(connection: Connection, pid: int, key: int) -> bool:
    """Whether the backend `pid` holds the advisory lock of the bigint `key` (pg_locks splits it in two halves)."""
    row = connection.execute(
        "SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = %s AND locktype = 'advisory' AND granted"
        " AND objsubid = 1 AND classid::bigint = (%s::bigint >> 32) & 4294967295"
        " AND objid::bigint = %s::bigint & 4294967295",
        (pid, key, key),
    ).fetchone()
    connection.commit()
    return bool(row and row[0])


def test_the_sync_takes_the_claim_locks_of_its_repositories_in_key_order_before_it_changes_coordinated(
    desk: Desk, seed: Seed
) -> None:
    """Migration `20261222190503_core_pull_responsible_task`: a change of `coordinated` takes the repository's claim
    lock (branch 5), and a close takes the locks of its repositories in the order of their keys. The sync that changes
    two repositories listed in the other order takes both locks in key order before its first change: while a close
    holds the lower one, the sync waits for it and holds nothing of the higher one, so the close can take that one too
    (in the list's order the sync held the higher one and both waited for each other: `deadlock detected`)."""
    scene = desk.scene
    one, two = seed.repo("dfxswiss/sync-one", coordinated=False), seed.repo("dfxswiss/sync-two", coordinated=False)
    low, high = sorted((one, two), key=lambda repo: claim_key(desk, repo))
    names = {one: "dfxswiss/sync-one", two: "dfxswiss/sync-two"}
    task = seed.task(scene.wg, scene.writer.id)
    for repo in (one, two):
        seed.pull(repo, 1)
        with desk.hub.pool.connection() as connection, connection.transaction():
            link_row(seed, repo, 1, task, "created")(connection)
    entries = [CoreRepo(names[high], None, ()), CoreRepo(names[low], None, ())]  # the list: higher key first
    pool = desk.hub.pool
    workers = ThreadPoolExecutor(max_workers=1)
    try:
        with pool.connection() as closing, pool.connection() as syncing, pool.connection() as watch:
            pid = syncing.info.backend_pid

            def run() -> None:
                with syncing.transaction():
                    sync.write_list(syncing, seed.org, entries, {}, seed.now)

            with closing.transaction():
                # the close of the task as far as its first repository: the audit lock, the task, the lower key
                hold_audit(closing)
                closing.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (claim_key(desk, low),))
                worker = workers.submit(run)
                deadline = time.monotonic() + 10
                waited = False
                while not worker.done() and time.monotonic() < deadline:
                    row = watch.execute(
                        "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (pid,)
                    ).fetchone()
                    watch.commit()
                    if row is not None and row[0] == "Lock":
                        waited = True
                        break
                    time.sleep(0.01)
                assert waited
                assert not holds(watch, pid, claim_key(desk, high))
                # the close goes on to the higher key and closes the task, while the sync waits
                closing.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (claim_key(desk, high),))
                close_task(task)(closing)
            settle(worker, workers, syncing.cancel)
    finally:
        workers.shutdown(wait=False, cancel_futures=True)
    rows = desk.fleet.rows("SELECT coordinated FROM hub.core_repo WHERE id IN (%s, %s)", one, two)
    assert [bool(row[0]) for row in rows] == [True, True]
    for repo in (one, two):
        assert stored(desk, repo, 1) == str(task)  # `created_closed`
