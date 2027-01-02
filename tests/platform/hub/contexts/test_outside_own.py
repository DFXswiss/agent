"""The hub's own Ready of a finished draft outside the core repositories (docs/platform/pull-request-records.md, "The
hub acts outside the core repositories"; `agent_hub.records.outside_own`, `agent_hub.records.outside_write`), on a real
PostgreSQL:

- a finished draft into `develop` is marked ready and then merged without a session or a person asking for either;
- each condition keeps it a draft: no check, checks that are not green, a missing review, a merge blocker, a conflict, a
  person's draft hold, a wait for a person, an earlier pull request, an `off` link, a pull request of no admin, a fork,
  a branch of the release path, a guard that sets Ready itself, and every base but an allowed one;
- a protected path leaves draft, and the merge holds it for a person;
- the conditions are asked again before the write;
- at most `MAX_ATTEMPTS` Readies in a row at one head, each later than the one before, and only after an outcome that
  says nothing against the head; a new head starts anew;
- a stored read wakes the job;
- a green read counts no more once a check or a workflow at the head started or failed, whether the read began before or
  the Ready is marked already, until a later read names the checks green;
- no such draft waits for the interval of the reads: a check GitHub's webhook names as ended, and a pass over a draft
  that lacks nothing but a fresh read, make its row due, and the read that follows decides it."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import github_access
from agent_hub.crypto.ids import uuid7
from agent_hub.jobs import wakes
from agent_hub.operations import readying
from agent_hub.prflow import live, plan
from agent_hub.records import (
    outside_checks,
    outside_hold,
    outside_merge,
    outside_own,
    outside_read,
    outside_ready,
    outside_write,
)
from tests.platform.hub import person_waits
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_merge_outside_hub import (
    ON,
    READ,
    built,
    created_link,
    guardless,
    merged,
    person_sets,
    reads,
    set_to,
)
from tests.platform.hub.contexts.test_outside_follow import delivered, reached, run_of, status_of
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    NUMBER,
    OWN,
    REFUSING,
    UNDECIDED,
    Lifecycle,
    asked,
    carried,
    context,
    fresh_budget,
    installation,
    kept,
    marks,
    ops,
    read,
    refusal,
    target,
    writer,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO
from tests.platform.hub.operations.support import Ops

__all__ = ["core_org", "fresh_budget", "installation", "ops", "reached", "writer"]
"""The fixtures of the modules they come from."""

DRAFT: dict[str, Any] = {**READ, "draft": True}
"""The hub's read of a finished draft into `develop` in a repository without the A38 guard."""
GUARDED: dict[str, Any] = {**DRAFT, "guard_file": True, "bases": ["develop"]}
"""The same in a repository whose trusted `.github/pr-guard.json` allows `develop`."""
DONE = {"ordered": 1, "done": 1}


@pytest.fixture(autouse=True)
def core(ops: Ops, core_org: CoreOrg) -> None:
    """The sessions of the organization name the pull requests of their links, so the hub knows whose one is
    (`agent_hub.automerge.admins.OUTSIDE`)."""
    core_org(ops.scene.org)


def finished(ops: Ops, facts: dict[str, Any] = DRAFT, **how: Any) -> str:
    """`REPO#544` at `HEAD` with clean records, created by an admin's task, and the hub's read `facts`; the session."""
    _task, session = kept(ops, **how)
    read(ops, facts)
    return session


def stays(ops: Ops) -> bool:
    """Whether a pass leaves the pull request a draft and the row without a Ready."""
    lifecycle = Lifecycle()
    return carried(ops, lifecycle) == {} and lifecycle.written == [] and marks(ops) == [(None, None, None, False)]


def test_a_finished_draft_leaves_draft_and_is_merged_without_a_session(ops: Ops) -> None:
    """Red before: nobody asked for its Ready, so it stayed a draft for good."""
    finished(ops)
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == DONE
    [written] = lifecycle.written
    assert (written.repo, written.number, written.head_sha, written.kind) == (REPO.lower(), NUMBER, HEAD, "ready")
    assert marks(ops) == [(HEAD, None, "done", True)]
    read(ops, READ)
    built(ops)
    assert merged(ops) == {"asked": 1}
    assert carried(ops, lifecycle) == {}


