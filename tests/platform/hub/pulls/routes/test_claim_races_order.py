"""U-HUB-pulls-claim-races (ADR-1137 section 7): the lock order of the claims (migration
20261214231556_core_pull_claimed, Review 2 of #1167) - the global audit lock, then the task, then the repository, then
the pull request rows. A working row holds no lock of its task's row, so an update of the task that is no change of its
state never waits for it; a close or reopen takes the audit lock in the trigger before the task's lock; a restore takes
no lock per task. The race harness is the one of `test_claim_races`."""

from __future__ import annotations

import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_claim_races import (
    Connection,
    claimed,
    close_task,
    hold_audit,
    link_row,
    new_task,
    pull_row,
    race,
    restoring,
    stored,
    titled_pull,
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


def advisory_locks(connection: Connection) -> int:
    row = connection.execute(
        "SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = pg_catalog.pg_backend_pid() AND locktype = 'advisory'"
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_many_tasks_in_one_transaction_hold_a_bounded_number_of_prefix_locks(
    desk: Desk, seed: Seed, migrated_db: HubDatabase
) -> None:
    """Migration `20261222190503_core_pull_responsible_task`: the lock of an organization and a task prefix is one of
    256 in all (`hub.core_pull_title_lock`, the organization and the prefix hashed together), so one statement that
    inserts thousands of tasks of distinct prefixes outside a restore - the form of the seeds of the volume tests, on
    the writer's own connection as theirs - holds the audit lock and at most 256 prefix locks, never one per task, in one
    organization as over many (with one per prefix, 20,000 tasks ran out of shared memory; with 256 per organization,
    100,000 tasks of 100 organizations did). Each seed is rolled back."""
    count = 3000
    one = "%(org)s::uuid"
    many = "pg_catalog.md5('org-' || (i %% 100))::uuid"  # 100 organizations, as `test_build_rules_timing.SEED_TASKS`
    for org in (one, many):
        with migrated_db.connect(migrated_db.writer_role) as connection:
            connection.execute(
                "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
                " SELECT (pg_catalog.lpad(pg_catalog.to_hex(i), 8, '0') || '-0000-7000-8000-000000000002')::uuid,"
                f" {org}, %(wg)s, %(owner)s, 'working', %(now)s, %(now)s, %(now)s"
                " FROM pg_catalog.generate_series(1, %(count)s) i",
                {"org": seed.org, "wg": desk.scene.wg, "owner": desk.scene.writer.id, "now": seed.now, "count": count},
            )
            held = advisory_locks(connection)
            connection.rollback()
        assert 1 < held <= 1 + 256, org  # the audit lock and the buckets


def same_bucket(desk: Desk, seed: Seed, prefix: str) -> str:
    """Another prefix whose lock is the same as `prefix`'s (a collision of its bucket)."""
    with desk.hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT c FROM (SELECT 'beef' || pg_catalog.lpad(pg_catalog.to_hex(i), 4, '0') AS c"
            " FROM pg_catalog.generate_series(0, 65535) i) candidates"
            " WHERE hub.core_pull_title_lock(%(org)s::uuid, c) = hub.core_pull_title_lock(%(org)s::uuid, %(prefix)s)"
            " ORDER BY c LIMIT 1",
            {"org": seed.org, "prefix": prefix},
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_a_prefix_of_the_same_bucket_only_waits(desk: Desk, seed: Seed) -> None:
    """Two prefixes of one bucket share the lock: a title of the other prefix waits for a task not yet committed, then
    stores the rule's value - no task, as its prefix names none -, and a task of its own prefix created afterwards takes
    it; the first task never does."""
    repo, task = seed.repo("dfxswiss/buckets"), "cafe0101-0000-7000-8000-000000000001"
    other = same_bucket(desk, seed, task[:8])
    assert other != task[:8]
    waited = race(desk, new_task(desk, seed, task), titled_pull(seed, repo, 1, f"{other} - bucket"))
    assert waited
    assert stored(desk, repo, 1) is None
    own = f"{other}-0000-7000-8000-000000000001"
    with desk.hub.pool.connection() as connection, connection.transaction():
        new_task(desk, seed, own)(connection)
    assert stored(desk, repo, 1) == own
