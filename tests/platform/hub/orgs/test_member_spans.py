"""U-HUB-log (membership spans): `hub.org_member_span` keeps every membership of a member - a rejoin opens a new span
and leaves the earlier one with its end, while `org_member` keeps only the newest - written by the projection of each
append and equal after `agent-hub rebuild-projections`; and the one-time fill `orgs.fill_member_spans`, which writes
the earlier memberships the migration could not copy, per org under its row lock, restartable and only once
(02-data-model.md section 2.2, 08-monitoring.md section 6.3)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from agent_hub.jobs.runner import JobRunner
from agent_hub.orgs import jobs
from agent_hub.orgs.projections import fill_spans, rebuild_orgs
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id

SPANS = "SELECT org_id, principal_id, kind, joined_seq, removed_seq FROM hub.org_member_span ORDER BY 1, 2, 4"
CURSOR = "SELECT after_org::text, done FROM hub.org_member_span_fill"
START = "INSERT INTO hub.org_member_span_fill (id, after_org) VALUES (1, %s)"
"""A cursor row that stands after the given org (the fill went that far)."""


def leave_and_rejoin(world: World, draft: OrgDraft, member: Actor) -> None:
    """The member (a plain member of the default workgroup) is removed by the founder, with the rotations of the org
    and its default workgroup, and joins again."""
    admin = draft.founder
    draft.add("remove", admin, subject=member.id)
    wraps = []
    for scope, scope_id in (("org", draft.id), ("wg", draft.default_wg)):
        rows = world.rows("SELECT max(epoch) FROM hub.scope_epoch WHERE scope = %s AND scope_id = %s", scope, scope_id)
        epoch = int(rows[0][0]) + 1
        draft.add("rotate", admin, scope=scope, scope_id=scope_id, epoch=epoch)
        wraps += draft.wraps(admin, scope, scope_id, epoch, [admin])
    response = draft.post(admin, wraps)
    assert response.status_code == 200, response.text
    world.join(draft, member)


def as_migrated(world: World) -> None:
    """The state right after migration `20261215074814_org_member_span`: only the newest membership of every member,
    and the fill not yet run."""
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.org_member_span")
        connection.execute(
            "INSERT INTO hub.org_member_span (org_id, principal_id, kind, joined_seq, removed_seq)"
            " SELECT org_id, principal_id, kind, joined_seq, removed_seq FROM hub.org_member"
        )
        # no cursor row yet: the job's first pass writes it
        connection.execute("DELETE FROM hub.org_member_span_fill")


def rebuilt(world: World) -> list[tuple[Any, ...]]:
    """The spans `agent-hub rebuild-projections` writes (rolled back)."""
    with world.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        rebuild_orgs(connection, world.hub.config)
        return connection.execute(SPANS).fetchall()


def context(world: World) -> SimpleNamespace:
    return SimpleNamespace(pool=world.hub.pool, config=world.hub.config)


def test_a_member_that_left_and_joined_again_keeps_both_spans_and_a_rebuild_writes_the_same(world: World) -> None:
    draft = world.public_org()
    admin = draft.founder
    member = world.user()
    world.join(draft, member)
    (first,) = world.rows("SELECT joined_seq FROM hub.org_member WHERE principal_id = %s", member.id)
    leave_and_rejoin(world, draft, member)
    (second,) = world.rows("SELECT joined_seq FROM hub.org_member WHERE principal_id = %s", member.id)
    spans = world.rows(
        "SELECT kind, joined_seq, removed_seq FROM hub.org_member_span WHERE principal_id = %s ORDER BY joined_seq",
        member.id,
    )
    # the earlier membership keeps its end; the newest one runs and is the `org_member` row
    assert [span[:2] for span in spans] == [("user", first[0]), ("user", second[0])]
    assert first[0] < spans[0][2] < second[0]
    assert spans[1][2] is None
    # the founder's one membership
    assert world.rows("SELECT joined_seq, removed_seq FROM hub.org_member_span WHERE principal_id = %s", admin.id) == [
        (0, None)
    ]
    incremental = world.rows(SPANS)
    assert rebuilt(world) == incremental
    with world.hub.pool.connection() as connection, connection.transaction():
        assert rebuild_orgs(connection, world.hub.config) == 1
    assert world.rows(SPANS) == incremental


def test_the_fill_writes_the_earlier_memberships_once_and_leaves_other_orgs_as_they_are(world: World) -> None:
    """After the migration only the newest membership is there; the fill writes the earlier ones of every org, so the
    table equals the rebuild; an org without a rejoin keeps its rows, and a done fill reads its cursor only."""
    quiet = world.public_org()
    world.join(quiet, world.user())
    draft = world.public_org()
    member = world.user()
    world.join(draft, member)
    leave_and_rejoin(world, draft, member)
    expected = world.rows(SPANS)
    as_migrated(world)
    quiet_rows = world.rows("SELECT * FROM hub.org_member_span WHERE org_id = %s ORDER BY 2, 3", quiet.id)
    assert len(world.rows("SELECT * FROM hub.org_member_span WHERE principal_id = %s", member.id)) == 1
    assert jobs.fill_member_spans(context(world)) == 2
    assert world.rows(SPANS) == expected == rebuilt(world)
    assert world.rows("SELECT * FROM hub.org_member_span WHERE org_id = %s ORDER BY 2, 3", quiet.id) == quiet_rows
    assert world.rows(CURSOR) == [(max(quiet.id, draft.id), True)]
    # done: a further pass (the hourly one, or the next start) changes nothing
    assert jobs.fill_member_spans(context(world)) == 0
    assert world.rows(SPANS) == expected


def test_a_stopped_fill_restarts_after_the_last_org_done(world: World) -> None:
    orgs = []
    for _ in range(2):
        draft = world.public_org()
        member = world.user()
        world.join(draft, member)
        leave_and_rejoin(world, draft, member)
        orgs.append(draft)
    expected = world.rows(SPANS)
    as_migrated(world)
    first, second = sorted(draft.id for draft in orgs)
    # one org done, then the process stopped: its transaction committed the cursor with its rows
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(START, (None,))
        assert jobs.fill_next(connection, world.hub.config.platform_root_key)
    assert world.rows(CURSOR) == [(first, False)]
    # a step that did not commit leaves the cursor and the rows as they were
    before = world.rows(SPANS)
    with world.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        assert jobs.fill_next(connection, world.hub.config.platform_root_key)
    assert world.rows(CURSOR) == [(first, False)]
    assert world.rows(SPANS) == before
    assert jobs.fill_member_spans(context(world)) == 1
    assert world.rows(CURSOR) == [(second, True)]
    assert world.rows(SPANS) == expected


def test_a_join_during_the_fill_of_its_org_waits_for_it_and_is_kept(world: World) -> None:
    """The fill holds the org row's lock, which every append takes first: a join waits until the fill committed, then
    projects on top of it, so nothing is lost and the result equals the rebuild."""
    draft = world.public_org()
    member = world.user()
    world.join(draft, member)
    leave_and_rejoin(world, draft, member)
    as_migrated(world)
    found = world.rows("SELECT id::text FROM hub.org WHERE id < %s ORDER BY id DESC LIMIT 1", draft.id)
    earlier = found[0][0] if found else None
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(START, (earlier,))
        assert jobs.fill_next(connection, world.hub.config.platform_root_key)
        newcomer = world.user()
        joining = threading.Thread(target=world.join, args=(draft, newcomer))
        joining.start()
        # the join waits for the fill's lock of the org row (`lock_waits`, not a fixed sleep)
        until_waiting(world.hub.pool, what="the join")
        assert joining.is_alive()
    joining.join(30)
    assert not joining.is_alive()
    assert world.rows("SELECT count(*) FROM hub.org_member_span WHERE principal_id = %s", newcomer.id) == [(1,)]
    assert world.rows(SPANS) == rebuilt(world)


def test_without_a_cursor_row_the_first_pass_writes_it_and_an_unknown_org_is_skipped(world: World) -> None:
    draft = world.public_org()
    rows = world.rows(SPANS)
    key = world.hub.config.platform_root_key
    with world.hub.pool.connection() as connection, connection.transaction():
        # an org that is not there is left alone: no row written, nothing raised
        fill_spans(connection, UUID(new_id()), key)
        assert connection.execute(SPANS).fetchall() == rows
        connection.execute("DELETE FROM hub.org_member_span_fill")
        # a step without the row does nothing
        assert jobs.fill_next(connection, key) is None
        assert jobs.retry_next(connection, key, set()) is None
    # the pass writes the row and sweeps every org (here the one org, which stays as it is)
    assert jobs.fill_member_spans(context(world)) == 1
    assert world.rows(CURSOR) == [(draft.id, True)]
    assert world.rows(SPANS) == rows
    assert world.rows("SELECT count(*) FROM hub.org_member_span WHERE org_id = %s", draft.id) == [(1,)]


def orgs_with_a_rejoin(world: World, count: int) -> list[OrgDraft]:
    """`count` orgs, each with a member that left and joined again, sorted by ID."""
    found = []
    for _ in range(count):
        draft = world.public_org()
        member = world.user()
        world.join(draft, member)
        leave_and_rejoin(world, draft, member)
        found.append(draft)
    return sorted(found, key=lambda draft: draft.id)


def spans_of(world: World, org: str) -> list[tuple[Any, ...]]:
    return world.rows(
        "SELECT principal_id, joined_seq, removed_seq FROM hub.org_member_span WHERE org_id = %s ORDER BY 1, 2", org
    )


def test_a_damaged_log_between_two_good_ones_is_recorded_and_filled_once_it_verifies(world: World) -> None:
    """The start goes on past an org whose stored log does not verify: the good orgs are filled, the damaged one keeps
    its newest memberships and is recorded; every later pass retries it once, fills it after its log was repaired and
    then forgets it; a finished fill reads its one row only."""
    first, damaged, last = orgs_with_a_rejoin(world, 3)
    expected = {draft.id: spans_of(world, draft.id) for draft in (first, damaged, last)}
    as_migrated(world)
    newest = spans_of(world, damaged.id)
    (head,) = world.rows("SELECT log_head_hash FROM hub.org WHERE id = %s", damaged.id)
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.org SET log_head_hash = %s WHERE id = %s", ("0" * len(head[0]), damaged.id))
    # the start: the job at start runs as the app runs it, and succeeds
    runner = JobRunner(jobs.JOBS, context(world))
    asyncio.run(runner.prepare())
    assert spans_of(world, first.id) == expected[first.id]
    assert spans_of(world, last.id) == expected[last.id]
    assert spans_of(world, damaged.id) == newest
    assert world.rows("SELECT done, pending::text[] FROM hub.org_member_span_fill") == [(True, [damaged.id])]
    # further passes while the log stays damaged change nothing
    for _ in range(2):
        assert jobs.fill_member_spans(context(world)) == 0
        assert world.rows("SELECT pending::text[] FROM hub.org_member_span_fill") == [([damaged.id],)]
    # the log verifies again: the next pass fills the org and forgets it, the one after reads the cursor only
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.org SET log_head_hash = %s WHERE id = %s", (head[0], damaged.id))
    assert jobs.fill_member_spans(context(world)) == 1
    assert spans_of(world, damaged.id) == expected[damaged.id]
    assert world.rows("SELECT done, pending::text[] FROM hub.org_member_span_fill") == [(True, [])]
    assert jobs.fill_member_spans(context(world)) == 0
    assert world.rows(SPANS) == rebuilt(world)


def test_a_stop_after_a_recorded_org_restarts_after_it(world: World) -> None:
    damaged, last = orgs_with_a_rejoin(world, 2)
    expected = spans_of(world, last.id)
    as_migrated(world)
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.org SET log_head_hash = %s WHERE id = %s", ("0" * 64, damaged.id))
    found = world.rows("SELECT id::text FROM hub.org WHERE id < %s ORDER BY id DESC LIMIT 1", damaged.id)
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(START, (found[0][0] if found else None,))
        # the damaged org is recorded and passed; the process stops right after
        assert jobs.fill_next(connection, world.hub.config.platform_root_key) == (UUID(damaged.id), False)
    assert world.rows(CURSOR) == [(damaged.id, False)]
    # the next start goes on after it, then retries it once (still damaged)
    assert jobs.fill_member_spans(context(world)) == 1
    assert spans_of(world, last.id) == expected
    assert world.rows("SELECT done, pending::text[] FROM hub.org_member_span_fill") == [(True, [damaged.id])]


def test_the_fill_commits_without_waiting_for_the_disk_and_only_itself(world: World) -> None:
    """`synchronous_commit` is off for the transaction that writes the cursor row, for each step of the sweep and for
    each retry of a recorded org (ADR-1191, module docstring of `agent_hub.orgs.jobs`); the connection has it on again
    afterwards."""
    (damaged,) = orgs_with_a_rejoin(world, 1)
    as_migrated(world)
    (head,) = world.rows("SELECT log_head_hash FROM hub.org WHERE id = %s", damaged.id)
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.org SET log_head_hash = %s WHERE id = %s", ("0" * len(head[0]), damaged.id))
    found = world.rows("SELECT id::text FROM hub.org WHERE id < %s ORDER BY id DESC LIMIT 1", damaged.id)
    key = world.hub.config.platform_root_key
    org = UUID(damaged.id)
    show = "SHOW synchronous_commit"

    def enter(connection: Any) -> bool:
        return bool(connection.execute(jobs.ENTER).rowcount == 1)

    def sweep(connection: Any) -> bool:
        # the cursor stands right before the damaged org, so the step reaches it and records it
        connection.execute(
            "UPDATE hub.org_member_span_fill SET after_org = %s WHERE id = 1", (found[0][0] if found else None,)
        )
        return jobs.fill_next(connection, key) == (org, False)

    def retry(connection: Any) -> bool:
        return jobs.retry_next(connection, key, set()) == (org, False)

    steps: tuple[Callable[[Any], bool], ...] = (enter, sweep, retry)
    with world.hub.pool.connection() as connection:
        for step in steps:
            with connection.transaction():
                assert step(connection)
                assert connection.execute(show).fetchone() == ("off",)
            with connection.transaction():
                assert connection.execute(show).fetchone() == ("on",)
    # the steps stored what a pass stores: the recorded org, filled by the next pass once its log verifies again
    assert world.rows("SELECT pending::text[] FROM hub.org_member_span_fill") == [([damaged.id],)]
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.org SET log_head_hash = %s WHERE id = %s", (head[0], damaged.id))
    assert jobs.fill_member_spans(context(world)) >= 1
    assert world.rows("SELECT done, pending::text[] FROM hub.org_member_span_fill") == [(True, [])]
    assert world.rows(SPANS) == rebuilt(world)


def test_the_fill_is_a_job_at_start() -> None:
    job, totals = jobs.JOBS
    assert (job.name, job.interval_seconds, job.at_start) == ("orgs.fill_member_spans", 3600.0, True)
    # the area's second job: the totals of the accounts and access (ADR-1811 section 5), periodic, not at start
    assert (totals.name, totals.interval_seconds, totals.at_start) == ("orgs.access_totals", 10.0, False)