@pytest.mark.parametrize("facts", [GUARDED, {**GUARDED, "base_ref": "trunk", "bases": ["develop", "trunk"]}])
def test_the_bases_of_a_trusted_guard_file_allow_it(ops: Ops, facts: dict[str, Any]) -> None:
    finished(ops, facts)
    assert carried(ops, Lifecycle()) == DONE


def test_a_branch_of_the_repository_with_a_name_out_of_form_is_its_own(ops: Ops) -> None:
    finished(ops, {**DRAFT, "head_ref": None, "own_branch": True})
    assert carried(ops, Lifecycle()) == DONE


@pytest.mark.parametrize("guarded", [False, True])
@pytest.mark.parametrize("base", ["main", "staging", "master", "Main"])
def test_a_release_base_is_never_touched(ops: Ops, base: str, guarded: bool) -> None:
    finished(ops, {**(GUARDED if guarded else DRAFT), "base_ref": base, "bases": [base, "develop"]})
    assert stays(ops)


@pytest.mark.parametrize(
    "change",
    [
        {"checks": "none"},
        {"checks": "pending"},
        {"checks": "failure"},
        {"mergeable": "conflict"},
        {"mergeable": "unknown"},
        {"auto_ready": True},
        {"auto_ready": None},
        {"ready_hold": {"state": "held", "holder": None, "else": "held", "ready": None}},
        {"ready_hold": None},
        {"no_change_yet": True},
        {"head_sha": NEWER},
        {"base_ref": None},
        {"base_ref": "feature/other"},
        {"head_ref": None},
        {"head_ref": "staging"},
        {"head_ref": "develop", "base_ref": "develop"},
        {"guard_file": None},
        {"guard_file": True},
        {"guard_file": True, "bases": []},
    ],
    ids=lambda change: json.dumps(change)[:40],
)
def test_what_the_read_names_keeps_it_a_draft(ops: Ops, change: dict[str, Any]) -> None:
    finished(ops, {**DRAFT, **change})
    assert stays(ops)


@pytest.mark.parametrize("how", [{"review1": False}, {"review2": False}, {"admin": False}])
def test_a_missing_review_and_a_pull_request_of_no_admin_keep_it_a_draft(ops: Ops, how: dict[str, Any]) -> None:
    finished(ops, **how)
    assert stays(ops)


def test_the_reason_of_a_pull_request_of_no_admin_is_named(ops: Ops) -> None:
    finished(ops, admin=False)
    assert refused(ops) == outside_own.NOT_ADMIN


def refused(ops: Ops) -> str | None:
    """Why the hub leaves the pull request a draft (`outside_own.refused`)."""
    with ops.hub.pool.connection() as connection:
        found = connection.execute("SELECT id FROM hub.pull_record_pull").fetchone()
        assert found is not None
        row = outside_ready.kept_of(connection.execute(outside_ready.HELD, found).fetchone())
        return outside_own.refused(connection, row, ops.hub.clock())


def test_a_link_set_off_keeps_it_a_draft_until_a_person_takes_it_back(ops: Ops) -> None:
    finished(ops)
    set_to(ops, created_link(ops), "off")
    assert stays(ops)
    assert refused(ops) == "opt_out"
    person_sets(ops, created_link(ops), "inherit")
    assert carried(ops, Lifecycle()) == DONE


def test_a_wait_for_a_person_and_a_merge_blocker_keep_it_a_draft(ops: Ops) -> None:
    finished(ops)
    person_waits.wait(ops.desk, table="pull_record_pull", number=NUMBER)
    assert stays(ops)
    person_waits.end(ops.desk, table="pull_record_pull", number=NUMBER)
    ops.desk.execute("UPDATE hub.pull_record_pull SET open_blockers = 1")
    assert stays(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET open_blockers = 0")
    assert carried(ops, Lifecycle()) == DONE


def quiet(ops: Ops, facts: dict[str, Any], *, age: float = outside_ready.FRESH.total_seconds()) -> None:
    """The newest read of a row nobody changed since is `age` seconds old, and the interval makes it due only in twenty
    minutes."""
    read(ops, facts, age=age)
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET read_due_at = %s, updated_at = read_at - interval '1 hour',"
        " head_at = read_at - interval '1 hour'",
        ops.hub.clock() + timedelta(minutes=20),
    )


