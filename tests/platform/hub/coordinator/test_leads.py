"""U-HUB-coordinator while the hub leads every pull request (switch `hub_leads_pulls`; ADR-1417, addendum "The hub leads
every pull request"; `agent_hub.coordinator.enrol`, `agent_hub.coordinator.store`), against a real PostgreSQL."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.autofix import store as autofix
from agent_hub.coordinator import enrol, machine, store
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.sessions.taskstate import lock_task
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _checks,
    _driver,
    _jobs,
    _now,
    _off,
    _on,
    _post,
    _pull,
    _review,
    _session,
    _set,
    _state,
    _sweep,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows


@pytest.fixture
def switches() -> features.Switches | None:
    """Every feature on, `hub_leads_pulls` too (`tests/platform/feature_switches.py`)."""
    return None


def _modes(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT mode, state, way FROM hub.task_mode WHERE task_id = %s ORDER BY mode", task
    )
    return rows


def _enrol(ops: Ops) -> int:
    hub = ops.hub.app.state.hub
    return enrol.enrol(SimpleNamespace(pool=ops.hub.pool, clock=hub.clock, config=hub.config))


def test_the_hub_leads_the_open_pull_request_of_a_task_without_the_mode(ops: Ops) -> None:
    task, session = ops.session()
    _pull(ops, task)
    _session(ops, session, "idle")
    assert _modes(ops, task) == []
    _sweep(ops, _now(ops))
    assert _modes(ops, task) == [("coordinator", "on", "hub")]
    state = _state(ops, task)
    assert state.order is not None
    assert (state.step, state.order.kind, state.order.leads) == ("quick_checks", "quick_checks", True)
    [job] = _jobs(ops)
    assert "Run the lint, format and type checks" in str(job)
    switched = [row for row in audit_rows(ops.desk, "task.mode_on") if row[0] == "hub"]
    assert len(switched) == 1
    assert _enrol(ops) == 0  # once per task
    assert _post(ops, str(state.order.id), session).status_code == 200


def test_a_member_reads_that_the_hub_switched_the_mode_on(ops: Ops) -> None:
    task, _session_id = ops.session()
    _pull(ops, task)
    assert _enrol(ops) == 1
    found = ops.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert found.status_code == 200, found.text
    assert '"way":"hub"' in found.text.replace(" ", "")


def test_a_person_s_own_choice_and_a_wait_for_a_person_stay(ops: Ops) -> None:
    task, _session_id = _on(ops)
    repo = _pull(ops, task)
    _off(ops, task)  # a person took the task out of the hub's hands
    assert _enrol(ops) == 0
    ops.desk.execute("UPDATE hub.task_mode SET reason = 'chooser_left' WHERE task_id = %s", task)
    _set(ops, repo, labels=["waits-for:dev-one"])
    assert _enrol(ops) == 0
    _set(ops, repo, labels=["platform"])
    assert _enrol(ops) == 1  # an end nobody chose is no choice


@pytest.mark.parametrize("case", ["closed_task", "closed_pull", "not_core", "unlisted"])
def test_only_an_open_pull_request_of_an_open_task_in_a_core_repository_is_led(ops: Ops, case: str) -> None:
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    if case == "closed_task":
        ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    elif case == "closed_pull":
        _set(ops, repo, state="merged")
    elif case == "not_core":
        ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)
    else:
        ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", repo)
    assert _enrol(ops) == 0
    assert _modes(ops, task) == []


def test_a_running_review_of_a_release_is_never_led(ops: Ops) -> None:
    """The driver of the mode writes prompts, and nobody puts words into a running review; once it has ended its task is
    one like every other."""
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    ops.desk.execute(
        "INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha, head_sha,"
        " from_sha, person_id, state, created_at, updated_at)"
        " VALUES (%s, %s, %s, %s, 7, 'release_review', 'main', %s, %s, %s, %s, 'running', now(), now())",
        *(task, ops.desk.org, ops.desk.wg, repo, "e" * 40, "f" * 40, "e" * 40, ops.scene.writer.id),
    )
    assert _enrol(ops) == 0
    assert _modes(ops, task) == []
    ops.desk.execute("UPDATE hub.release_review_run SET state = 'ended', reason = 'session_idle'")
    assert _enrol(ops) == 1


def test_a_task_another_transaction_holds_is_left_for_the_next_pass(ops: Ops) -> None:
    task, _session_id = ops.session()
    _pull(ops, task)
    with transaction(ops.hub.pool) as connection:
        assert lock_task(connection, task) is not None
        assert _enrol(ops) == 0
    assert _enrol(ops) == 1


def test_a_conflict_goes_ahead_of_the_task_s_other_work(ops: Ops) -> None:
    """Two pull requests of one task: the older one conflicts, the newest one has its first job due; the task's one job
    is the conflict, and the newest names the wait."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _another(ops, task, repo, NUMBER + 1, "d" * 40)
    ops.desk.execute("UPDATE hub.core_pull SET mergeable = 'conflict' WHERE repo_id = %s AND number = %s", repo, NUMBER)
    _session(ops, session, "idle")
    _sweep(ops, _now(ops))
    newest = _driver(ops, task)
    assert (newest["order"], newest["wait_reason"]) == (None, "other_job")
    [older] = newest["others"].values()
    assert older["order"]["kind"] == "conflict"


