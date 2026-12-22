"""U-HUB-pulls-claim-races (ADR-1137 section 7): the lock order of the claims (migration
20261214231556_core_pull_claimed, Review 2 of #1167) - the global audit lock, then the task, then the repository, then
the pull request rows. A working row holds no lock of its task's row, so an update of the task that is no change of its
state never waits for it; a close or reopen takes the audit lock in the trigger before the task's lock; a restore takes
no lock per task. The race harness is the one of `test_claim_races`."""

from __future__ import annotations

import pytest

from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_claim_races import (
    claimed,
    close_task,
    hold_audit,
    link_row,
    new_task,
    pull_row,
    race,
    restoring,
    stored,
    touch_task,
)


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def test_an_update_of_the_task_never_waits_for_its_working_row(desk: Desk, seed: Seed) -> None:
    """The writers of `hub.task` that take the audit lock first and update the task at the end of their transaction
    (`refresh_task`): with a lock of the task's row, such a writer waited for the working row while the route of the
    working row waited for its audit lock (the deadlock of Review 2)."""
    scene = desk.scene
    repo, task = seed.repo("dfxswiss/races"), seed.task(scene.wg, scene.writer.id)
    seed.pull(repo, 1)
    assert not race(desk, link_row(seed, repo, 1, task, "pushed"), touch_task(task))
    assert claimed(desk, repo, 1)


def test_a_close_or_reopen_takes_the_audit_lock_first(desk: Desk, seed: Seed) -> None:
    """The trigger of a change of the state takes the audit lock before the task's and the repositories' locks, also
    for a writer that did not hold it; a working row holds neither its task's lock nor the repository's while the
    audit lock is held elsewhere."""
    scene = desk.scene
    repo, task = seed.repo("dfxswiss/races"), seed.task(scene.wg, scene.writer.id)
    seed.pull(repo, 1)
    assert race(desk, hold_audit, close_task(task))
    assert not race(desk, hold_audit, link_row(seed, repo, 1, task, "pushed"))
    assert not claimed(desk, repo, 1)  # the task was closed before its row


def test_a_restore_takes_no_lock_per_task(desk: Desk, seed: Seed) -> None:
    """A restore (setting `agent_hub.restoring`, alone on the database) writes working rows without their task's lock:
    the close of the task does not wait for it."""
    scene = desk.scene
    repo, task = seed.repo("dfxswiss/races"), seed.task(scene.wg, scene.writer.id)
    seed.pull(repo, 1)
    assert not race(desk, restoring(link_row(seed, repo, 1, task, "pushed")), close_task(task))


def test_a_restore_takes_no_lock_per_task_prefix(desk: Desk, seed: Seed) -> None:
    """Migration `20261222190503_core_pull_responsible_task`: a restore inserts the tasks, then the pull requests whose
    titles name their prefixes, in one transaction (`agent_hub.backup.restore`, tasks before `core_pull`) and takes no
    lock of an organization and prefix, neither for a task nor for a title - only the audit lock and the repository's,
    whatever the number of prefixes (with one lock per prefix a large restore ran out of shared memory). The stored
    responsible task of each pull request is its task's after the restore."""
    repo, count = seed.repo("dfxswiss/restored"), 24
    created = [f"cafe{index:04x}-0000-7000-8000-000000000001" for index in range(count)]
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        for task in created:
            new_task(desk, seed, task)(connection)
        for number, task in enumerate(created, start=1):
            pull_row(seed, repo, number, f"{task[:8]} - restored")(connection)
        row = connection.execute(
            "SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = pg_catalog.pg_backend_pid() AND locktype = 'advisory'"
        ).fetchone()
    assert row is not None
    assert row[0] <= 2  # the audit lock and the repository's lock, never one per prefix
    assert [stored(desk, repo, number) for number in range(1, count + 1)] == created