def due_in(ops: Ops) -> float:
    """In how many seconds the row is due for the hub's next read."""
    [(due,)] = ops.desk.rows("SELECT read_due_at FROM hub.pull_record_pull")
    return float((due - ops.hub.clock()).total_seconds())


def test_an_old_read_decides_nothing_and_orders_the_next_one(ops: Ops) -> None:
    """Red before: a wake passed over the draft, which then waited for the interval of the reads."""
    finished(ops)
    set_to(ops, created_link(ops), "off")
    quiet(ops, DRAFT)
    assert stays(ops)
    assert due_in(ops) == 1200  # a person keeps it a draft: no read is spent on it
    before = wakes(outside_hold.WRITE_JOB)
    person_sets(ops, created_link(ops), "inherit")
    assert wakes(outside_hold.WRITE_JOB) > before
    assert stays(ops)
    assert due_in(ops) == 0
    before = wakes(outside_hold.WRITE_JOB)
    reads(ops, "SUCCESS", seconds=0, isDraft=True)
    assert wakes(outside_hold.WRITE_JOB) > before
    assert carried(ops, Lifecycle()) == DONE


def test_a_draft_that_lacks_more_than_a_fresh_read_orders_none(ops: Ops) -> None:
    finished(ops, admin=False)
    quiet(ops, DRAFT)
    assert stays(ops)
    assert due_in(ops) == 1200


@pytest.fixture
def told_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """No check of another test waits for the job (`outside_checks.TOLD`)."""
    monkeypatch.setattr(outside_checks, "TOLD", outside_checks.Told())


ENDED_RUN = {**run_of(HEAD)["check_run"], "status": "completed", "conclusion": "success"}
"""The check run of `run_of` once it ended."""


@pytest.mark.usefixtures("reached", "told_checks")
@pytest.mark.parametrize(
    ("event", "item"), [("check_run", {"check_run": ENDED_RUN}), ("status", status_of(HEAD))], ids=["run", "status"]
)
def test_a_check_that_ends_orders_the_read_and_the_draft_leaves(ops: Ops, event: str, item: dict[str, Any]) -> None:
    """Red before: a delivery of GitHub that named the end of a check made no row due, so the draft waited for the
    interval of the reads."""
    finished(ops)
    quiet(ops, {**DRAFT, "checks": "pending"})
    assert delivered(ops, "check_run", run_of(HEAD)).checked == ()  # one that only starts says nothing new
    assert len(delivered(ops, event, item).checked) == 1
    outside_merge.appeared(context(ops, ON))
    assert due_in(ops) == 0
    assert stays(ops)  # one check does not say how the others stand: the read decides
    reads(ops, "SUCCESS", seconds=0, isDraft=True)
    assert carried(ops, Lifecycle()) == DONE
    assert delivered(ops, event, item).checked == ()  # the read names them green already


@pytest.mark.usefixtures("reached", "told_checks")
def test_checks_that_end_order_no_second_read_within_a_minute(ops: Ops) -> None:
    finished(ops)
    quiet(ops, {**DRAFT, "checks": "pending"}, age=20)
    for _check in range(3):
        delivered(ops, "status", status_of(HEAD))
        outside_merge.appeared(context(ops, ON))
        assert due_in(ops) == outside_read.READ_SECONDS - 20


def workflow(status: str, conclusion: str | None = None) -> dict[str, Any]:
    """A `workflow_run` delivery of a workflow at `HEAD`."""
    return {"workflow_run": {"id": 9, "name": "Light", "head_sha": HEAD, "status": status, "conclusion": conclusion}}


FAILED_RUN = {"check_run": {**ENDED_RUN, "conclusion": "failure"}}
SPOILS = {
    "a check that failed": ("check_run", FAILED_RUN),
    "a check that started": ("check_run", run_of(HEAD)),
    "a status that failed": ("status", {**status_of(HEAD), "state": "failure"}),
    "a workflow that started": ("workflow_run", workflow("queued")),
    "a workflow that failed": ("workflow_run", workflow("completed", "failure")),
}
"""The deliveries after which a green state the hub read before no longer holds."""