def test_the_hub_leads_a_pull_request_once_its_machine_drives_it(ops: Ops) -> None:
    """`store.leading`, by which auto-fix leaves a conflict to the machine."""
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)

    def leading() -> bool:
        with transaction(ops.hub.pool) as connection:
            return store.leading(connection, UUID(task), pull_id)

    assert not leading()
    _sweep(ops, _now(ops))
    assert leading()
    _off(ops, task)
    assert not leading()


def _leading(ops: Ops, task: str, repo: str) -> bool:
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    with transaction(ops.hub.pool) as connection:
        return store.leading(connection, UUID(task), pull_id)


def test_a_draft_without_a_change_is_led_from_its_first_push_on(ops: Ops) -> None:
    """Review 1 of #2620: the machine has no job for an empty first commit, so its task keeps the rules of a task
    without the mode; a count of another head says nothing about this one."""
    task, _session_id = ops.session()
    repo = _pull(ops, task, changed_files=0)
    assert _enrol(ops) == 0
    assert _modes(ops, task) == []
    _set(ops, repo, head_sha="d" * 40)  # the first push, read with a change
    assert _enrol(ops) == 1


def test_auto_fix_keeps_the_conflicts_the_machine_gives_no_job_for(ops: Ops) -> None:
    """Both reviews of #2620: a pull request held by its label, and a head on which the machine asked the person for a
    reason a conflict does not end (`no_push`, `rounds`), as the task's pull request and as one of its others."""
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    _sweep(ops, _now(ops))
    assert _leading(ops, task, repo)
    _set(ops, repo, labels=["waits-for:dev-one"])
    assert not _leading(ops, task, repo)
    _set(ops, repo, labels=["platform"])
    kept = {"repo": REPO, "number": NUMBER, "head": HEAD, "step": "asked"}
    for reason, led in (("no_push", False), ("rounds", False), ("no_verdict", True), ("checks", True)):
        own = {**kept, "order": {"reason": reason}}
        for state in (own, {store.OTHERS: {store.key_of(REPO, NUMBER): own}}):
            ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)
            assert _leading(ops, task, repo) is led, (reason, state)
    # a question on an earlier head holds nothing
    earlier = {**kept, "head": "d" * 40, "order": {"reason": "no_push"}}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(earlier), task)
    assert _leading(ops, task, repo)


def test_a_failed_read_of_the_tasks_to_lead_never_ends_the_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The pass still decides every task that has the mode."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")

    def failing(_connection: Any) -> list[UUID]:
        raise RuntimeError("invented failure")

    monkeypatch.setattr(enrol, "wanted", failing)
    _sweep(ops, _now(ops))
    assert _state(ops, task).order is not None
    assert "coordinator.enrol reading the tasks failed" in caplog.text


def test_a_light_run_only_its_time_limit_ended_is_no_fix_job_yet(ops: Ops) -> None:
    task, session = ops.session()
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT %s, org_id, repo_id, head_sha, 'check_run', 'unit', 'completed', 'cancelled', 91, now()"
        " FROM hub.core_pull WHERE repo_id = %s",
        str(uuid7()),
        repo,
    )
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    details = {"check_details": {"not_started": [], "helpers": [], "time_limit": [91]}}
    _checks(ops, repo, "failure", built=now, red=True, more=details)
    _sweep(ops, now)
    state = _state(ops, task)
    assert (state.order, state.wait_reason, state.limited) == (None, "rerun_pending", (91,))
    later = now + machine.RERUN_WAIT + timedelta(minutes=1)
    _checks(ops, repo, "failure", built=later, red=True, more=details)
    _sweep(ops, later)
    ordered = _state(ops, task).order
    assert ordered is not None
    assert ordered.kind == "fix_checks"


