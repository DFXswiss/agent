"""U-HUB-merging handoff conditions (ADR-1661 steps 3 and 4, ADR-1660 section 4): a merge the hub's pull request
orchestration handed over (origin `coordinator`) goes through the executor only while the workgroup has a link of the
pull request that auto-merge would still take, has its merge account, and no link of the pull request has conditions of
its own, because the orchestration's assessor reads none of the three.

The cases hand over with the shadow job and run the executor with an engine that passes the head and a writer that
would merge it, against a real PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, policy, requests
from agent_hub.prflow import jobs, store
from tests.platform.hub.automerge.test_decision import company
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.merging.support import Engine, Writer, base_unmoved, involve, own, pull, repo_id, switch_on
from tests.platform.hub.merging.test_prflow_handoff import Clean, _sweep

NUMBER = 7
CLOSE = "UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s"
OUTCOME = "UPDATE hub.pr_link SET outcome = 'closed', outcome_at = now(), outcome_seen_at = now() WHERE tag = %s"
STOPPED = (
    "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at)"
    " SELECT wg_id, epoch, tag, 'stopped', 'stopped', 3, now() FROM hub.pr_link WHERE tag = %s"
)


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    jobs._after[0] = store.FIRST
    shipped = jobs.ASSESSOR[0]
    jobs.ASSESSOR[0] = Clean()
    yield
    jobs.ASSESSOR[0] = shipped


def account(checkpoints: Checkpoints) -> str:
    """The workgroup switched on with a merge account; its ID."""
    identity = company(checkpoints)
    switch_on(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.auto_merge_release SET identity_id = %s WHERE wg_id = %s", identity, checkpoints.outbox.desk.wg
    )
    return identity


def owned(checkpoints: Checkpoints) -> tuple[str, str]:
    """The pull request with the link its task owns; the task and the link's tag."""
    task = pull(checkpoints, NUMBER)
    return task, own(checkpoints, NUMBER, task)


def unlisted(checkpoints: Checkpoints, *, closed: bool) -> tuple[str, str]:
    """An unlisted row of the same repository name with a task that owns a link of the pull request; row and task."""
    desk, ident = checkpoints.outbox.desk, str(uuid7())
    task, _session = checkpoints.outbox.session()
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, 'dfxswiss/agent', now() - interval '2 days', now() - interval '1 day', 'ok', 60)",
        ident,
        desk.org,
    )
    own(checkpoints, NUMBER, task, repo=ident)
    if closed:
        desk.execute(CLOSE, task)
    return ident, task


def link(
    checkpoints: Checkpoints, task: str, conditions: dict[str, Any], *, wg: str | None = None, repo: str | None = None
) -> None:
    """A link of the pull request, set `inherit` with `conditions`, in the workgroup `wg` (the scene's by default) and
    the repository row `repo` (the listed one by default)."""
    desk = checkpoints.outbox.desk
    key = (wg or str(desk.wg), 1, TAG)
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, %s, %s, %s, %s,"
        " now())",
        *key,
        task,
        uuid7(),
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, repo_id, number)"
        " VALUES (%s, %s, %s, 'inherit', %s, %s, now(), %s, %s)",
        *key,
        Jsonb(conditions),
        checkpoints.scene.writer.id,
        repo or repo_id(checkpoints),
        NUMBER,
    )


def handed(checkpoints: Checkpoints) -> None:
    """The pull request handed over by one pass of the shadow job, its request pinned to the engine's version."""
    policy.configure(assessor=Engine())
    assert _sweep(checkpoints)["handoff:enqueued"] == 1


def executed(checkpoints: Checkpoints) -> tuple[Any, Any, int]:
    """One pass of the executor on a head that contains its base: the state and reason of the request, and how often
    the writer was called."""
    base_unmoved(checkpoints, NUMBER)
    hub, writer = checkpoints.outbox.hub, Writer()
    executor.run_pass(hub.pool, hub.clock, assessor=Engine(), writer=writer)
    [(state, reason)] = checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request")
    return state, reason, len(writer.calls)


@pytest.mark.parametrize("conditions", [None, {}, {"github_approvals": 0, "checks": [], "quiet_minutes": 0}])
def test_without_conditions_of_a_link_the_handed_over_request_is_merged(
    checkpoints: Checkpoints, conditions: dict[str, Any] | None
) -> None:
    """The control: with a link auto-merge would take and a merge account the executor merges what was handed over."""
    account(checkpoints)
    task, _tag = owned(checkpoints)
    if conditions is not None:
        link(checkpoints, task, conditions)
    handed(checkpoints)
    assert executed(checkpoints) == ("merged", None, 1)


@pytest.mark.parametrize("conditions", [{"github_approvals": 1}, {"checks": ["tests"]}, {"quiet_minutes": 30}])
@pytest.mark.parametrize("elsewhere", [False, True], ids=["own workgroup", "another workgroup"])
def test_a_link_with_conditions_of_its_own_is_left_to_auto_merge(
    checkpoints: Checkpoints, conditions: dict[str, Any], elsewhere: bool
) -> None:
    account(checkpoints)
    task, _tag = owned(checkpoints)
    link(checkpoints, task, conditions, wg=str(uuid7()) if elsewhere else None)
    handed(checkpoints)
    assert executed(checkpoints) == ("refused", "link_conditions", 0)