@pytest.mark.usefixtures("reached", "told_checks")
@pytest.mark.parametrize("case", SPOILS)
def test_a_green_read_no_longer_counts_after_a_check_that_started_or_failed(ops: Ops, case: str) -> None:
    """Red before (Review 2 of #5865): the last read named the checks green, so the delivery was passed over and the
    draft left with a failing check."""
    session = finished(ops)
    quiet(ops, DRAFT, age=20)
    assert len(delivered(ops, *SPOILS[case]).checked) == 1
    assert stays(ops)
    assert asked(ops, session, target()) == refusal("checks_not_green")
    outside_merge.appeared(context(ops, ON))
    assert due_in(ops) == outside_read.READ_SECONDS - 20
    reads(ops, "FAILURE", seconds=outside_read.READ_SECONDS - 20, isDraft=True)
    assert stays(ops)
    reads(ops, "SUCCESS", seconds=outside_read.READ_SECONDS, isDraft=True)
    assert carried(ops, Lifecycle()) == DONE


@pytest.mark.usefixtures("reached", "told_checks")
def test_a_pass_orders_the_read_a_stopped_hub_did_not(ops: Ops) -> None:
    """The order of the read waits in memory alone; that the green state no longer holds does not."""
    finished(ops)
    quiet(ops, DRAFT, age=20)
    delivered(ops, "check_run", FAILED_RUN)
    outside_checks.TOLD.take()
    assert stays(ops)
    assert due_in(ops) == outside_read.READ_SECONDS - 20


@pytest.mark.usefixtures("reached", "told_checks")
@pytest.mark.parametrize(
    ("event", "item"),
    [("check_run", {"check_run": ENDED_RUN}), ("workflow_run", workflow("completed", "success"))],
    ids=["check", "workflow"],
)
def test_a_success_takes_no_green_state_back(ops: Ops, event: str, item: dict[str, Any]) -> None:
    finished(ops)
    assert delivered(ops, event, item).checked == ()
    assert carried(ops, Lifecycle()) == DONE


def stored(ops: Ops, began: float) -> None:
    """A green read that began `began` seconds ago is stored now (`outside_read.WRITE`)."""
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT id, repo, number, ready_operation, ready_outcome FROM hub.pull_record_pull"
        ).fetchone()
        params = outside_read.write_params(row, "open", DRAFT, now, began=now - timedelta(seconds=began))
        assert connection.execute(outside_read.WRITE, params).rowcount == 1


@pytest.mark.usefixtures("reached", "told_checks")
def test_a_green_read_that_began_before_the_check_failed_does_not_count(ops: Ops) -> None:
    finished(ops)
    delivered(ops, "check_run", FAILED_RUN)
    stored(ops, 5)
    assert stays(ops)
    ops.hub.clock.advance(10)
    stored(ops, 5)
    assert carried(ops, Lifecycle()) == DONE


@pytest.mark.usefixtures("reached", "told_checks")
def test_a_check_that_fails_between_the_mark_and_the_claim_stops_the_write(ops: Ops) -> None:
    finished(ops)
    assert carried(ops, Lifecycle(error=UNDECIDED)) == {"ordered": 1, "deferred": 1}
    delivered(ops, "check_run", FAILED_RUN)
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"stale": 1}
    assert lifecycle.written == []


@pytest.mark.usefixtures("reached", "told_checks")
def test_a_failed_check_is_kept_for_every_head_while_a_pull_request_is_open(ops: Ops) -> None:
    """A read under way may bring the head into the row only after the delivery."""
    finished(ops)
    heads = "SELECT head_sha FROM hub.pull_record_check ORDER BY head_sha"
    assert delivered(ops, "check_run", run_of(NEWER)).checked == ()
    assert ops.desk.rows(heads) == [(NEWER,)]
    read(ops, DRAFT, state="closed")
    assert delivered(ops, "check_run", run_of(HEAD)).checked == ()
    assert ops.desk.rows(heads) == [(NEWER,)]


