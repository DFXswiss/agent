"""U-HUB-merging handoff conditions (ADR-1661 steps 3 and 4, ADR-1660 section 4): a merge the hub's pull request
orchestration handed over (origin `coordinator`) goes through the executor only while a task of the pull request is
open, the workgroup has its merge account and no link of the pull request has conditions of its own, because the
orchestration's assessor reads none of the three.

Every case hands over with the shadow job and runs the executor with an engine that passes the head and a writer that
would merge it, against a real PostgreSQL. Red before this change: the executor merged every one of them (Review 1 of
#3240)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, policy
from agent_hub.prflow import jobs, store
from tests.platform.hub.automerge.test_decision import company
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.merging.support import Engine, Writer, pull, repo_id, switch_on
from tests.platform.hub.merging.test_prflow_handoff import Clean, _sweep

NUMBER = 7
CLOSE = "UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s"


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


def link(checkpoints: Checkpoints, task: str, conditions: dict[str, Any], *, wg: str | None = None) -> None:
    """A link of the pull request, set `inherit` with `conditions`, in the workgroup `wg` (the scene's by default)."""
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
        repo_id(checkpoints),
        NUMBER,
    )


def handed(checkpoints: Checkpoints) -> None:
    """The pull request handed over by one pass of the shadow job, its request pinned to the engine's version."""
    policy.configure(assessor=Engine())
    assert _sweep(checkpoints)["handoff:enqueued"] == 1


def executed(checkpoints: Checkpoints) -> tuple[Any, Any, int]:
    """One pass of the executor: the state and reason of the request, and how often the writer was called."""
    hub, writer = checkpoints.outbox.hub, Writer()
    executor.run_pass(hub.pool, hub.clock, assessor=Engine(), writer=writer)
    [(state, reason)] = checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request")
    return state, reason, len(writer.calls)


@pytest.mark.parametrize("conditions", [None, {}, {"github_approvals": 0, "checks": [], "quiet_minutes": 0}])
def test_without_conditions_of_a_link_the_handed_over_request_is_merged(
    checkpoints: Checkpoints, conditions: dict[str, Any] | None
) -> None:
    """The control: with an open task and a merge account the executor merges what was handed over."""
    account(checkpoints)
    task = pull(checkpoints, NUMBER)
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
    task = pull(checkpoints, NUMBER)
    link(checkpoints, task, conditions, wg=str(uuid7()) if elsewhere else None)
    handed(checkpoints)
    assert executed(checkpoints) == ("refused", "link_conditions", 0)


def test_conditions_set_after_the_handoff_hold_before_the_write(checkpoints: Checkpoints) -> None:
    """A person sets a condition while the engine assesses: the second check, right before the write, refuses."""
    account(checkpoints)
    task = pull(checkpoints, NUMBER)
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
    pull(checkpoints, NUMBER)
    handed(checkpoints)
    assert executed(checkpoints) == ("refused", "no_merge_account", 0)


def test_a_task_closed_after_the_handoff_merges_nothing(checkpoints: Checkpoints) -> None:
    account(checkpoints)
    task = pull(checkpoints, NUMBER)
    handed(checkpoints)
    checkpoints.outbox.desk.execute(CLOSE, task)
    assert executed(checkpoints) == ("refused", "task_closed", 0)


def test_a_repository_renamed_after_the_handoff_merges_nothing(checkpoints: Checkpoints) -> None:
    """Without the request's repository nothing can be judged, so the hold fails closed."""
    account(checkpoints)
    pull(checkpoints, NUMBER)
    handed(checkpoints)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET full_name = 'dfxswiss/renamed' WHERE id = %s", repo_id(checkpoints)
    )
    assert executed(checkpoints) == ("refused", "pull_unknown", 0)


def test_a_pull_request_with_only_closed_tasks_is_not_handed_over(checkpoints: Checkpoints) -> None:
    account(checkpoints)
    task = pull(checkpoints, NUMBER)
    checkpoints.outbox.desk.execute(CLOSE, task)
    assert _sweep(checkpoints)["handoff:unlinked"] == 1
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