def test_conditions_set_after_the_handoff_hold_before_the_write(checkpoints: Checkpoints) -> None:
    """A person sets a condition while the engine assesses: the second check, right before the write, refuses."""
    account(checkpoints)
    task, _tag = owned(checkpoints)
    handed(checkpoints)
    engine, writer = Engine(during=lambda: link(checkpoints, task, {"github_approvals": 1})), Writer()
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)
    assert checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request") == [
        ("refused", "link_conditions")
    ]
    assert writer.calls == []


@pytest.mark.parametrize("missing", ["never set", "enablement removed"])
def test_without_a_merge_account_nothing_is_merged(checkpoints: Checkpoints, missing: str) -> None:
    if missing == "enablement removed":
        identity = account(checkpoints)
        checkpoints.outbox.desk.execute("DELETE FROM hub.github_enablement WHERE identity_id = %s", identity)
    owned(checkpoints)
    handed(checkpoints)
    assert executed(checkpoints) == ("refused", "no_merge_account", 0)


@pytest.mark.parametrize("ended", ["task closed", "link with an outcome", "auto-merge stopped"])
@pytest.mark.parametrize("before", [True, False], ids=["before the handoff", "after the handoff"])
def test_a_link_auto_merge_would_not_take_orders_no_merge(checkpoints: Checkpoints, ended: str, before: bool) -> None:
    """Auto-merge takes no link of a closed task, none with an outcome and none it stopped after its refusals: such a
    pull request is not handed over, and one already handed over is not merged. A task that read the pull request in
    the same workgroup stays open all along and changes nothing."""
    account(checkpoints)
    task, tag = owned(checkpoints)
    reader, _session = checkpoints.outbox.session()
    involve(checkpoints, NUMBER, reader, tag, "read")
    statement, value = {
        "task closed": (CLOSE, task),
        "link with an outcome": (OUTCOME, tag),
        "auto-merge stopped": (STOPPED, tag),
    }[ended]
    desk = checkpoints.outbox.desk
    if before:
        desk.execute(statement, value)
        assert _sweep(checkpoints)["handoff:unlinked"] == 1
        assert desk.rows("SELECT 1 FROM hub.merge_request") == []
        return
    handed(checkpoints)
    desk.execute(statement, value)
    assert executed(checkpoints) == ("refused", "task_closed", 0)


def test_a_task_of_another_workgroup_that_read_the_pull_request_takes_no_handoff(checkpoints: Checkpoints) -> None:
    """The reader's involvement is the newest one and belongs to another workgroup, which holds no link of the pull
    request: the request stays with the workgroup whose task owns the link."""
    account(checkpoints)
    owned(checkpoints)
    desk, elsewhere, reader = checkpoints.outbox.desk, str(uuid7()), str(uuid7())
    desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', now(), now(), now())",
        reader,
        desk.org,
        elsewhere,
        checkpoints.scene.writer.id,
    )
    involve(checkpoints, NUMBER, reader, TAG, "read", wg=elsewhere)
    handed(checkpoints)
    assert desk.rows("SELECT wg_id::text FROM hub.merge_request") == [(str(desk.wg),)]
    assert executed(checkpoints) == ("merged", None, 1)


@pytest.mark.parametrize("open_in", ["listed", "unlisted"])
def test_only_a_link_of_the_listed_repository_counts(checkpoints: Checkpoints, open_in: str) -> None:
    """An unlisted row of the same name neither lends its open task nor holds with its closed one; a statement that
    takes either row fails one of the two cases, whichever row it reads first (Review 2 of #3283)."""
    account(checkpoints)
    task, _tag = owned(checkpoints)
    handed(checkpoints)
    if open_in == "unlisted":
        checkpoints.outbox.desk.execute(CLOSE, task)
    unlisted(checkpoints, closed=open_in == "listed")
    expected = ("merged", None, 1) if open_in == "listed" else ("refused", "task_closed", 0)
    assert executed(checkpoints) == expected


def test_conditions_of_a_link_of_the_unlisted_row_still_hold(checkpoints: Checkpoints) -> None:
    account(checkpoints)
    owned(checkpoints)
    handed(checkpoints)
    old, task = unlisted(checkpoints, closed=False)
    link(checkpoints, task, {"github_approvals": 1}, repo=old)
    assert executed(checkpoints) == ("refused", "link_conditions", 0)


def test_a_repository_renamed_after_the_handoff_merges_nothing(checkpoints: Checkpoints) -> None:
    """Without the request's repository nothing can be judged, so the hold itself fails closed, before the executor's
    own facts of the pull request answer the same reason."""
    account(checkpoints)
    owned(checkpoints)
    handed(checkpoints)
    desk = checkpoints.outbox.desk
    keys: dict[str, Any] = {"org": desk.org, "wg": desk.wg, "repo": "dfxswiss/agent", "number": NUMBER}
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert requests.coordinator_hold(connection, **keys) is None
    desk.execute("UPDATE hub.core_repo SET full_name = 'dfxswiss/renamed' WHERE id = %s", repo_id(checkpoints))
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert requests.coordinator_hold(connection, **keys) == "pull_unknown"
    assert executed(checkpoints) == ("refused", "pull_unknown", 0)