@pytest.mark.parametrize("outcome", [None, "claimed", "done"])
def test_a_start_of_the_light_checks_after_the_green_read_keeps_it_a_draft(ops: Ops, outcome: str | None) -> None:
    """Red before (Review 2 of #5865): the start was asked for or sent after the read, whose checks were green."""
    facts = {**DRAFT, "light_workflows": [".github/workflows/light.yaml"]}
    finished(ops, facts)
    start = "UPDATE hub.pull_record_pull SET light_head = head_sha, light_at = %s, light_outcome = %s"
    ops.desk.execute(start, ops.hub.clock(), outcome)
    assert stays(ops)
    ops.desk.execute(start, ops.hub.clock(), "done")
    ops.hub.clock.advance(1)
    read(ops, facts)
    assert carried(ops, Lifecycle()) == DONE


def test_an_earlier_pull_request_that_is_open_keeps_it_a_draft(ops: Ops) -> None:
    finished(ops, {**DRAFT, "after_pulls": [NUMBER - 1]})
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, task_id, head_sha, head_at, updated_at,"
        " created_at, state) SELECT %s, org_id, wg_id, repo, %s, task_id, head_sha, head_at, updated_at, created_at,"
        " 'open' FROM hub.pull_record_pull WHERE number = %s",
        uuid7(),
        NUMBER - 1,
        NUMBER,
    )
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {}
    assert lifecycle.written == []


def test_a_protected_path_leaves_draft_and_its_merge_waits_for_a_person(ops: Ops) -> None:
    finished(ops)
    assert carried(ops, Lifecycle()) == DONE
    read(ops, READ)
    built(ops, guardless(protected=True))
    assert merged(ops) == {"protected_path": 1}


def test_without_a_writer_or_githubs_answer_nothing_is_marked(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    finished(ops)
    assert outside_write.run_pass(ops.hub.pool, ops.hub.clock(), live.OrgWriters()) == {}
    with monkeypatch.context() as patch:
        patch.setattr(github_access, "process_scope", lambda: None)
        assert stays(ops)
    assert carried(ops, Lifecycle()) == DONE


def test_a_row_another_process_holds_and_one_that_fails_wait_for_the_next_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    finished(ops)
    with ops.hub.pool.connection() as holder, holder.transaction():
        assert holder.execute("SELECT id FROM hub.pull_record_pull FOR NO KEY UPDATE").fetchall()
        assert carried(ops, Lifecycle()) == {}

    def broken(*_named: Any) -> None:
        raise RuntimeError("the decision of this row fails")

    with monkeypatch.context() as patch:
        patch.setattr(outside_own, "refused", broken)
        assert stays(ops)
    assert "records.outside_write order row=" in caplog.text
    assert carried(ops, Lifecycle()) == DONE


def test_the_conditions_are_asked_again_before_the_write(ops: Ops) -> None:
    """The first write is sent nowhere, so the mark waits; a person sets the link `off` before the next pass."""
    finished(ops)
    assert carried(ops, Lifecycle(error=UNDECIDED)) == {"ordered": 1, "deferred": 1}
    set_to(ops, created_link(ops), "off")
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"stale": 1}
    assert lifecycle.written == []


def again(ops: Ops, attempt: int) -> None:
    """Right before the wait after `attempt` Readies ends the hub asks for none; then the wait is over."""
    wait = plan.unsent_wait(attempt).total_seconds()
    ops.hub.clock.advance(wait - 1)
    read(ops, DRAFT)
    assert carried(ops, Lifecycle()) == {}
    ops.hub.clock.advance(1)
    read(ops, DRAFT)


PASSES = live.WriteRefused("github_502")
"""A refusal that passes by itself (`prflow.store.READY_PASSES`)."""


def test_a_failure_that_passes_is_tried_again_at_most_three_times_in_a_row(ops: Ops) -> None:
    finished(ops)
    for attempt in range(1, outside_own.MAX_ATTEMPTS + 1):
        assert carried(ops, Lifecycle(error=PASSES)) == {"ordered": 1, "refused:github_502": 1}
        if attempt < outside_own.MAX_ATTEMPTS:
            again(ops, attempt)
    ops.hub.clock.advance(plan.UNSENT_WAIT_MAX.total_seconds())
    read(ops, DRAFT)
    assert carried(ops, Lifecycle()) == {}
    # a new head starts anew
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_head = %s", NEWER)
    assert carried(ops, Lifecycle()) == DONE


