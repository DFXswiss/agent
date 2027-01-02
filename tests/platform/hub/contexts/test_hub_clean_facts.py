"""U-HUB-tasks (ADR-4681 section 1): a merge the hub booked and whose clean reviews it read itself keeps no task open.

Two tasks of 2026-12-31 rebuilt: 01a2c7f1 (three merges booked by the hub, `task.complete` succeeded, closed by a person
five minutes later) and 01a2c659 (nine, closed by a person after 21 minutes). Red on the old state: the hub's booking
left the merge waiting for review facts only a device brings (`obligations.waits_for_facts`), so neither
`completion.agent_done` nor the job `contexts.pulls_done` booked the task until the device's next report."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import jobs
from agent_hub.crypto.ids import uuid7
from agent_hub.tasks import hub_outcomes, obligations
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_hub_booking import context_of, ended
from tests.platform.hub.contexts.test_hub_outcomes import task_of
from tests.platform.hub.contexts.test_pr_outcomes import item, report
from tests.platform.hub.contexts.test_pr_watch_pull import HEAD, NUMBER, CoreOrg, bound, core_org
from tests.platform.hub.contexts.test_pulls_done import next_step, settle
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org"]
pytestmark = without_auto_fix

CLEAN = (
    "review1_count = 1, review1_result = 'no_defect', review1_on_head = true, review2_count = 1,"
    " review2_result = 'no_defect', review2_on_head = true"
)


@pytest.fixture(autouse=True)
def fresh_cursors() -> Iterator[None]:
    hub_outcomes.CURSORS.clear()
    yield
    hub_outcomes.CURSORS.clear()


def _booked(checkpoints: Checkpoints, core_org: CoreOrg) -> tuple[str, str, str]:
    """The task still works; its pull request merged with both reviews clean, read by the hub, and the hub booked the
    merge. The task, its session and the repository."""
    repo, _updated = bound(checkpoints, core_org)
    task, session = task_of(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(f"UPDATE hub.core_pull SET {CLEAN} WHERE number = %s", NUMBER)
    ended(checkpoints, "merged", checkpoints.outbox.hub.clock() - timedelta(minutes=1))
    done = hub_outcomes.sweep(context_of(checkpoints))
    assert done is not None
    assert done.booked == 1
    assert desk.rows("SELECT review1, review2 FROM hub.merge_review") == [(None, None)]  # no device read them yet
    return task, session, repo


def _waits(checkpoints: Checkpoints, task: str) -> bool:
    with checkpoints.outbox.hub.pool.connection() as connection:
        return UUID(task) in obligations.waits_for_facts(connection, {UUID(task)})


def _state(checkpoints: Checkpoints, task: str) -> tuple[Any, ...]:
    desk = checkpoints.outbox.desk
    return tuple(desk.rows("SELECT state, completed_by FROM hub.task WHERE id = %s", task)[0])


def test_the_job_closes_a_task_whose_merges_the_hub_read_as_clean(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """01a2c659: the turn ended long after the last merge, and no device report followed."""
    task, session, _repo = _booked(checkpoints, core_org)
    settle(checkpoints, task, session)
    assert next_step(checkpoints, task) == "continues"  # ADR-4783: the record knows the same as the job
    assert jobs.pulls_done(context_of(checkpoints)) == 1
    assert _state(checkpoints, task) == ("closed", "system")
    [close] = audit_rows(checkpoints.outbox.desk, "task.close")
    assert (close[0], close[3]["reason"], close[3]["pulls"]) == ("hub", "pulls_done", 1)
    assert jobs.pulls_done(context_of(checkpoints)) == 0


def test_the_agents_own_report_closes_the_task_at_the_end_of_its_turn(
    checkpoints: Checkpoints, core_org: CoreOrg, fleet: Fleet
) -> None:
    """01a2c7f1: `task.complete` succeeded in the turn that followed the last merge."""
    task, session, _repo = _booked(checkpoints, core_org)
    ops = Ops(checkpoints.outbox, fleet)
    operation, answer = ops.decide(session, "task.complete")
    assert answer == {"state": "accepted"}
    ops.finish(operation)
    ops.hub.clock.advance(5)
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, "idle"))[0][1] == "ok"
    assert _state(checkpoints, task) == ("closed", "agent")


def _blocker(checkpoints: Checkpoints, repo: str) -> None:
    [(org, wg, task, session)] = checkpoints.outbox.desk.rows(
        "SELECT t.org_id, t.wg_id, t.id, s.id FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
        " JOIN hub.session s ON s.id = l.session_id LIMIT 1"
    )
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, 2, 1,"
        " ARRAY['model-a'], 1, 0, 0)",
        *(str(uuid7()), org, wg, repo, NUMBER, HEAD, session, task, checkpoints.outbox.hub.clock()),
    )


UNCLEAR = {
    "review_1_with_defects": "review1_result = 'defects'",
    "review_2_with_defects": "review2_result = 'defects'",
    "review_2_missing": "review2_count = 0, review2_result = NULL, review2_on_head = false",
    "review_1_of_an_older_head": "review1_on_head = false",
    "review_2_not_parsed": "review2_result = 'invalid'",
    "row_of_the_delivery_alone": "written_by = 'delivery', delivery_seq = 1",
    "read_before_the_merge": "read_at = merged_at - interval '1 second'",
}


@pytest.mark.parametrize(
    "case", [*sorted(UNCLEAR), "blocker_recorded", "read_only_for_the_overview", "coordinator_mode"]
)
def test_anything_but_clean_reviews_waits_for_the_device_as_before(
    checkpoints: Checkpoints, core_org: CoreOrg, case: str
) -> None:
    """ADR-1153: the absence of facts, and every fact that is not clean, is never taken as clean reviews. A task a
    person put into the mode `coordinator` behaves as before."""
    task, session, repo = _booked(checkpoints, core_org)
    assert not _waits(checkpoints, task)
    desk = checkpoints.outbox.desk
    if case == "blocker_recorded":
        _blocker(checkpoints, repo)
    elif case == "coordinator_mode":
        desk.execute(
            "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at)"
            " SELECT id, 'coordinator', 1, 'on', owner_id, 'web', state_at FROM hub.task WHERE id = %s",
            task,
        )
    elif case == "read_only_for_the_overview":
        desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)
    else:
        desk.execute(f"UPDATE hub.core_pull SET {UNCLEAR[case]} WHERE number = %s", NUMBER)
    assert _waits(checkpoints, task)
    settle(checkpoints, task, session)
    assert next_step(checkpoints, task) != "continues"  # no close is promised that the job does not make
    assert jobs.pulls_done(context_of(checkpoints)) == 0
    assert _state(checkpoints, task)[0] == "idle"


def _kept_facts(checkpoints: Checkpoints, facts: str, head: str | None = None) -> None:
    """The kept facts of the pull request, built at `head` (None: at its own head)."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, number, org_id, coalesce(%s, head_sha), base, %s::jsonb, true, now(), now()"
        " FROM hub.core_pull WHERE number = %s ON CONFLICT (repo_id, number) DO UPDATE"
        " SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        head,
        facts,
        NUMBER,
    )


