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

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, Seed

Connection = Any
Write = Callable[[Connection], None]


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def pull_row(seed: Seed, repo: str, number: int) -> Write:
    def write(connection: Connection) -> None:
        connection.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%(id)s,"
            " %(org)s, %(repo)s, %(number)s, 'Pull', 'someone', false, 'open', 'develop', 'feature', %(sha)s, %(now)s,"
            " %(now)s, 'waiting', true, false, false, %(now)s, 'reconcile')",
            {"id": seed.id(), "org": seed.org, "repo": repo, "number": number, "sha": SHA_A, "now": seed.now},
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