def test_auto_fix_never_orders_a_conflict_the_machine_ordered(ops: Ops) -> None:
    """Review 1 of #2659: the label came, or the machine asked, after the conflict was ordered on this head."""
    task, _session_id = ops.session()
    repo = _pull(ops, task, mergeable="conflict")
    _sweep(ops, _now(ops))
    assert _driver(ops, task)["order"]["kind"] == "conflict"
    _set(ops, repo, labels=["waits-for:dev-one"])
    assert _leading(ops, task, repo)
    asked = {"repo": REPO, "number": NUMBER, "head": HEAD, "step": "asked", "conflict_given": True}
    kept = {**asked, "order": {"reason": "no_push"}}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(kept), task)
    assert _leading(ops, task, repo)
    _set(ops, repo, head_sha="d" * 40)  # another head: the label holds it, so auto-fix orders its conflict
    assert not _leading(ops, task, repo)


@pytest.mark.parametrize("state", ["ordered", "handed", "taken"])
def test_the_machine_waits_for_an_order_auto_fix_gave_before(ops: Ops, state: str) -> None:
    task, session = ops.session()
    repo = _pull(ops, task, mergeable="conflict")
    _session(ops, session, "idle")
    ops.desk.execute(
        "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, ordered_at)"
        " SELECT %s, id, org_id, %s, head_sha, %s, 'develop', %s, now() FROM hub.core_pull WHERE repo_id = %s",
        str(uuid7()),
        task,
        "b" * 40,
        state,
        repo,
    )
    _sweep(ops, _now(ops))
    waiting = _state(ops, task)
    assert (waiting.order, waiting.wait_reason) == (None, "auto_fix")
    ops.desk.execute("UPDATE hub.pr_fix SET state = 'lost', ended_at = now()")
    _sweep(ops, _now(ops))
    ordered = _state(ops, task).order
    assert ordered is not None
    assert ordered.kind == "conflict"


def test_the_machine_leaves_a_conflict_auto_fix_decides_right_now(ops: Ops) -> None:
    """Auto-fix holds the pull request's lock while it decides, so the machine orders nothing beside it."""
    task, session = ops.session()
    repo = _pull(ops, task, mergeable="conflict")
    _session(ops, session, "idle")
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    with transaction(ops.hub.pool) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (autofix.PULL_LOCK, str(pull_id)))
        _sweep(ops, _now(ops))
        assert _state(ops, task).order is None
    _sweep(ops, _now(ops))
    assert _state(ops, task).order is not None


def _shared(ops: Ops) -> tuple[str, str, str]:
    """Two tasks in the mode that both name the same pull request in its title; neither is responsible yet."""
    first, session = _on(ops)
    second, other = _on(ops)
    repo = _pull(ops, first)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) VALUES (%s, %s, %s, %s, %s,"
        " 'title', now())",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        second,
    )
    for one in (session, other):
        _session(ops, one, "idle")
    return first, second, repo


@pytest.mark.parametrize("responsible", [0, 1, None], ids=["first", "second", "none"])
def test_two_tasks_never_drive_the_same_pull_request(ops: Ops, responsible: int | None) -> None:
    """Both reviews of #2580: each task in the mode got the pull request's jobs."""
    first, second, repo = _shared(ops)
    tasks = (first, second)
    driving = max(tasks) if responsible is None else tasks[responsible]
    if responsible is not None:
        _set(ops, repo, responsible_task=driving)
    [idle] = [task for task in tasks if task != driving]
    _sweep(ops, _now(ops))
    assert _state(ops, driving).order is not None
    left = _state(ops, idle)
    assert (left.step, left.order, left.start_reason) == ("start", None, "not_tied")
    assert len(_jobs(ops)) == 1  # and no hand-back: the pull request is driven
    assert (_leading(ops, driving, repo), _leading(ops, idle, repo)) == (True, False)
    # no job of the hub continues the other task, so its early turn end is answered as without the mode
    condition = f"SELECT {store.normal_turns('tm.task_id')} FROM hub.task_mode tm WHERE task_id = %s"
    assert ops.desk.rows(condition, idle) == [(True,)]
    assert ops.desk.rows(condition, driving) == [(False,)]
    # the driving task leaves the mode: the other one takes over
    _off(ops, driving)
    _sweep(ops, _now(ops))
    assert _state(ops, idle).order is not None
