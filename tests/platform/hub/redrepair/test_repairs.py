"""U-HUB-redrepair: the hub orders one repair for each cause of a red branch and follows it until the branch is green
(ADR-4983; `agent_hub.redrepair`), against a real PostgreSQL: from the deliveries of GitHub to the order a session
gets."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub import redrepair
from agent_hub.agents import pinning
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.handling import task as handling
from agent_hub.measuring.rules import MOVED
from agent_hub.pulls.redbranch import rules
from agent_hub.redrepair import jobs, orders, store
from agent_hub.redrepair import signals as repair_signals
from agent_hub.sessions import compaction
from agent_hub.sessions.prompts import REPAIR_REASON
from agent_hub.workflowruns import jobs as sending
from agent_hub.workflowruns import store as runs
from agent_hub.workflowruns.sender import Sender
from tests.platform.hub.pulls.redbranch.support import MAX_AGE, sha
from tests.platform.hub.redrepair.support import MINUTE, OVER_HOUR, OVER_PAUSE, OVER_TEN, REPO, RUN, Red
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.workflowruns.support import ON, Coordinating, Provider

ROW = "repository/contracts"
FAILED_CHECK = ("ordered", "failed_check", 1)


# --- who gets the order ---


def test_two_pull_requests_that_break_the_branch_together_lead_to_one_new_task(red: Red) -> None:
    """Neither of them is the cause alone, so no task of theirs gets the order, but one of its own that names both."""
    first, _ = red.task(12)
    second, _ = red.task(13)
    red.broken(12, 13)
    assert red.pass_() == {"ordered": 1}
    [new] = set(red.tasks()) - {first, second}
    assert (red.repair(), red.orders()) == (FAILED_CHECK, [("order", 1, new, False, None)])
    owner, wg = red.rows("SELECT owner_id::text, wg_id::text FROM hub.task WHERE id = %s", new)[0]
    assert (owner, wg) == (red.ops.scene.writer.id, str(red.ops.desk.wg))
    assert red.rows("SELECT actor_kind FROM hub.audit WHERE action = 'task.create' AND task_id = %s", new) == [("hub",)]
    began = "SELECT reason FROM hub.session_transition WHERE session_id = %s AND seq = 1"
    assert red.rows(began, red.main(new)) == [(REPAIR_REASON,)]
    text = red.handed(new)
    for number in (12, 13):
        assert f"https://github.com/{REPO}/pull/{number}" in text
    assert (sha("c") in text, sha("a") in text) == (True, True)
    assert red.orders() == [("order", 1, new, True, None)]
    assert red.steps() == [("ordered", "failed_check"), ("delivered", "order")]


def test_the_new_task_keeps_what_applies_of_the_earlier_compaction(red: Red, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stored with the task (ADR-5798, `compaction_kept`), here for a model whose window is below the threshold."""
    monkeypatch.setattr(compaction, "window_of", lambda _catalog, _model: 200_000)
    closed, _ = red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    [new] = set(red.tasks()) - {closed}
    kept = {"chosen": True, "early": False, "tokens": None, "reason": "window"}
    assert red.rows("SELECT compaction FROM hub.task WHERE id = %s", new) == [(kept,)]


@pytest.mark.parametrize("state", ["working", "idle"])
def test_the_open_task_of_the_one_causing_pull_request_gets_the_order(red: Red, state: str) -> None:
    task, session = red.task(12, state=state)
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    assert red.tasks() == [task]
    assert red.orders() == [("order", 1, task, False, None)]
    assert red.main(task) == session  # no second session
    assert red.task_of(task)[1] == "urgent"
    raised = [(row[0], row[2], row[3]) for row in audit_rows(red.ops.desk, "task.fields")]
    assert raised == [("hub", task, {"urgency": "urgent"})]
    assert [notice["session_id"] for notice in red.notices()] == ([session] if state == "idle" else [])
    red.handed(task, "idle")
    assert red.notices() == []