def test_a_refusal_for_good_is_final_for_the_head(ops: Ops) -> None:
    finished(ops)
    assert carried(ops, Lifecycle(error=REFUSING)) == {"ordered": 1, "refused:github_403": 1}
    ops.hub.clock.advance(plan.UNSENT_WAIT_MAX.total_seconds())
    read(ops, DRAFT)
    assert carried(ops, Lifecycle()) == {}


def test_a_ready_github_carried_out_is_final_although_a_person_set_it_back(ops: Ops) -> None:
    finished(ops)
    assert carried(ops, Lifecycle()) == DONE
    ops.hub.clock.advance(plan.UNSENT_WAIT_MAX.total_seconds())
    read(ops, DRAFT)
    assert carried(ops, Lifecycle()) == {}


def test_a_sessions_ready_that_ended_unwritten_is_followed_by_the_hubs_own(ops: Ops) -> None:
    session = finished(ops, {**DRAFT, "base_ref": None})
    assert asked(ops, session, target())["state"] == "accepted"
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = %s", outside_write.UNWRITTEN)
    again(ops, 1)
    assert marks(ops) == [(HEAD, OWN, outside_write.UNWRITTEN, True)]
    assert carried(ops, Lifecycle()) == DONE
    assert marks(ops) == [(HEAD, None, "done", True)]


@pytest.mark.parametrize("outcome", [None, *outside_ready.IN_FLIGHT])
def test_a_ready_that_runs_is_never_joined_by_another(ops: Ops, outcome: str | None) -> None:
    session = finished(ops)
    assert asked(ops, session, target())["state"] == "accepted"
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = %s", outcome)
    with ops.hub.pool.connection() as connection:
        found = connection.execute("SELECT id FROM hub.pull_record_pull").fetchone()
        row = outside_ready.kept_of(connection.execute(outside_ready.HELD, found).fetchone())
        candidates = (ops.hub.clock() - outside_ready.FRESH, UUID(int=0), outside_write.LIMIT)
        assert connection.execute(outside_own.CANDIDATES, candidates).fetchall() == []
    assert not outside_own.due(row, ops.hub.clock())


def test_the_statement_and_the_rule_name_the_same_outcomes() -> None:
    assert outside_own.MAX_ATTEMPTS == readying.MAX_ATTEMPTS
    for outcomes in (outside_own.ENDED, outside_ready.IN_FLIGHT):
        assert "(" + ", ".join(f"'{outcome}'" for outcome in outcomes) + ")" in outside_own.CANDIDATES


def test_a_read_that_finishes_a_draft_wakes_the_job_and_the_draft_leaves(ops: Ops) -> None:
    """The whole way from GitHub's answer: the read keeps the facts the hub's own Ready asks."""
    kept(ops)
    before = wakes(outside_hold.WRITE_JOB)
    reads(ops, "SUCCESS", isDraft=True)
    assert wakes(outside_hold.WRITE_JOB) > before
    assert carried(ops, Lifecycle()) == DONE


def guard(**section: Any) -> dict[str, Any]:
    return {"text": json.dumps({"auto_merge": section} if section else {}), "isTruncated": False}


@pytest.mark.parametrize(
    ("found", "exists", "bases"),
    [
        (None, False, None),
        (guard(), True, ["develop"]),
        (guard(enabled=True), True, ["develop"]),
        (guard(bases=["develop", "trunk", 7, "a b"]), True, ["develop", "trunk"]),
        (guard(bases="develop"), True, []),
        (guard(bases=["develop"] * (outside_read.BASES_MAX + 1)), True, []),
        ({"text": "{", "isTruncated": False}, None, None),
        ({"text": "[]", "isTruncated": False}, None, None),
        ({"text": "{}", "isTruncated": True}, None, None),
    ],
)
def test_the_read_keeps_the_bases_of_the_trusted_file(
    found: dict[str, Any] | None, exists: bool | None, bases: list[str] | None
) -> None:
    answer = {"repository": {**ANSWER["repository"], "guard": found}}
    _state, facts = outside_read.facts_of(answer, REPO, NUMBER)
    assert facts is not None
    assert (facts["guard_file"], facts.get(outside_read.BASES)) == (exists, bases)