def test_a_merge_of_result_rows_alone_waits_for_no_review_facts(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """A pull request whose whole change is result rows of test runs gets no review (CONTRIBUTING.md, "A merge never
    waives Review 2 or any fix"): the merge the hub booked waits for no device's review facts once the kept facts of
    exactly the merged head say so, and the job closes its task. Without the fact, with the facts of another head, or
    with a review of the merged head that names a defect, it waits as before.

    Red on the old state: the link waited for reviews that nobody gives."""
    task, session, _repo = _booked(checkpoints, core_org)
    desk = checkpoints.outbox.desk
    none = "review1_count = 0, review1_result = NULL, review1_on_head = false, " + UNCLEAR["review_2_missing"]
    desk.execute(f"UPDATE hub.core_pull SET {none} WHERE number = %s", NUMBER)
    assert _waits(checkpoints, task)
    for facts, head in (("{}", None), ('{"rows_only": true}', "e" * 40), ('{"rows_only": "true"}', None)):
        _kept_facts(checkpoints, facts, head)
        assert _waits(checkpoints, task), (facts, head)
    _kept_facts(checkpoints, '{"rows_only": true}')
    assert not _waits(checkpoints, task)
    found = "review2_count = 1, review2_result = 'defects', review2_on_head = true"  # a defect of the merged head
    desk.execute(f"UPDATE hub.core_pull SET {found} WHERE number = %s", NUMBER)
    assert _waits(checkpoints, task)
    desk.execute(f"UPDATE hub.core_pull SET {none} WHERE number = %s", NUMBER)
    settle(checkpoints, task, session)
    assert jobs.pulls_done(context_of(checkpoints)) == 1
    assert _state(checkpoints, task) == ("closed", "system")


@pytest.mark.parametrize("run", [1, 2])
def test_only_a_defect_at_the_merged_head_holds_a_merge_of_result_rows_alone(
    checkpoints: Checkpoints, core_org: CoreOrg, run: int
) -> None:
    """The defect of a review of an earlier head says nothing of the merged one: the merged link of result rows alone
    waits for no device's facts then, and waits as before while the review with the defect is one of the merged head.

    Red on the old state: the defect of an earlier head kept the link waiting for facts of a review nobody gives."""
    task, session, _repo = _booked(checkpoints, core_org)
    desk = checkpoints.outbox.desk
    none = "review1_count = 0, review1_result = NULL, review1_on_head = false, " + UNCLEAR["review_2_missing"]
    desk.execute(f"UPDATE hub.core_pull SET {none} WHERE number = %s", NUMBER)
    _kept_facts(checkpoints, '{"rows_only": true}')
    assert not _waits(checkpoints, task)
    found = f"review{run}_count = 1, review{run}_result = 'defects', review{run}_on_head = "
    desk.execute(f"UPDATE hub.core_pull SET {found}true WHERE number = %s", NUMBER)
    assert _waits(checkpoints, task)  # a defect of the merged head
    desk.execute(f"UPDATE hub.core_pull SET {found}false WHERE number = %s", NUMBER)
    assert not _waits(checkpoints, task)  # the same defect, named at an earlier head
    settle(checkpoints, task, session)
    assert jobs.pulls_done(context_of(checkpoints)) == 1
    assert _state(checkpoints, task) == ("closed", "system")


@pytest.mark.parametrize("case", ["operation", "model_provider", "quota", "device_offline"])
def test_the_hubs_clean_facts_close_no_task_that_waits_or_whose_device_is_silent(
    checkpoints: Checkpoints, core_org: CoreOrg, fleet: Fleet, case: str
) -> None:
    """KONZEPT E-106: a wait is no end. The merge then waits for the facts of its device as before."""
    task, session, _repo = _booked(checkpoints, core_org)
    ops = Ops(checkpoints.outbox, fleet)
    if case == "operation":
        ops.decide(session, "github.get_checks")  # its end was never reported
    reason = "model_rate_limit" if case == "model_provider" else None
    ops.hub.clock.advance(5)
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, "idle", reason))[0][1] == "ok"
    if case == "quota":
        later = ops.hub.clock() + timedelta(hours=2)
        ops.desk.execute("UPDATE hub.session SET wait_until = %s WHERE id = %s", later, session)
    elif case == "device_offline":
        ops.desk.execute(
            "UPDATE hub.device SET offline_since = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
            *(ops.hub.clock(), session),
        )
    ops.hub.clock.advance(120)
    settle(checkpoints, task, session)
    assert _waits(checkpoints, task)
    assert jobs.pulls_done(context_of(checkpoints)) == 0
    assert _state(checkpoints, task)[0] == "idle"


def test_a_later_report_of_the_device_still_opens_an_obligation(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """The hub writes no facts in a device's name, so what the device read is taken as before."""
    _task, session, _repo = _booked(checkpoints, core_org)
    facts = {**item(session), "reviews": {"review1": "ok", "review2": "missing"}}
    status, body = report(checkpoints, facts)
    assert status == 200
    assert body["items"][0]["obligation"]["state"] == "review"