def test_an_open_task_whose_session_ended_gets_a_new_session(red: Red) -> None:
    task, session = red.task(12, state="failed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    assert (red.tasks(), red.orders()) == ([task], [("order", 1, task, False, None)])
    assert red.main(task) != session
    red.handed(task)


def test_a_closed_task_of_the_causing_pull_request_leads_to_a_new_one_of_its_owner(red: Red) -> None:
    closed, _ = red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    [new] = set(red.tasks()) - {closed}
    assert [row[2] for row in red.orders()] == [new]
    assert red.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", new) == [(red.ops.scene.writer.id,)]
    assert red.rows("SELECT state FROM hub.task WHERE id = %s", closed) == [("closed",)]


def test_without_anybody_to_own_the_task_the_cause_says_so_until_somebody_does(red: Red) -> None:
    red.broken()
    assert red.pass_() == {"waiting": 1}
    assert (red.repair(), red.orders(), red.tasks()) == (("waiting", "no_owner", 0), [], [])
    assert red.pass_(MINUTE) == {}  # the same facts write nothing
    red.own()
    assert red.pass_(MINUTE) == {"ordered": 1}
    assert red.steps() == [("waiting", "no_owner"), ("ordered", "failed_check")]


def test_a_cause_without_a_pull_request_goes_to_the_owner_of_the_newest_merged_one(red: Red) -> None:
    """Nobody set an owner, and no pull request is in question."""
    older, newest = red.brought(8), red.brought(9)
    red.ops.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", red.ops.scene.reader.id, older)
    red.broken()
    assert red.pass_() == {"ordered": 1}
    [new] = set(red.tasks()) - {older, newest}
    owner = red.rows("SELECT owner_id::text, wg_id::text FROM hub.task WHERE id = %s", new)
    assert owner == [(red.ops.scene.writer.id, str(red.ops.desk.wg))]


def test_the_owner_of_the_newest_merged_pull_request_needs_the_right_to_write(red: Red) -> None:
    older, newest = red.brought(8), red.brought(9)
    red.ops.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", red.ops.scene.reader.id, newest)
    red.broken()
    assert red.pass_() == {"waiting": 1}
    assert (red.repair(), set(red.tasks())) == (("waiting", "no_owner", 0), {older, newest})


def test_an_owner_who_may_not_write_in_the_workgroup_gets_no_task(red: Red) -> None:
    task, _ = red.task(12, state="closed")
    red.ops.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", red.ops.scene.reader.id, task)
    red.broken(12)
    assert red.pass_() == {"waiting": 1}
    assert (red.repair(), red.tasks()) == (("waiting", "no_right", 0), [task])


def test_the_next_owner_follows_one_who_may_not_write_in_the_workgroup(red: Red) -> None:
    """Of two pull requests in question the newest names an owner who lost the right."""
    older, _ = red.task(12, state="closed")
    newest, _ = red.task(13, state="closed")
    red.owned(newest, red.ops.scene.reader)
    red.broken(12, 13)
    assert red.pass_() == {"ordered": 1}
    [new] = set(red.tasks()) - {older, newest}
    assert red.rows("SELECT owner_id::text FROM hub.task WHERE id = %s", new) == [(red.ops.scene.writer.id,)]


def test_an_open_causing_task_whose_owner_may_not_write_any_more_gets_no_order(red: Red) -> None:
    task, session = red.task(12, state="failed")
    before = red.task_of(task)
    red.owned(task, red.ops.scene.reader)
    red.own()
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    assert red.orders()[0][2] != task
    assert (red.main(task), red.task_of(task)) == (session, before)  # neither a session nor priority 1


def test_a_rested_task_whose_owner_may_not_write_any_more_gets_no_second_attempt(red: Red) -> None:
    task, _ = red.task(12, state="idle")
    red.broken(12)
    red.pass_()
    red.handed(task, "idle")
    red.move(red.main(task), "idle")
    assert red.pass_(OVER_HOUR) == {"paused": 1}
    red.owned(task, red.ops.scene.reader)
    red.own()
    assert red.pass_(OVER_PAUSE) == {"ordered": 1}
    assert [row[2] == task for row in red.orders()] == [True, False]


def test_the_setting_of_the_repository_goes_before_the_owner_of_the_pull_request(red: Red) -> None:
    task, _ = red.task(12, state="closed")
    red.ops.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", red.ops.scene.reader.id, task)
    red.own()
    red.broken(12)
    assert red.pass_() == {"ordered": 1}


def test_it_works_without_hub_leads_and_without_the_coordinator(red: Red) -> None:
    red.task(12, 13, state="closed")
    red.broken(12, 13)
    assert red.pass_() == {"ordered": 1}
    red.handed(red.orders()[0][2])
    assert red.rows("SELECT 1 FROM hub.wg_hub_leads WHERE enabled") == []
    assert red.rows("SELECT 1 FROM hub.task_mode WHERE mode = 'coordinator' AND state = 'on'") == []


@pytest.mark.parametrize("open_task", [False, True], ids=["no task before", "after the lock of the causing task"])
def test_a_new_task_is_chosen_and_written_under_the_audit_lock(
    red: Red, monkeypatch: pytest.MonkeyPatch, *, open_task: bool
) -> None:
    """Red before: the first task's rows were written before the lock, and the choice of its program waited for the lock
    of the creations, which take the audit lock while they hold that one."""
    task, _ = red.task(12, state="failed" if open_task else "closed")
    red.owned(task, red.ops.scene.reader)  # may not write any more, so the order goes to a new task
    red.own()
    red.broken(12)
    chosen, seen = pinning.for_new_task, list[tuple[int, int, bool]]()

    def noted(connection: psycopg.Connection[Any], *args: Any, creator: pinning.Creator, **named: Any) -> Any:
        seen.append((*_before_the_row(connection), creator.starts))
        return chosen(connection, *args, creator=creator, **named)

    monkeypatch.setattr(pinning, "for_new_task", noted)
    assert red.pass_() == {"ordered": 1}
    assert seen == [(1, 1, False)]  # the audit lock, before the new task's row, and never the lock of the creations
    assert len(red.tasks()) == 2


def _before_the_row(connection: psycopg.Connection[Any]) -> tuple[int, int]:
    """Whether the transaction holds the audit lock, and the number of the tasks it sees."""
    held = (
        "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND granted AND classid = 0"
        " AND objid = %s AND objsubid = 1 AND pid = pg_backend_pid()"
    )
    [(locks,)] = connection.execute(held, (AUDIT_LOCK,)).fetchall()
    [(tasks,)] = connection.execute("SELECT count(*) FROM hub.task").fetchall()
    return locks, tasks


def test_a_new_task_is_written_under_the_audit_lock_also_where_nothing_chooses_its_program(
    red: Red, monkeypatch: pytest.MonkeyPatch
) -> None:
    red.task(12, state="closed")
    red.broken(12)
    monkeypatch.setattr(orders, "MULTI_AGENT", "multi_agent_switched_off")
    model, seen = handling.start_model, list[tuple[int, int]]()

    def noted(connection: psycopg.Connection[Any], *args: Any, **named: Any) -> Any:
        seen.append(_before_the_row(connection))
        return model(connection, *args, **named)

    monkeypatch.setattr(handling, "start_model", noted)
    assert red.pass_() == {"ordered": 1}
    assert seen[0] == (1, 1)


def test_a_program_nobody_may_start_leaves_no_task_and_is_asked_again(
    red: Red, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed, _ = red.task(12, state="closed")
    red.broken(12)

    def refused(*_args: Any, **_named: Any) -> Any:
        raise HubError("combination_unavailable")

    with monkeypatch.context() as now:
        now.setattr(pinning, "for_new_task", refused)
        assert red.pass_() == {"waiting": 1}
        assert (red.repair(), red.orders(), red.tasks()) == (("waiting", "not_startable", 0), [], [closed])
    assert red.pass_(MINUTE) == {"ordered": 1}
    assert red.repair() == FAILED_CHECK


# --- one repair per cause ---


def test_a_cause_that_changes_its_commit_or_checks_gets_no_second_order(red: Red) -> None:
    red.task(12)
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    red.push("c", "b", pull=13)
    red.check("c", types="failure", tests="failure")
    red.step(MINUTE)
    assert red.pass_() == {}
    assert (len(red.orders()), red.repair()) == (1, FAILED_CHECK)


def test_a_restart_orders_nothing_again(red: Red) -> None:
    red.task(12)
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    assert red.pass_(MINUTE, jobs.Passes()) == {}
    assert len(red.orders()) == 1


def test_two_hubs_at_once_order_once(red: Red) -> None:
    red.task(12)
    red.broken(12)
    with red.ops.hub.pool.connection() as other, other.transaction():
        assert red.decide(other).kind == "ordered"
        assert red.pass_() == {"busy": 1}  # the first one has not committed
    assert red.pass_() == {}
    assert len(red.orders()) == 1


def test_the_database_holds_no_second_repair_and_no_second_order_of_an_attempt(red: Red) -> None:
    red.task(12)
    red.broken(12)
    red.pass_()
    with pytest.raises(psycopg.errors.UniqueViolation):
        red.writer.execute(
            "INSERT INTO hub.core_branch_repair (id, org_id, repo_id, cause_id, state, reason, head_sha, since)"
            " SELECT %s, org_id, repo_id, cause_id, 'waiting', 'no_owner', head_sha, since FROM hub.core_branch_repair",
            (uuid7(),),
        )
    with pytest.raises(psycopg.errors.UniqueViolation):
        red.writer.execute(
            "INSERT INTO hub.core_branch_repair_order (id, org_id, repair_id, kind, attempt, task_id, ordered_at)"
            " SELECT %s, org_id, repair_id, kind, attempt, task_id, ordered_at FROM hub.core_branch_repair_order",
            (uuid7(),),
        )


# --- the rows of the lists ---


def _expired(red: Red) -> None:
    """The row of `ROW` expires on a green `develop`."""
    red.rule(org=str(red.org))
    red.push("a")
    red.light_checks("a")
    red.runs(**{ROW: MAX_AGE - timedelta(minutes=10)})
    assert red.step(MINUTE)
    assert red.step(10 * MINUTE)
    assert red.causes()["rows"].reason == rules.ROW_EXPIRED


def test_a_measuring_run_that_covers_an_expired_row_is_its_repair(red: Red) -> None:
    red.own()
    _expired(red)
    run = red.measuring(ROW)
    assert red.pass_() == {"measuring": 1}
    assert (red.repair(), red.tasks()) == (("measuring", "run_covers", 0), [])
    assert red.rows("SELECT run_id::text FROM hub.core_branch_repair") == [(run,)]
    # the check of the list names the row on the next head: the run still covers it
    red.push("b", "a")
    red.runs()
    red.light_checks("b", runs="failure")
    assert red.step(MINUTE)
    assert red.causes()["rows"].reason == rules.LIST_CHECK_FAILED
    assert red.pass_() == {"measuring": 1}  # the row follows the new head, without an audit row
    # its pull request is open
    red.published(run)
    assert red.pass_(MINUTE) == {"measuring": 1}
    assert red.repair() == ("measuring", "waits_for_merge", 0)
    assert red.pass_(MINUTE) == {}
    # merged, and the list read
    red.push("c", "b", pull=78)
    red.runs(**{ROW: timedelta(minutes=1)})
    red.light_checks("c")
    assert red.step(MINUTE)
    assert red.pass_() == {"ended": 1}
    assert red.orders() == []
    assert red.steps() == [("measuring", "run_covers"), ("measuring", "waits_for_merge"), ("ended", "cause_ended")]


def test_the_end_of_the_measuring_run_reaches_its_repair_without_the_timer(red: Red) -> None:
    red.own()
    _expired(red)
    run = red.measuring(ROW)
    assert red.pass_() == {"measuring": 1}
    red.published(run)
    before, [told] = red.wakes(), repair_signals.SUBSCRIBERS[MOVED]
    told(MOVED, {"job_id": uuid7()})  # of a VM alone
    assert red.wakes() == before
    told(MOVED, {"run_id": run})
    assert red.wakes() == before + 1
    assert red.pass_() == {"measuring": 1}
    assert red.repair() == ("measuring", "waits_for_merge", 0)


def test_an_older_run_whose_pull_request_is_open_still_covers_the_row(red: Red) -> None:
    """A newer run measures other rows."""
    red.own()
    _expired(red)
    run = red.measuring(ROW)
    red.published(run)
    red.clock.advance(MINUTE)
    red.measuring("repository/other")
    assert red.pass_() == {"measuring": 1}
    assert red.rows("SELECT run_id::text FROM hub.core_branch_repair") == [(run,)]


@pytest.mark.parametrize(
    ("result", "age"), [(None, timedelta()), ("fail", timedelta()), ("pass", MAX_AGE)], ids=["none", "red", "too old"]
)
def test_an_open_pull_request_without_a_result_that_counts_covers_no_row(
    red: Red, result: str | None, age: timedelta
) -> None:
    """Red before: any open pull request of a run that had named the row covered it, for as long as it was open."""
    red.own()
    _expired(red)
    red.published(red.measuring(ROW), result, age=age)
    assert red.pass_() == {"ordered": 1}
    assert red.repair() == ("ordered", rules.ROW_EXPIRED, 1)


def test_a_pull_request_nobody_merges_holds_the_order_back_for_an_hour(red: Red) -> None:
    """Counted from the end of the run where that is later than the begin of the cause. Red before: nobody was asked
    for as long as the pull request was open."""
    red.own()
    _expired(red)
    run = red.measuring(ROW)
    assert red.pass_() == {"measuring": 1}
    red.clock.advance(50 * MINUTE)
    red.published(run)
    assert red.pass_() == {"measuring": 1}
    assert red.pass_(50 * MINUTE) == {}
    assert red.pass_(OVER_TEN) == {"ordered": 1}
    assert red.repair() == ("ordered", rules.ROW_EXPIRED, 1)
    assert red.steps()[:2] == [("measuring", "run_covers"), ("measuring", "waits_for_merge")]


def test_a_merged_pull_request_covers_the_row_until_the_hub_has_read_the_list(red: Red) -> None:
    red.own()
    _expired(red)
    red.published(red.measuring(ROW))
    assert red.pass_() == {"measuring": 1}
    red.ops.desk.execute("UPDATE hub.core_pull SET state = 'merged', merged_at = %s WHERE number = 77", red.clock())
    assert red.pass_(MINUTE) == {"measuring": 1}
    assert red.repair() == ("measuring", "run_covers", 0)
    assert red.pass_(OVER_PAUSE) == {"ordered": 1}  # the merge did not renew the row


def test_an_expired_row_no_run_covers_gets_a_task_that_measures_it_outside_the_ci(red: Red) -> None:
    """Without any setting: no pull request brought it, so the newest merged one names the owner."""
    red.brought(9)
    _expired(red)
    assert red.pass_() == {"ordered": 1}
    text = red.handed(red.orders()[0][2])
    assert f"test-results: {ROW}" in text
    assert "outside the CI" in text
    assert "A heavy run never runs in the CI." in text


def test_a_run_in_which_the_row_failed_covers_it_no_more(red: Red) -> None:
    red.own()
    _expired(red)
    red.measuring(ROW, verdict="fail")
    assert red.pass_() == {"ordered": 1}
    assert red.repair() == ("ordered", rules.ROW_EXPIRED, 1)


def test_a_missing_row_gets_a_task_also_while_a_run_measures(red: Red) -> None:
    red.own()
    red.rule(org=str(red.org))
    red.push("a")
    red.light_checks("a")
    red.runs(known=timedelta(hours=1))
    assert red.step(MINUTE)
    red.push("b", "a", pull=12)
    red.runs(missing=None)
    red.light_checks("b", runs="failure")
    assert red.step(MINUTE)
    red.measuring("missing")
    assert red.pass_() == {"ordered": 1}
    assert "test-results: missing" in red.handed(red.orders()[0][2])


# --- runs without a result ---


def test_a_cancelled_run_gets_no_order(red: Red) -> None:
    red.own()
    red.green("a")
    red.push("b", "a")
    red.check("b", types="cancelled")
    assert red.step(10 * MINUTE)
    assert red.pass_() == {"waiting": 1}
    assert red.pass_(OVER_HOUR) == {}
    assert (red.repair(), red.orders(), red.tasks()) == (("waiting", "cancelled", 0), [], [])


def _again(red: Red) -> None:
    """The one failed light run is run again, and GitHub took the request."""
    red.own()
    red.broken(types="timed_out")
    assert set(red.causes()) == {"infrastructure"}
    red.failed_run("b", "types")
    assert red.pass_() == {"rerun": 1}
    asked = "SELECT state, action, run_id, failed_only, heavy, actor_id, workflow FROM hub.workflow_run_request"
    assert red.rows(asked) == [("queued", "rerun", RUN, True, False, None, "light.yml")]
    assert red.pass_(5) == {}
    provider: Any = Provider(201)
    sender = Sender(Coordinating(str(red.org)), lambda: provider)
    assert sending.run_pass(red.ops.hub.pool, red.clock(), ON, sender) == {"sent": 1}
    assert provider.calls == [("POST", f"/repos/{REPO}/actions/runs/{RUN}/rerun-failed-jobs", None)]
    assert red.pass_(MINUTE) == {}
    assert red.tasks() == []


@pytest.mark.usefixtures("listed_light")
def test_an_infrastructure_failure_is_run_again_once_and_turns_green(red: Red) -> None:
    _again(red)
    red.attempt("b", 2, "success")
    red.check("b", types="success")
    assert red.step(MINUTE)
    assert red.pass_() == {"ended": 1}
    assert red.steps() == [("rerun", "failed_run"), ("ended", "cause_ended")]
    assert red.orders() == []


@pytest.mark.usefixtures("listed_light")
def test_an_infrastructure_failure_that_stays_red_after_its_one_run_gets_a_repair(red: Red) -> None:
    _again(red)
    red.attempt("b", 2, "timed_out")
    assert red.pass_(MINUTE) == {}  # the judge may still close the cause
    assert red.pass_(2 * MINUTE) == {"ordered": 1}
    assert red.rows("SELECT count(*) FROM hub.workflow_run_request") == [(1,)]
    assert red.steps() == [("rerun", "failed_run"), ("ordered", "stopped_run")]


def _expires(red: Red) -> None:
    """The request waited too long for the hub's writer."""
    red.clock.advance(runs.OPEN_FOR.total_seconds() + 1)


def _stops(red: Red) -> None:
    """A hub claimed the request and stopped before it recorded an outcome."""
    asked = "UPDATE hub.workflow_run_request SET state = 'claimed', claimed_at = %s"
    red.ops.desk.execute(asked, red.clock())
    red.clock.advance(sending.STUCK.total_seconds() + 1)


@pytest.mark.parametrize(
    ("answer", "before", "state"),
    [(422, None, "refused"), (502, None, "unsettled"), (201, _expires, "refused"), (201, _stops, "unsettled")],
    ids=["refused", "no answer", "expired", "stopped hub"],
)
@pytest.mark.usefixtures("listed_light")
def test_a_re_run_that_went_nowhere_gets_its_repair_without_the_timer(
    red: Red, answer: int, before: Callable[[Red], None] | None, state: str
) -> None:
    """Red before: the repair stayed `rerun` until the next sweep."""
    red.own()
    red.broken(types="timed_out")
    red.failed_run("b", "types")
    assert red.pass_() == {"rerun": 1}
    if before is not None:
        before(red)
    woken, provider = red.wakes(), cast(Any, Provider(answer))
    sender = Sender(Coordinating(str(red.org)), lambda: provider)
    assert sending.run_pass(red.ops.hub.pool, red.clock(), ON, sender) == {state: 1}
    assert red.wakes() == woken + 1
    assert red.pass_() == {"ordered": 1}
    assert red.repair() == ("ordered", "stopped_run", 1)


@pytest.mark.usefixtures("listed_light")
def test_a_run_outside_the_reviewed_list_is_never_run_again(red: Red) -> None:
    red.own()
    red.broken(types="timed_out")
    red.failed_run("b", "types", "deploy-release.yml")
    assert red.pass_() == {"ordered": 1}
    assert red.rows("SELECT 1 FROM hub.workflow_run_request") == []


def test_a_run_that_stays_held_waits_once_and_then_names_the_missing_owner(
    red: Red, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal holds the repair back for ten minutes only once, also when nobody owns the task after it."""
    monkeypatch.setattr(runs, "request_red", lambda *_args, **_named: "run_active")
    red.broken(types="timed_out")
    red.failed_run("b", "types")
    assert red.pass_() == {"waiting": 1}
    assert red.repair() == ("waiting", "rerun_held", 0)
    assert red.pass_(5 * MINUTE) == {}
    assert red.pass_(OVER_TEN) == {"waiting": 1}
    since = red.since()
    for _ in range(4):
        assert red.pass_(OVER_TEN) == {}
    assert red.steps() == [("waiting", "rerun_held"), ("waiting", "no_owner")]
    assert red.since() == since
    red.own()
    assert red.pass_(MINUTE) == {"ordered": 1}


# --- staging and main ---


def _released(red: Red, branch: str, green: str, broken: str, **results: str) -> None:
    """The release branch `branch` is green at `green` and red at `broken` by `results`."""
    red.branch = branch
    red.green(green)
    red.push(broken, green)
    red.check(broken, **results)
    assert red.step(10 * MINUTE)


def test_staging_and_main_share_one_repair_while_develop_is_green(red: Red) -> None:
    brought = red.brought(9)
    red.green("a")
    _released(red, "staging", "d", "e", types="failure")
    _released(red, "main", "1", "2", types="failure")
    assert red.pass_() == {"ordered": 1, "shared": 1}
    [order] = red.orders()
    assert set(red.tasks()) == {brought, order[2]}
    assert red.repair(branch="staging") == FAILED_CHECK
    assert red.repair(branch="main") == ("shared", "same_cause", 0)
    assert red.pass_(MINUTE) == {}
    # the release turns `staging` green, and `main` waits for its own
    red.handed(order[2])
    red.branch = "staging"
    red.repaired("3", "e")
    assert red.pass_() == {"ended": 1, "waiting": 1}
    assert red.repair(branch="main") == ("waiting", "waits_for_release", 0)


def test_a_closed_task_while_develop_is_green_waits_for_the_release(red: Red) -> None:
    """The hub closes a task that answered that `develop` needs nothing: no further attempt, and no person is needed."""
    red.brought(9)
    red.green("a")
    _released(red, "staging", "d", "e", types="failure")
    assert red.pass_() == {"ordered": 1}
    task = red.orders()[0][2]
    red.handed(task)
    red.move(red.main(task), "stopped")
    red.close(task)
    assert red.pass_(OVER_TEN) == {"waiting": 1}
    assert red.repair(branch="staging") == ("waiting", "waits_for_release", 1)
    assert red.pass_(OVER_HOUR) == {}
    assert len(red.orders()) == 1


def test_a_branch_that_left_the_list_gets_no_order(red: Red) -> None:
    """Also in the time before the judge ends its cause."""
    red.task(12)
    red.broken(12)
    red.unlisted(judged=False)
    assert (red.pass_(), red.orders()) == ({}, [])


@pytest.mark.parametrize("left", ["list", "coordination"])
def test_a_branch_that_leaves_while_a_pass_runs_gets_no_order(red: Red, left: str) -> None:
    """The pass has read what is due, and the decision comes after the change."""
    red.task(12)
    red.broken(12)
    with red.ops.hub.pool.connection() as connection, connection.transaction():
        [(cause, repo, _new)] = store.due(connection)
        if left == "list":
            red.unlisted(judged=False)
        else:
            red.coordinated(on=False)
        assert store.step(connection, cause, repo, red.clock(), red.hub()).kind == store.LEFT
    assert red.orders() == []


def test_every_open_cause_is_decided_on_however_many_stay_open(red: Red) -> None:
    """Red before: only the first 500 of all organizations got a decision."""
    red.broken()
    desk = red.ops.desk
    desk.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at) SELECT md5('b' || n)::uuid, b.org_id,"
        " b.repo_id, 'release/' || n, b.listed_at FROM hub.core_branch b, generate_series(1, 501) n WHERE b.id = %s",
        red.id(),
    )
    desk.execute(
        "INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks) SELECT md5('r' || n)::uuid,"
        " e.org_id, md5('b' || n)::uuid, e.since, e.head_sha, e.checks FROM hub.core_branch_red e,"
        " generate_series(1, 501) n"
    )
    desk.execute(
        "INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, entries, entries_total,"
        " unjudged, pulls_unnamed) SELECT md5('c' || n)::uuid, c.org_id, md5('r' || n)::uuid, c.kind, c.reason,"
        " c.since, c.entries, c.entries_total, c.unjudged, c.pulls_unnamed FROM hub.core_branch_red_cause c,"
        " generate_series(1, 501) n"
    )
    with red.ops.hub.pool.connection() as connection:
        assert len({cause for cause, _repo, _new in store.due(connection)}) == 502


def test_the_open_repair_of_a_branch_that_left_the_list_ends(red: Red) -> None:
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    task = red.orders()[0][2]
    red.unlisted(judged=True)
    assert red.pass_() == {"ended": 1}
    assert red.task_of(task)[0] == "closed"  # its order reached nobody
    assert red.pass_(OVER_HOUR) == {}


def test_a_cancelled_run_of_another_branch_is_no_repair_to_share(red: Red) -> None:
    red.own()
    red.green("a")
    _released(red, "staging", "d", "e", types="cancelled")
    _released(red, "main", "1", "2", types="timed_out")
    assert red.pass_() == {"waiting": 1, "ordered": 1}
    assert red.repair(branch="staging") == ("waiting", "cancelled", 0)
    assert red.repair(branch="main")[0] == "ordered"


@pytest.mark.parametrize("branch", ["staging", "main"])
def test_the_repair_of_a_release_branch_is_ordered_on_develop(red: Red, branch: str) -> None:
    red.task(12, state="closed")
    red.branch = branch
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    text = red.handed(red.orders()[0][2])
    assert f'"red_branch": "{branch}"' in text
    assert "Repair it on `develop`" in text
    assert "from fresh `develop`" in text
    assert "Never push or merge into `staging` or `main`, and start no release." in text


def test_a_release_branch_shares_the_repair_of_develop_and_then_waits_for_the_release(red: Red) -> None:
    red.task(12)
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    red.branch = "staging"
    red.green("d")
    red.push("e", "d")
    red.check("e", types="failure")
    assert red.step(MINUTE)
    assert red.pass_() == {"shared": 1}
    assert red.repair(branch="staging") == ("shared", "same_cause", 0)
    red.branch = "develop"
    red.repaired("c", "b")
    assert red.pass_() == {"ended": 1, "waiting": 1}
    assert red.repair(branch="staging") == ("waiting", "waits_for_release", 0)
    assert red.pass_(OVER_HOUR) == {}
    assert [row[0] for row in red.orders()] == ["order"]


def test_a_release_that_did_not_help_is_no_wait_for_a_release(red: Red) -> None:
    """The shared repair ends, and before the next pass the release branch moves and stays red: its new head gets an
    order of its own (ADR-4983, point 9)."""
    red.own()
    red.task(12)
    red.broken(12)
    red.pass_()
    _released(red, "staging", "d", "e", types="failure")
    assert red.pass_() == {"shared": 1}
    red.branch = "develop"
    red.repaired("c", "b")
    red.branch = "staging"
    red.push("f", "e")
    red.check("f", types="failure")
    red.step(MINUTE)
    assert red.pass_() == {"ended": 1, "ordered": 1}
    assert red.repair(branch="staging") == FAILED_CHECK


# --- attempts ---


def test_a_report_that_comes_while_the_attempt_fails_comes_after_it(red: Red, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: the order was delivered and had failed at once, so a second task worked on the same repair."""
    task, _ = red.task(12, state="idle")
    red.broken(12)
    red.pass_()
    session = red.started(task, "idle")
    [notice] = red.notices()
    failure, answers = orders.failure, list[tuple[int, Any]]()
    device = threading.Thread(target=lambda: answers.append(red.report(notice, session)))

    def beside(*args: Any) -> str | None:
        found = failure(*args)
        device.start()
        device.join(0.5)
        return found

    monkeypatch.setattr(orders, "failure", beside)
    assert red.pass_(OVER_HOUR) == {"paused": 1}
    device.join(10)
    assert answers[0][0] == 200
    assert red.orders() == [("order", 1, task, False, "not_picked_up")]


def test_an_attempt_waits_for_a_report_that_came_first(red: Red) -> None:
    """The decision is left to a later pass, which then finds the order delivered."""
    task, _ = red.task(12, state="idle")
    red.broken(12)
    red.pass_()
    session = red.started(task, "idle")
    with red.ops.hub.pool.connection() as device, device.transaction():
        device.execute(
            "UPDATE hub.core_branch_repair_order SET delivered_at = %s, delivered_by = %s, session_id = %s",
            (red.clock(), red.ops.device.id, session),
        )
        red.move(session, "working")
        assert red.pass_(OVER_HOUR) == {}
    assert red.pass_() == {}
    assert (red.repair(), red.orders()) == (FAILED_CHECK, [("order", 1, task, True, None)])


def test_a_repair_that_fails_is_tried_three_times_and_then_needs_a_person(red: Red) -> None:
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    first = red.orders()[-1][2]
    red.handed(first)
    red.move(red.main(first), "failed")
    assert red.pass_(MINUTE) == {}  # the hub may start the session again
    assert red.pass_(OVER_TEN) == {"paused": 1}
    assert red.repair() == ("paused", "session_ended", 1)
    assert red.pass_(MINUTE) == {}
    assert red.pass_(OVER_PAUSE) == {"ordered": 1}
    second = red.orders()[-1][2]
    assert "This is attempt 2 of 3" in red.handed(second)
    red.move(red.main(second), "stopped")
    red.close(second)
    assert red.pass_(OVER_TEN) == {"paused": 1}
    assert red.repair() == ("paused", "task_closed", 2)
    assert red.pass_(OVER_PAUSE) == {"ordered": 1}
    third = red.orders()[-1][2]
    assert len({first, second, third}) == 3
    red.started(third)
    assert red.pass_(OVER_HOUR) == {"person": 1}  # its session could take the last one and did not
    assert red.repair() == ("person", "gave_up", 3)
    assert (red.task_of(first)[0] == "closed", red.task_of(third)[0]) == (False, "closed")
    assert red.pass_(OVER_HOUR) == {}
    assert [row[4] for row in red.orders()] == ["session_ended", "task_closed", "not_picked_up"]
    red.repaired("c", "b")
    assert red.pass_() == {"ended": 1}


def test_the_wait_for_a_device_uses_up_no_attempt_and_is_named(red: Red) -> None:
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    since, tasks = red.since(), red.tasks()
    assert red.pass_(MINUTE) == {}  # an ordinary start is not worth a word
    assert red.pass_(OVER_TEN) == {"ordered": 1}
    assert red.repair() == ("ordered", "waits_for_start", 1)
    assert red.pass_(5 * OVER_HOUR) == {}
    assert (len(red.orders()), red.tasks(), red.since()) == (1, tasks, since)
    # the hour begins when the session could take the order
    task = red.orders()[0][2]
    red.started(task)
    assert red.pass_() == {"ordered": 1}
    assert (red.repair(), red.since()) == (FAILED_CHECK, since)
    assert red.pass_(OVER_HOUR - OVER_TEN) == {}
    assert red.pass_(OVER_TEN) == {"paused": 1}
    assert red.repair() == ("paused", "not_picked_up", 1)
    steps = [("ordered", "failed_check"), ("ordered", "waits_for_start"), ("ordered", "failed_check")]
    assert red.steps() == [*steps, ("paused", "not_picked_up")]


@pytest.mark.parametrize("delivered", [False, True])
def test_the_start_of_the_session_takes_the_named_wait_back_without_the_timer(red: Red, *, delivered: bool) -> None:
    """Red before: the page said `waits_for_start` until the next sweep, also of an order the session had taken."""
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    task = red.orders()[0][2]
    session = red.started(task, "agent_starting")
    assert red.pass_(OVER_TEN) == {"ordered": 1}
    assert red.repair() == ("ordered", "waits_for_start", 1)
    before = red.wakes()
    red.reports(session, "prompt_delivering")
    if delivered:
        red.handed(task)
    red.tell()
    assert red.wakes() == before + 1
    assert red.pass_() == {"ordered": 1}
    assert red.repair() == FAILED_CHECK
    red.reports(session, "idle")
    red.tell()
    assert red.wakes() == before + 1  # no repair names a wait any more


def test_a_session_that_starts_before_the_wait_is_stored_gets_its_wake(
    red: Red, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step read the starting session, which then became ready and was looked at, and only after that the step
    stored the wait: no event follows, so the job looks once more after the commit."""
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    session = red.started(red.orders()[0][2], "agent_starting")
    real = orders.starting

    def ready_meanwhile(connection: Any, order: Any, now: Any) -> bool:
        found = real(connection, order, now)
        assert found
        red.reports(session, "prompt_delivering")
        red.tell()
        return found

    before = red.wakes()
    with monkeypatch.context() as patched:
        patched.setattr(orders, "starting", ready_meanwhile)
        assert red.pass_(OVER_TEN) == {"ordered": 1}
    assert (red.repair(), red.wakes()) == (("ordered", "waits_for_start", 1), before)
    red.tell()
    assert red.wakes() == before + 1
    assert red.pass_() == {"ordered": 1}
    assert red.repair() == FAILED_CHECK


def test_a_wait_that_goes_on_wakes_nothing(red: Red) -> None:
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    red.started(red.orders()[0][2], "agent_starting")
    assert red.pass_(OVER_TEN) == {"ordered": 1}
    before = red.wakes()
    red.tell()
    assert red.wakes() == before


def test_a_repair_whose_pull_request_closed_without_a_merge_goes_to_the_same_task_again(red: Red) -> None:
    task, _ = red.task(12, state="idle")
    red.broken(12)
    red.pass_()
    red.handed(task, "idle")
    red.worked(50, task)
    red.move(red.main(task), "idle")
    assert red.pass_(2 * OVER_HOUR) == {}  # an open pull request is the guard's (ADR-1517)
    red.ops.desk.execute(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE number = 50 AND repo_id = %s",
        *(red.clock(), red.repo),
    )
    assert red.pass_(MINUTE) == {}
    assert red.pass_(OVER_TEN) == {"paused": 1}
    assert red.repair() == ("paused", "pull_closed", 1)
    red.ops.desk.execute("UPDATE hub.task SET urgency = 'normal' WHERE id = %s", task)
    assert red.pass_(OVER_PAUSE) == {"ordered": 1}
    assert red.task_of(task)[1] == "normal"  # somebody lowered it after the first order
    assert [(row[1], row[2]) for row in red.orders()] == [(1, task), (2, task)]
    assert "This is attempt 2 of 3" in red.handed(task, "idle")


def _rests_with_a_pull(red: Red) -> str:
    """The causing task got the order, opened pull request 50 and ended its turn; the task."""
    task, _ = red.task(12, state="idle")
    red.broken(12)
    red.pass_()
    red.handed(task, "idle")
    red.worked(50, task)
    red.move(red.main(task), "idle")
    return task


def test_an_open_pull_request_the_guard_gave_up_ends_the_attempt(red: Red) -> None:
    """The guard of ADR-1517 wakes the task no more, so nothing would end the repair."""
    task = _rests_with_a_pull(red)
    assert red.pass_(OVER_HOUR) == {}
    red.ops.desk.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, ordered_at, next_step)"
        " VALUES (%s, %s, %s, 50, %s, %s, 'limit', %s, 'unknown')",
        *(uuid7(), red.org, red.repo, "7" * 40, task, red.clock()),
    )
    assert red.pass_(MINUTE) == {"paused": 1}
    assert red.repair() == ("paused", "pull_rests", 1)


def test_an_open_pull_request_that_rests_for_hours_ends_the_attempt(red: Red) -> None:
    """Whatever the guard waits for, three attempts end with a person, and each knows the pull request of the first."""
    task = _rests_with_a_pull(red)
    assert red.pass_(5 * OVER_HOUR) == {}
    assert red.pass_(OVER_HOUR) == {"paused": 1}
    assert red.repair() == ("paused", "pull_rests", 1)
    assert red.pass_(OVER_PAUSE) == {"ordered": 1}
    assert red.orders()[-1][2] == task
    red.handed(task, "idle")
    red.move(red.main(task), "idle")
    assert red.pass_(2 * OVER_HOUR) == {}  # not `no_pull`: the pull request of the first attempt is open
    assert red.pass_(4 * OVER_HOUR) == {"paused": 1}
    assert red.repair() == ("paused", "pull_rests", 2)


def test_a_task_closed_with_the_merge_of_its_repair_gets_no_successor_while_the_checks_run(red: Red) -> None:
    """The hub books a task as completed when its pull request is merged, long before the checks of `develop` ran."""
    task, _ = red.task(12, state="idle")
    red.broken(12)
    red.pass_()
    red.handed(task, "idle")
    red.worked(50, task)
    red.move(red.main(task), "stopped")
    red.ops.desk.execute(
        "UPDATE hub.core_pull SET state = 'merged', merged_at = %s WHERE number = 50 AND repo_id = %s",
        *(red.clock(), red.repo),
    )
    red.close(task)
    assert red.pass_(OVER_HOUR - OVER_TEN) == {}
    assert red.repair() == FAILED_CHECK
    assert red.pass_(OVER_TEN) == {"paused": 1}
    assert red.repair() == ("paused", "still_red", 1)
    assert red.pass_(OVER_PAUSE) == {"ordered": 1}
    assert red.orders()[-1][2] != task  # a closed task is not woken again


def test_a_task_that_only_rests_has_failed_after_an_hour(red: Red) -> None:
    task, _ = red.task(12, state="idle")
    red.broken(12)
    red.pass_()
    red.handed(task, "idle")
    assert red.pass_(2 * OVER_HOUR) == {}  # it works
    red.move(red.main(task), "idle")
    assert red.pass_(MINUTE) == {}
    assert red.pass_(OVER_HOUR) == {"paused": 1}
    assert red.repair() == ("paused", "no_pull", 1)


# --- the end ---


def test_the_task_is_told_once_when_the_branch_is_green_again(red: Red) -> None:
    task, _ = red.task(12, state="idle")
    red.broken(12)
    red.pass_()
    red.handed(task, "idle")
    red.repaired("c", "b")
    assert red.pass_() == {"ended": 1}
    assert red.pass_(MINUTE) == {}
    assert [row[:3] for row in red.orders()] == [("order", 1, task), ("ended", 1, task)]
    text = red.handed(task, "idle")
    assert "is over, and no further order follows" in text
    red.started(task, "idle")
    assert red.notices() == []
    assert red.steps()[-2:] == [("ended", "cause_ended"), ("delivered", "ended")]


def test_an_order_nobody_took_ends_with_the_cause_without_a_word(red: Red) -> None:
    task, _ = red.task(12)
    red.broken(12)
    red.pass_()
    red.repaired("c", "b")
    assert red.pass_() == {"ended": 1}
    red.started(task, "idle")
    assert (red.notices(), [row[0] for row in red.orders()]) == ([], ["order"])
    assert red.task_of(task)[0] != "closed"  # the hub did not create it


def test_a_task_the_hub_created_is_closed_when_its_order_reached_nobody(red: Red) -> None:
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    task = red.orders()[0][2]
    red.repaired("c", "b")
    assert red.pass_() == {"ended": 1}
    assert red.task_of(task)[0] == "closed"
    closed = [(row[0], row[2], row[3]) for row in audit_rows(red.ops.desk, "task.close")]
    assert closed == [("hub", task, {"by": "hub", "reason": "order_undelivered"})]
    states = red.rows("SELECT state FROM hub.session WHERE task_id = %s", task)
    assert [row[0] in ("stopping", "stopped") for row in states] == [True]


def test_a_task_a_person_only_looked_at_is_closed_when_its_order_reached_nobody(red: Red) -> None:
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    task = red.orders()[0][2]
    with red.writer.transaction():
        append_audit(
            red.writer,
            AuditRow(
                at=red.clock(),
                actor_kind="user",
                actor_id=UUID(str(red.ops.scene.writer.id)),
                action="read.task",
                result="ok",
                org_id=red.org,
                wg_id=UUID(str(red.ops.desk.wg)),
                task_id=UUID(task),
                target_kind="task",
                target_id=task,
            ),
        )
    red.repaired("c", "b")
    assert red.pass_() == {"ended": 1}
    assert red.task_of(task)[0] == "closed"


@pytest.mark.parametrize("used", ["person", "session", "pull"])
def test_a_task_somebody_used_stays_open_when_its_order_reached_nobody(red: Red, used: str) -> None:
    red.task(12, state="closed")
    red.broken(12)
    assert red.pass_() == {"ordered": 1}
    task = red.orders()[0][2]
    if used == "person":
        fields = red.ops.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"urgency": "normal"})
        assert fields.status_code == 200, fields.text
    elif used == "session":
        red.started(task, "working")
    else:
        red.worked(50, task)
    red.repaired("c", "b")
    assert red.pass_() == {"ended": 1}
    assert (red.task_of(task)[0] == "closed", audit_rows(red.ops.desk, "task.close")) == (False, [])


# --- the night of 2026-12-31 ---


def test_the_night_with_an_expired_row_and_two_pull_requests_that_broke_the_type_check_together(red: Red) -> None:
    """The row `repository/contracts` expired, and two pull requests, each green alone, broke the type check of a test
    helper together. The row is repaired by its measuring run alone; the two lead to one task that names both, without
    any setting of an owner."""
    brought = red.brought(4500)
    red.platform_rule()
    red.push("a")
    red.platform_run("a")
    red.runs(**{ROW: MAX_AGE - timedelta(minutes=10)})
    assert red.step(MINUTE)
    assert red.step(10 * MINUTE)
    red.measuring(ROW)
    assert red.pass_() == {"measuring": 1}
    red.push("b", "a", pull=4600)
    red.push("c", "b", pull=4601)
    red.runs()
    red.platform_run("c", static="failure")
    assert red.step(MINUTE)
    assert red.pass_() == {"ordered": 1, "measuring": 1}
    [task] = set(red.tasks()) - {brought}
    text = red.handed(task)
    assert all(f"/pull/{number}" in text for number in (4600, 4601))
    assert (red.repair("rows")[:2], red.repair("code")) == (("measuring", "run_covers"), FAILED_CHECK)
    # the type check is repaired, and the check of the list names the row
    red.push("d", "c", pull=4616)
    red.runs()
    red.platform_run("d", runs="failure")
    assert red.step(MINUTE)
    assert red.pass_() == {"ended": 1, "measuring": 1}
    assert red.repair("rows")[:2] == ("measuring", "run_covers")
    # the pull request with the new row
    red.push("e", "d", pull=4623)
    red.runs(**{ROW: timedelta(minutes=1)})
    red.platform_run("e")
    assert red.step(MINUTE)
    assert red.pass_() == {"ended": 1}
    assert set(red.tasks()) == {brought, task}
    assert [row[0] for row in red.orders()] == ["order", "ended"]


# --- the job ---


def _missed(caplog: pytest.LogCaptureFixture) -> int:
    return sum("no event announced it" in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("announced", [True, False])
def test_what_only_the_timer_found_is_logged_as_a_defect(
    red: Red, caplog: pytest.LogCaptureFixture, *, announced: bool
) -> None:
    caplog.set_level(logging.WARNING, "agent_hub.redrepair")
    red.task(12)
    assert red.pass_() == {}
    red.broken(12)
    if announced:
        redrepair.announce([red.causes()["code"].id])
    assert red.pass_() == {"ordered": 1}
    red.pass_(MINUTE)
    assert _missed(caplog) == (0 if announced else 1)


@pytest.mark.parametrize(
    ("own", "after", "missed"), [(False, 5, 1), (False, 11, 1), (True, 5, 0), (True, 11, 1)], ids=str
)
def test_only_its_own_announcement_in_time_explains_a_cause_the_timer_found(
    red: Red, caplog: pytest.LogCaptureFixture, own: bool, after: int, missed: int
) -> None:
    """The sweep finds the cause of `develop` without its event; then the one of `staging`, or itself, is announced.
    Red before: any announcement took back every find, also one that was overdue."""
    caplog.set_level(logging.WARNING, "agent_hub.redrepair")
    red.task(12)
    red.branch = "staging"
    red.green("d")
    red.push("e", "d")
    red.check("e", web="failure")
    assert red.step(MINUTE)
    other = red.causes()["code"].id
    red.pass_()
    red.branch = "develop"
    red.broken(12)
    # `staging` gets its order now as well: the merge into `develop` names who owns its task
    assert red.pass_() == {"ordered": 2}
    red.clock.advance(after)
    redrepair.announce([red.causes()["code"].id if own else other])
    red.pass_()
    red.pass_(MINUTE)
    assert _missed(caplog) == missed


def test_an_announcement_outlives_a_pass_that_failed(
    red: Red, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(_connection: object) -> Any:
        raise RuntimeError("invented")

    caplog.set_level(logging.WARNING, "agent_hub.redrepair")
    red.task(12)
    red.pass_()
    red.broken(12)
    redrepair.announce([red.causes()["code"].id])
    with monkeypatch.context() as broken:
        broken.setattr(store, "due", fails)
        with pytest.raises(RuntimeError, match="invented"):
            red.pass_()
    assert red.pass_() == {"ordered": 1}
    red.pass_(MINUTE)
    assert _missed(caplog) == 0


def test_the_first_pass_after_a_start_logs_nothing(red: Red, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, "agent_hub.redrepair")
    red.task(12)
    red.broken(12)
    red.pass_()
    red.pass_(MINUTE)
    assert _missed(caplog) == 0


def test_a_cause_that_fails_stops_no_other(red: Red, monkeypatch: pytest.MonkeyPatch) -> None:
    red.task(12)
    red.broken(12)
    red.branch = "staging"
    red.green("d")
    red.push("e", "d")
    red.check("e", web="failure")
    assert red.step(MINUTE)
    decide = store.step
    [first, _second] = store.due(red.writer)

    def fails(connection: object, cause: UUID, *args: object) -> store.Step:
        if cause == first[0]:
            raise RuntimeError("invented")
        return decide(connection, cause, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "step", fails)
    assert sum(red.pass_().values()) == 1
