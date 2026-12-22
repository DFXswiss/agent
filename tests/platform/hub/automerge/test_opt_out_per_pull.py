"""U-HUB-automerge (ADR-695 section 10, amendment of 2026-12-22; ADR-1660 section 4): an auto-merge `off` holds for the
pull request - across every link of every session and task the hub keeps for it, also a link a later session creates -,
the strictest setting wins, the link's answer shows that effective setting, and the merge executor checks it again right
before its write (`store.PULL_OFF`, `merging.requests.PULL_OFF`, `executor._authority`).

Red on the old state (incident of 2026-12-22, DFXswiss/app#1981): `off` held only for the one link it was set on; an
older session's link of the same task and pull request stayed `inherit`, a person's merge order covered it, and the hub
merged the pull request through it."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.automerge import store
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import executor, policy
from tests.platform.hub.automerge.support import NUMBER, SEALED, _mapped
from tests.platform.hub.automerge.test_decision import decided, facts, merge_item, ready, setting, shown
from tests.platform.hub.automerge.test_executor_handover import kept, merging_policy_configure
from tests.platform.hub.automerge.test_merge_orders import UNCLASSED, order, owner
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.tasks.support import audit_rows

OTHER_TAG = "B" * 42 + "A"


def other_link(checkpoints: Checkpoints, task: str, *, epoch: int, value: str | None) -> tuple[str, int, str]:
    """Another link of the scene's pull request (`support.core`): of `task` under the key epoch `epoch`, as a session's
    `pushed` involvement maps it, with its own setting `value` (None: none, `inherit`). Its key."""
    desk = checkpoints.outbox.desk
    repo = _mapped(checkpoints, TAG)
    session, involvement = uuid7(), uuid7()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, now())",
        desk.wg,
        epoch,
        OTHER_TAG,
        task,
        session,
    )
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'pushed', %s, now(), now())",
        involvement,
        desk.wg,
        epoch,
        OTHER_TAG,
        task,
        session,
        SEALED,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pushed', 'operation', now())",
        involvement,
        desk.org,
        repo,
        NUMBER,
        task,
        session,
        involvement,
    )
    if value is not None:
        desk.execute(
            "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
            " VALUES (%s, %s, %s, %s, '{}', %s, now())",
            desk.wg,
            epoch,
            OTHER_TAG,
            value,
            checkpoints.scene.writer.id,
        )
    return (str(desk.wg), epoch, OTHER_TAG)


def link_of(checkpoints: Checkpoints, key: tuple[str, int, str]) -> store.Link:
    with checkpoints.outbox.desk.hub.pool.connection() as connection:
        return store.links(connection, [key])[key]


def requests(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in checkpoints.outbox.desk.rows("SELECT state, reason FROM hub.merge_request")]


def covered(checkpoints: Checkpoints) -> str:
    """The scene's link set `inherit`, the workgroup handing over to the executor and a person's merge order covering
    the task's owner: every condition but the class holds, the order lifts the class. The task."""
    task, _session, _identity = ready(checkpoints)
    assert setting(checkpoints, "inherit")[0] == 200
    decided(checkpoints, merge_item(facts(guard="pending")))  # maps the link to its core pull request
    kept(checkpoints)
    policy.set_hand_over(True)
    status, body = order(checkpoints, person_id=owner(checkpoints, task), repo="Invented-Org/invented-core")
    assert status == 200, body
    return task


@pytest.mark.parametrize("other", ["same_task_other_session", "other_task"])
def test_an_off_of_another_link_of_the_pull_request_holds_it(checkpoints: Checkpoints, other: str) -> None:
    """The incident: the scene's link `inherit` under a merge order, another link of the same pull request `off` - of an
    older session of the same task (another key epoch) or of another task. The hub orders nothing, and the scene's link
    shows the effective setting `off`."""
    task = covered(checkpoints)
    owner_task = task if other == "same_task_other_session" else checkpoints.outbox.session()[0]
    other_link(checkpoints, owner_task, epoch=2, value="off")
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found == {"state": "waiting", "reason": None, "attempt": None}  # the answer of a link set `off` itself
    assert requests(checkpoints) == []
    answer = shown(checkpoints)
    assert (answer["setting"], answer["effective"]) == ("off", False)
    assert [row[3]["event"] for row in audit_rows(checkpoints.outbox.desk, store.AUDIT)].count("ordered") == 0


def test_without_an_off_the_merge_order_merges_as_before(checkpoints: Checkpoints) -> None:
    """The control: the other link `inherit` (or `on`) holds nothing, so the order merges through the scene's link."""
    task = covered(checkpoints)
    other_link(checkpoints, task, epoch=2, value="inherit")
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging", found
    assert requests(checkpoints) == [("queued", None)]


def test_the_newest_sessions_off_holds_an_older_and_a_later_link(checkpoints: Checkpoints) -> None:
    """The scene's link `off` (the newest session's): an older link left `inherit`, and a link a later session creates,
    count as `off` as well - a new session's link takes the opt-out over."""
    task = covered(checkpoints)
    assert setting(checkpoints, "off")[0] == 200
    key = other_link(checkpoints, task, epoch=2, value=None)
    later = link_of(checkpoints, key)
    assert (later.setting, later.candidate) == ("off", False)
    # the scene's own `off` taken back: the later link is `inherit` again
    assert setting(checkpoints, "inherit")[0] == 200
    assert link_of(checkpoints, key).setting == "inherit"


def test_the_executor_refuses_a_queued_request_once_any_link_is_set_off(checkpoints: Checkpoints) -> None:
    """Checked again at the hand-over: a request of the hub's merge order path queued before the opt-out is refused
    `opt_out` right before the write, and nothing is written; the link's next report takes the end as the hub's own stop
    (`STOPPED_BY_HUB`), which counts nothing against the head."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    task = covered(checkpoints)
    [found] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert found["state"] == "merging"
    other_link(checkpoints, task, epoch=2, value="off")
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)
    assert writer.calls == []
    assert requests(checkpoints) == [("refused", "opt_out")]
    [after] = decided(checkpoints, merge_item(facts(**UNCLASSED)))
    assert after == {"state": "waiting", "reason": None, "attempt": None}  # `off` now: no candidate, nothing again
    assert requests(checkpoints) == [("refused", "opt_out")]
    [(refusals,)] = checkpoints.outbox.desk.rows("SELECT refusals FROM hub.auto_merge_state WHERE tag = %s", TAG)
    assert refusals == 0


def test_the_open_count_agrees_with_the_answer(checkpoints: Checkpoints) -> None:
    """`store.WAITING_SQL` (the workgroup's count of waiting links) agrees with the link's answer: a link held by an
    `off` of another link of its pull request is no waiting link."""
    task = covered(checkpoints)
    other_link(checkpoints, task, epoch=2, value="off")
    desk = checkpoints.outbox.desk
    statement = (
        "SELECT count(*) FILTER (WHERE "
        + store.WAITING_SQL
        + ") FROM hub.pr_link"
        + store.WAITING_JOINS
        + " WHERE pr_link.wg_id = %s AND pr_link.tag = %s"
    ).format(link="pr_link")
    assert desk.rows(statement, desk.wg, TAG) == [(0,)]
    assert shown(checkpoints)["state"] is None
