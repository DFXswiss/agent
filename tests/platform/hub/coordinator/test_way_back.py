"""U-HUB-coordinator: the way back when the hub stops leading, and a pull request whose task changes (ADR-1417, addendum
"The way back"; `agent_hub.coordinator.withdraw`, `store._taken_from`, `machine.handed_over`, and the guard of ADR-1517,
`agent_hub.openpulls.store`, "Left by the hub"), against a real PostgreSQL."""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import try_audit_lock, wait_audit_lock
from agent_hub.autofix import jobs as autofix_jobs
from agent_hub.coordinator import failing, figurestore, jobs, machine, noted, store, withdraw
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.modes import routes as mode_routes
from agent_hub.modes import store as modes
from agent_hub.notices import pull as pull_notice
from agent_hub.openpulls import jobs as guard_jobs
from agent_hub.openpulls import store as guard
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import PLATFORM_TURN
from agent_hub.sessions.taskstate import HUB, lock_task
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _checks,
    _driver,
    _ended,
    _helper,
    _hinted,
    _jobs,
    _main_sessions,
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
    _turn,
)
from tests.platform.hub.coordinator.test_hub_leads import _enrol, _modes, _pulled, _put
from tests.platform.hub.coordinator.test_leads import _shared
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

NEXT_HEAD = "d" * 40
LATER = guard.GUARD_AFTER + timedelta(minutes=1)
SECOND = timedelta(seconds=1)
TICKS = [0.0]
"""The monotonic time of the withdrawal, which stands still until a test moves it."""


@pytest.fixture(autouse=True)
def _first_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard starts at the first pull request (the position is the process's own), and no task is noted yet."""
    guard_jobs._after[0] = guard.FIRST
    monkeypatch.setattr(noted, "NOTED", noted.Noted())
    monkeypatch.setattr(withdraw, "STATE", withdraw.State())
    TICKS[0] = 0.0
    monkeypatch.setattr(withdraw, "monotonic", lambda: TICKS[0])
    monkeypatch.setattr(jobs, "_stepped", {})
    monkeypatch.setattr(jobs, "_waiting", {})
    monkeypatch.setattr(jobs, "_alarm", [math.inf])


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """The jobs the setting's route, the withdrawal and a note wake, with their delay."""
    found: list[tuple[str, float]] = []
    for module in (withdraw, noted):
        monkeypatch.setattr(module, "wake", lambda name, after=0.0: found.append((name, after)))
    return found


def _fresh(woken: list[tuple[str, float]]) -> None:
    """Forget what the preparation of a test noted and woke."""
    noted.NOTED.take()
    woken.clear()


STEP = (noted.JOB, noted.SETTLE_S)
"""The job a note wakes."""


def _pass(ops: Ops) -> None:
    """One pass of `coordinator.step`, a few seconds from now: the turns of `_turn` ended by then."""
    jobs.step_noted(_context(ops, _now(ops) + 3 * SECOND))


def _context(ops: Ops, now: datetime | None = None) -> Any:
    hub = ops.hub.app.state.hub
    return SimpleNamespace(pool=ops.hub.pool, clock=hub.clock if now is None else lambda: now, config=hub.config)


def _withdraw(ops: Ops) -> int:
    return withdraw.run(_context(ops))


def _guard(ops: Ops, now: datetime) -> dict[str, int]:
    """One pass of the guard once the hub built the facts of every pull request's newest change, which the guard waits
    for first (`agent_hub.openpulls.jobs`); that wait has tests of its own (`openpulls/test_openpulls_events.py`)."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base, %s, true, %s,"
        " GREATEST(p.read_at, p.changed_at) FROM hub.core_pull p WHERE p.org_id = %s ON CONFLICT (repo_id, number)"
        " DO UPDATE SET head_sha = EXCLUDED.head_sha, source_read_at = EXCLUDED.source_read_at",
        Jsonb({"checks": "pending", "light_missing": False, "red_checks": False, "heavy_rows_v2": "success"}),
        now,
        ops.desk.org,
    )
    return guard_jobs.sweep(_context(ops, now))


def _reason(ops: Ops, task: str) -> tuple[Any, ...]:
    [row] = ops.desk.rows("SELECT state, way, reason, changed_by FROM hub.task_mode WHERE task_id = %s", task)
    return tuple(row)


def _notices(ops: Ops) -> list[dict[str, Any]]:
    answer = ops.fleet.client(ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == "pull"]


def _driven(ops: Ops) -> tuple[str, str, str, datetime]:
    """A task the hub enrolled whose pull request got its first job: task, session, repository and the pass's time."""
    lead(ops.desk)
    task, session = ops.session()
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert (_modes(ops, task), order.kind) == ([("coordinator", "on", "hub")], "review_1")
    return task, session, repo, now


def _leave(ops: Ops, task: str, way: str) -> None:
    """The hub stops leading the task's pull requests: by the workgroup's setting, or a person ends the task's mode."""
    if way == "setting":
        assert _put(ops, False)[0] == 200
        assert _withdraw(ops) == 1
    else:
        _off(ops, task)


def _mode_on(ops: Ops, task: str) -> None:
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={}).status_code == 200


def _ordered(ops: Ops, job: str = "review_1") -> int:
    """How often the machine ordered the job, for whichever task."""
    return len([row for row in audit_rows(ops.desk, "task.mode_driver") if row[3].get("job") == job])


WAYS = pytest.mark.parametrize("way", ["setting", "person"])


# ------------------------------------------------------------------------------------------------- the withdrawal


def test_the_setting_off_ends_the_modes_the_hub_switched_on_and_no_other(
    ops: Ops, woken: list[tuple[str, float]]
) -> None:
    led, _session_id = ops.session()
    _pull(ops, led)
    chosen, _chosen_session = _on(ops)
    elsewhere, _elsewhere_session = ops.session()
    _pulled(ops, elsewhere, "invented-org/invented-elsewhere")
    other = new_id()
    ops.desk.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", other, ops.desk.org
    )
    ops.desk.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", other, elsewhere)
    lead(ops.desk)
    lead(ops.desk, wg=other)
    assert _enrol(ops) == 2
    assert _withdraw(ops) == 0  # both workgroups lead
    lead(ops.desk, enabled=False)
    _fresh(woken)
    assert _withdraw(ops) == 1
    assert _reason(ops, led) == ("off", "hub", "hub_leads_off", None)
    assert _modes(ops, chosen) == [("coordinator", "on", "web")]
    assert _modes(ops, elsewhere) == [("coordinator", "on", "hub")]
    assert woken == [STEP]  # the guard answers for the task's pull request at once
    assert noted.NOTED.take() == ([], [UUID(led)])
    [row] = audit_rows(ops.desk, "task.mode_off")
    assert (row[0], row[1], str(row[2])) == ("hub", None, led)
    detail = {"mode": "coordinator", "reason": "hub_leads_off", "chosen_by": ANY, "operation_id": None}
    assert row[3] == detail
    assert _withdraw(ops) == 0
    assert len(woken) == 1  # a pass that ends nothing wakes nothing


def test_the_setting_on_again_takes_the_task_again_but_never_one_a_person_took_out(ops: Ops) -> None:
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    lead(ops.desk, enabled=False)
    assert _withdraw(ops) == 1
    assert _enrol(ops) == 0
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert _modes(ops, task) == [("coordinator", "on", "hub")]
    _off(ops, task)
    lead(ops.desk, enabled=False)
    assert _withdraw(ops) == 0  # off already: the person's reason stays
    lead(ops.desk)
    assert _enrol(ops) == 0
    assert _reason(ops, task)[2] == "person"


def test_a_closed_task_s_mode_is_withdrawn_too(ops: Ops) -> None:
    """So the task does not come back in the mode of a hub that leads no more when somebody opens it again."""
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    lead(ops.desk, enabled=False)
    assert _withdraw(ops) == 1
    assert _reason(ops, task)[:3] == ("off", "hub", "hub_leads_off")


def test_a_held_task_is_tried_again_and_one_failure_stops_no_other(
    ops: Ops, woken: list[tuple[str, float]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Three tasks in pages of one: one is held by another transaction, one fails, and the third goes off."""
    monkeypatch.setattr(withdraw, "PAGE", 1)
    tasks = []
    for number in range(3):
        task, _session_id = ops.session()
        _pulled(ops, task, f"invented-org/invented-{number}")
        tasks.append(task)
    held, broken, fine = sorted(tasks)
    lead(ops.desk)
    assert _enrol(ops) == 3
    lead(ops.desk, enabled=False)
    _fresh(woken)
    real = modes.switch_off

    def failing(connection: Any, task: Any, *args: Any, **options: Any) -> bool:
        if str(task.id) == broken:
            raise RuntimeError("invented failure")
        return real(connection, task, *args, **options)

    with monkeypatch.context() as patched, transaction(ops.hub.pool) as holder:
        patched.setattr(modes, "switch_off", failing)
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (UUID(held),))
        assert _withdraw(ops) == 1
    assert [_reason(ops, task)[0] for task in (held, broken, fine)] == ["on", "on", "off"]
    assert woken == [STEP, (withdraw.JOB, withdraw.RETRY_SECONDS)]
    assert noted.NOTED.take() == ([], [UUID(fine)])
    assert f"coordinator.withdraw task={broken} failed" in caplog.text
    assert _withdraw(ops) == 2


def test_a_busy_audit_lock_is_tried_again_and_is_no_failure(
    ops: Ops, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture
) -> None:
    """Every writer of an audit row holds the global audit lock until its commit. Red on the old state: the enrolment
    and the withdrawal took it for a failure of the task, and the withdrawal waited for the next pass."""
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    with transaction(ops.hub.pool) as holder:
        wait_audit_lock(holder)
        assert _enrol(ops) == 0
    assert _enrol(ops) == 1
    lead(ops.desk, enabled=False)
    _fresh(woken)
    with transaction(ops.hub.pool) as holder:
        wait_audit_lock(holder)
        assert _withdraw(ops) == 0
    assert woken == [(withdraw.JOB, withdraw.RETRY_SECONDS)]
    assert f"task={task} failed" not in caplog.text
    assert _modes(ops, task) == [("coordinator", "on", "hub")]
    assert _withdraw(ops) == 1


def test_a_mode_s_row_a_decision_holds_is_never_waited_for(
    ops: Ops, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture
) -> None:
    """A decision of the coordinator holds the mode's row and takes the global audit lock at its end. Red on the old
    state: the withdrawal held the audit lock and the task's row and waited for the mode's row, a deadlock."""
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    lead(ops.desk, enabled=False)
    _fresh(woken)
    # the holder's transaction ends before the pool waits for its thread, so a withdrawal that waits ends the test too
    with ThreadPoolExecutor(max_workers=1) as pool, transaction(ops.hub.pool) as holder:
        assert holder.execute(store.ROW, (UUID(task), store.MODE)).fetchone() is not None  # as `store.step`
        assert pool.submit(_withdraw, ops).result(timeout=10) == 0
        try_audit_lock(holder)  # free: the withdrawal ended and kept no lock
    assert woken == [(withdraw.JOB, withdraw.RETRY_SECONDS)]
    assert f"task={task} failed" not in caplog.text
    assert _modes(ops, task) == [("coordinator", "on", "hub")]
    assert _withdraw(ops) == 1


def test_a_setting_that_is_on_again_under_the_task_s_row_withdraws_nothing(ops: Ops) -> None:
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert withdraw._switch_off(_context(ops), UUID(task), Effects()) is False
    assert _modes(ops, task) == [("coordinator", "on", "hub")]


def _lost_tasks(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The tasks each warning of a loss of the event path names, and nothing of the log before."""
    found = [str(record.args) for record in caplog.records if withdraw.LOST_METRIC in record.getMessage()]
    caplog.clear()
    return found


def _next_pass(ops: Ops) -> int:
    """A pass late enough to judge what an earlier one ended without a signal."""
    TICKS[0] += 1.0
    return _withdraw(ops)


def test_what_a_timed_pass_ends_without_a_signal_is_a_loss_of_the_event_path(
    ops: Ops, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture
) -> None:
    """Red on the old state: such a pass logged the same line as every other one. The setting is changed without the
    route here, so no signal follows it."""
    task, _session_id = ops.session()
    _pull(ops, task)

    def led_and_left() -> None:
        lead(ops.desk)
        assert _enrol(ops) == 1
        lead(ops.desk, enabled=False)

    led_and_left()
    assert _withdraw(ops) == 1
    assert _lost_tasks(caplog) == []  # the first pass after a start: a restart may have lost the signal
    led_and_left()
    assert _withdraw(ops) == 1
    assert _lost_tasks(caplog) == []  # its signal may still come
    assert _next_pass(ops) == 0
    [named] = _lost_tasks(caplog)
    assert task in named
    assert _next_pass(ops) == 0
    assert _lost_tasks(caplog) == []  # said once
    lead(ops.desk)
    assert _enrol(ops) == 1
    _fresh(woken)
    assert _put(ops, False)[0] == 200
    assert (withdraw.JOB, 0.0) in woken
    assert _withdraw(ops) == 1
    assert _next_pass(ops) == 0
    assert _lost_tasks(caplog) == []  # the route signalled it


def test_a_pass_between_the_commit_and_its_signal_loses_nothing(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Two passes run after the route's commit and before its signal: a timed one, and one another workgroup's signal
    began. Red on the old state: the first of them logged a loss of the event path."""
    other = _second_workgroup(ops)
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert _withdraw(ops) == 0  # the first pass after a start
    real = withdraw.signal
    passes: list[int] = []

    def late(wg_id: UUID) -> None:
        passes.append(_withdraw(ops))
        real(other)
        passes.append(_withdraw(ops))
        real(wg_id)

    monkeypatch.setattr(withdraw, "signal", late)
    assert _put(ops, False)[0] == 200
    assert passes == [1, 0]
    assert _next_pass(ops) == 0
    assert _next_pass(ops) == 0
    assert _lost_tasks(caplog) == []
    assert withdraw.STATE.doubted == []


@pytest.mark.parametrize("gap", [0.0, 1.0])
def test_two_ends_of_one_task_without_a_signal_are_two_losses(
    ops: Ops, caplog: pytest.LogCaptureFixture, gap: float
) -> None:
    """The task is enrolled and withdrawn again before or in the pass that judges its first end. Red before: one doubt
    was kept for each task, so the second end replaced the first."""
    task, _session_id = ops.session()
    _pull(ops, task)
    assert _withdraw(ops) == 0  # the first pass after a start
    for _ in range(2):
        lead(ops.desk)
        assert _enrol(ops) == 1
        lead(ops.desk, enabled=False)
        TICKS[0] += gap
        assert _withdraw(ops) == 1
    assert _next_pass(ops) == 0
    assert sum(named.count(task) for named in _lost_tasks(caplog)) == 2
    assert _next_pass(ops) == 0
    assert _lost_tasks(caplog) == []


@pytest.mark.parametrize(("after", "losses"), [(0.5, 0), (1.0, 1), (20.0, 1)])
def test_only_a_signal_within_a_second_clears_a_doubt(
    ops: Ops, caplog: pytest.LogCaptureFixture, after: float, losses: int
) -> None:
    """The signal of the first switch-off is lost, and somebody repeats it later. Red before: any later signal of the
    workgroup cleared the doubt, so the loss was never logged."""
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert _withdraw(ops) == 0  # the first pass after a start
    lead(ops.desk, enabled=False)
    assert _withdraw(ops) == 1
    TICKS[0] += after
    assert _put(ops, False)[0] == 200
    assert _withdraw(ops) == 0
    assert _next_pass(ops) == 0
    assert [task in named for named in _lost_tasks(caplog)] == [True] * losses


@pytest.mark.parametrize("announced", ["never", "by a signal", "by a signal whose pass had to leave them"])
def test_a_pass_that_fails_on_a_later_page_judges_what_it_ended(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, announced: str
) -> None:
    """Two tasks in pages of one, and the read of the second page fails. Red on the old state: the pass raised before
    it judged, so the loss of the first task was never logged. The task of the page it did not read keeps its signal."""
    tasks = []
    for number in range(2):
        task, _session_id = ops.session()
        _pulled(ops, task, f"invented-org/invented-{number}")
        tasks.append(task)
    first, second = sorted(tasks)
    lead(ops.desk)
    assert _enrol(ops) == 2
    assert _withdraw(ops) == 0  # the first pass after a start
    if announced == "never":
        lead(ops.desk, enabled=False)
    else:
        assert _put(ops, False)[0] == 200
    if announced == "by a signal whose pass had to leave them":
        with transaction(ops.hub.pool) as holder:
            holder.execute("SELECT 1 FROM hub.task WHERE id = ANY(%s) FOR UPDATE", ([UUID(task) for task in tasks],))
            assert _withdraw(ops) == 0
    real = withdraw._switch_off
    with monkeypatch.context() as patched:

        def switched(*args: Any) -> bool:
            patched.setattr(withdraw, "_PAGE", "SELECT invented")
            return real(*args)

        patched.setattr(withdraw, "PAGE", 1)
        patched.setattr(withdraw, "_switch_off", switched)
        with pytest.raises(psycopg.errors.UndefinedColumn):
            _withdraw(ops)
    assert [_reason(ops, task)[0] for task in (first, second)] == ["off", "on"]
    assert _next_pass(ops) == 1
    lost = _lost_tasks(caplog)
    assert _next_pass(ops) == 0
    lost += _lost_tasks(caplog)
    if announced == "never":
        assert [(first in named, second in named) for named in lost] == [(True, False), (False, True)]
    else:
        assert lost == []


@pytest.mark.parametrize("signalled", [True, False])
def test_a_task_a_pass_had_to_leave_is_lost_only_without_a_signal(
    ops: Ops, caplog: pytest.LogCaptureFixture, *, signalled: bool
) -> None:
    """Another transaction holds the task in the pass that finds it: the next try has no signal of its own."""
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert _withdraw(ops) == 0  # the first pass after a start
    if signalled:
        assert _put(ops, False)[0] == 200
    else:
        lead(ops.desk, enabled=False)
    with transaction(ops.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (UUID(task),))
        assert _withdraw(ops) == 0
        assert _withdraw(ops) == 0  # a second try leaves it too
    assert _withdraw(ops) == 1
    assert _next_pass(ops) == 0
    assert len(_lost_tasks(caplog)) == (0 if signalled else 1)


def _second_workgroup(ops: Ops) -> UUID:
    other = new_id()
    ops.desk.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", other, ops.desk.org
    )
    return UUID(other)


@pytest.mark.parametrize("when", ["before the pass", "during the pass"])
def test_a_signal_of_another_workgroup_hides_no_loss(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, when: str
) -> None:
    """Red on the old state: one count of the signals held for the whole process, so the signal of the other workgroup
    counted for the task of this one, and the loss was never logged."""
    other, own = _second_workgroup(ops), UUID(ops.desk.wg)
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert _withdraw(ops) == 0  # the first pass after a start
    lead(ops.desk, enabled=False)  # without the route, so its own signal is lost
    if when == "before the pass":
        withdraw.signal(other)
        assert _withdraw(ops) == 1
        assert withdraw.STATE.signals == {}
    else:
        real = withdraw._switch_off

        def switched(*args: Any) -> bool:
            withdraw.signal(other)
            return real(*args)

        with monkeypatch.context() as patched:
            patched.setattr(withdraw, "_switch_off", switched)
            assert _withdraw(ops) == 1
        assert withdraw.STATE.signals == {other: 1}  # the next pass may still read what it followed
    assert _next_pass(ops) == 0
    [named] = _lost_tasks(caplog)
    assert task in named
    lead(ops.desk)
    assert _enrol(ops) == 1
    lead(ops.desk, enabled=False)
    withdraw.signal(own)
    withdraw.signal(other)
    assert _withdraw(ops) == 1
    assert _next_pass(ops) == 0
    assert _lost_tasks(caplog) == []  # its own signal announced it
    assert withdraw.STATE.signals == {}  # nothing stays of a workgroup whose signal a pass followed


def test_a_task_left_beside_a_signal_of_another_workgroup_is_still_a_loss(
    ops: Ops, caplog: pytest.LogCaptureFixture
) -> None:
    """Red on the old state: the other workgroup's signal excused the task for the passes after it too."""
    other = _second_workgroup(ops)
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert _withdraw(ops) == 0  # the first pass after a start
    lead(ops.desk, enabled=False)
    with transaction(ops.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (UUID(task),))
        withdraw.signal(other)
        assert _withdraw(ops) == 0
    assert withdraw.STATE.left == frozenset()
    assert _withdraw(ops) == 1
    assert _next_pass(ops) == 0
    assert len(_lost_tasks(caplog)) == 1


def test_the_switches_wake_the_jobs_that_follow_them(ops: Ops, woken: list[tuple[str, float]]) -> None:
    """Red on the old state: the setting off woke nothing, since nothing followed it."""
    assert _put(ops, True)[0] == 200
    assert woken == []
    assert _put(ops, False, actor=ops.scene.writer)[0] == 403
    assert woken == []  # refused: nothing changed
    assert _put(ops, False)[0] == 200
    assert _put(ops, False)[0] == 200  # whoever repeats the way back gets it at once
    assert woken == [(withdraw.JOB, 0.0)] * 2
    task, _session_id = _on(ops)
    _fresh(woken)
    _off(ops, task)
    assert woken == [STEP]
    assert noted.NOTED.take() == ([], [UUID(task)])
    _off(ops, task)
    assert len(woken) == 1  # off already
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/test", json={}).status_code == 200
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/test").status_code == 200
    assert len(woken) == 1  # another mode leads no pull request


# ------------------------------------------------------------------------------------------------- a held mode


def _switched(ops: Ops, task: str, method: str) -> Any:
    options: dict[str, Any] = {"json": {}} if method == "PUT" else {}
    return ops.scene.writer.browser.request(method, f"/v1/tasks/{task}/modes/coordinator", **options)


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_a_person_s_switch_of_a_held_mode_is_answered_and_keeps_no_lock(ops: Ops, method: str) -> None:
    """A decision holds the mode's row and takes the global audit lock at its end. Red on the old state: the route held
    the audit lock and waited for the row, a deadlock with that decision."""
    task, _session_id = _on(ops)
    with ThreadPoolExecutor(max_workers=1) as pool, transaction(ops.hub.pool) as holder:
        assert holder.execute(store.ROW, (UUID(task), store.MODE)).fetchone() is not None  # as `store.step`
        answer = pool.submit(_switched, ops, task, method).result(timeout=10)
        try_audit_lock(holder)  # free: the decision can write its audit rows
    assert (answer.status_code, answer.json()) == (503, {"error": "unavailable"})
    assert answer.headers["retry-after"] == "1"
    assert _modes(ops, task) == [("coordinator", "on", "web")]
    assert _switched(ops, task, method).status_code == 200


def test_a_person_s_switch_waits_out_a_decision_that_ends(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    task, _session_id = _on(ops)
    tried, real = Event(), modes.switch_off

    def switch_off(*args: Any, **options: Any) -> bool:
        try:
            return real(*args, **options)
        except psycopg.errors.LockNotAvailable:
            tried.set()
            raise

    monkeypatch.setattr(modes, "switch_off", switch_off)
    monkeypatch.setattr(mode_routes, "HELD_SECONDS", 10.0)  # the test's machine may be slow; the bound is no part of it
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction(ops.hub.pool) as holder:
            assert holder.execute(store.ROW, (UUID(task), store.MODE)).fetchone() is not None
            answer = pool.submit(_switched, ops, task, "DELETE")
            assert tried.wait(10)
        assert answer.result(timeout=15).status_code == 200
    assert _reason(ops, task)[0] == "off"


def test_a_step_holds_the_row_of_a_mode_only_while_it_is_on(ops: Ops) -> None:
    """Red on the old state: the step locked the row of a mode that is off, and the person's switch found it held."""
    task, _session_id = _on(ops)
    held = (UUID(task), store.MODE)
    with transaction(ops.hub.pool) as connection:
        assert connection.execute(jobs._FREE, held).fetchone() is not None
    _off(ops, task)
    with transaction(ops.hub.pool) as connection:
        assert connection.execute(jobs._FREE, held).fetchone() is None
        _mode_on(ops, task)


# ------------------------------------------------------------------------------------------------- the jobs


@WAYS
def test_an_undelivered_job_vanishes(ops: Ops, way: str) -> None:
    task, session, _repo, now = _driven(ops)
    [job] = _jobs(ops)
    _leave(ops, task, way)
    assert _jobs(ops) == []
    assert _post(ops, job["id"], session).status_code == 404  # handed in this very moment: the device lets it be
    kept = _driver(ops, task)
    _sweep(ops, now + timedelta(hours=3))
    assert _driver(ops, task) == kept  # kept with the row (E-66), decided by nobody
    assert _jobs(ops) == []


@WAYS
def test_a_delivered_job_ends_without_a_second_review_or_a_merge(ops: Ops, way: str) -> None:
    """The review a job ordered ends clean after the hub stopped leading: no Review 2, no closing, no write follows."""
    task, session, repo, now = _driven(ops)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _leave(ops, task, way)
    _turn(ops, session)
    _review(ops, repo, 1, "no_defect", comment=None, at=now + SECOND, record=(task, session))
    kept, audited = _driver(ops, task), len(audit_rows(ops.desk, "task.mode_driver"))
    for hours in (0, 1, 3):
        _sweep(ops, now + timedelta(hours=hours, minutes=1))
    assert _driver(ops, task) == kept
    assert len(audit_rows(ops.desk, "task.mode_driver")) == audited
    assert _jobs(ops) == []


def test_a_review_that_still_runs_is_not_ordered_again_when_the_setting_is_back_on(ops: Ops) -> None:
    """The setting off and on while the helper of the delivered Review 1 works. Red on the old state: the enrolment
    cleared the driver state, so the machine ordered a second Review 1, counted the rounds from zero and forgot that
    the head's conflict had its job."""
    task, session, _repo, now = _driven(ops)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    _helper(ops, session, now + SECOND)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = driver_state || %s WHERE task_id = %s",
        Jsonb({"rounds": 3, "conflict_given": True}),
        task,
    )
    kept = _driver(ops, task)
    _leave(ops, task, "setting")
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert _driver(ops, task) == kept
    for minutes in (1, 2 * int(machine.REVIEW_IDLE.total_seconds() // 60)):
        _sweep(ops, now + timedelta(minutes=minutes))
    state = _state(ops, task)
    assert state.order is not None
    assert (str(state.order.id), state.rounds) == (job["id"], 3)
    assert _jobs(ops) == []
    assert _ordered(ops) == 1


def test_a_job_no_session_got_is_ordered_anew_when_the_setting_is_back_on(ops: Ops) -> None:
    task, session, _repo, now = _driven(ops)
    [before] = _jobs(ops)
    _leave(ops, task, "setting")
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert _jobs(ops) == []  # the job from before is never listed again
    _sweep(ops, now + timedelta(minutes=1))
    [after] = _jobs(ops)
    assert after["id"] != before["id"]
    assert _post(ops, before["id"], session).status_code == 404


def test_a_person_s_switch_off_and_on_starts_the_machine_over(ops: Ops) -> None:
    task, _session_id, _repo, _at = _driven(ops)
    _off(ops, task)
    _mode_on(ops, task)
    assert not _driver(ops, task)


# ------------------------------------------------------------------------------------------------- a conflict job


MINUTE = timedelta(minutes=1)
OUT = pytest.mark.parametrize("way", ["setting", "person", "closed"])
"""How the task leaves the machine."""
ANSWER = {"setting": ["ordered"], "person": ["ordered"], "closed": ["blocked"]}
"""What auto-fix makes of the conflict once nothing holds it back: a closed task is no responsible one (`no_task`)."""


def _created(ops: Ops, task: str, repo: str) -> None:
    """The task opened the pull request, so auto-fix counts it as the responsible one."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'created', 'operation', now())",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        task,
        str(uuid7()),
    )
    _set(ops, repo, mergeable="conflict", mergeable_base_sha="b" * 40)


def _auto_fix(ops: Ops, at: datetime) -> list[str]:
    """One pass of auto-fix at `at`; the states of all orders it ever made."""
    autofix_jobs.sweep(_context(ops, at))
    return [row[0] for row in ops.desk.rows("SELECT state FROM hub.pr_fix ORDER BY ordered_at, id")]


def _conflict(ops: Ops, *, delivered: bool = True) -> tuple[str, str, str, datetime]:
    """A task the hub enrolled whose pull request got its conflict job: task, session, repository and the time."""
    lead(ops.desk)
    task, session = ops.session()
    repo = _pull(ops, task)
    _created(ops, task, repo)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.leads) == ("conflict", True)
    if delivered:
        assert _post(ops, str(order.id), session).status_code == 200
    assert _auto_fix(ops, now) == []
    return task, session, repo, now


def _out_of(ops: Ops, task: str, way: str) -> None:
    if way == "closed":
        _close(ops, task)
    else:
        _leave(ops, task, way)


def _job_turn(ops: Ops, session: str, began: datetime, ended: datetime | None = None) -> None:
    """The session began a turn with a platform prompt, as with a job, and ended it at `ended` if given."""
    _session(ops, session, "working")
    ops.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at) SELECT %s,"
        " COALESCE(max(seq), 0) + 1, 'working', %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
        session,
        PLATFORM_TURN,
        began,
        began,
        session,
    )
    if ended is not None:
        _ended(ops, session, "idle", ended)


@OUT
def test_auto_fix_orders_nothing_beside_the_session_that_fixes_the_conflict(ops: Ops, way: str) -> None:
    """The end of the turn without a new head gives the conflict to auto-fix. Red on the old state: auto-fix ordered a
    second fix of the same conflict at the same head as soon as the mode was off or the task closed."""
    task, session, _repo, now = _conflict(ops)
    _out_of(ops, task, way)
    _job_turn(ops, session, now + SECOND)
    for minutes in (1, 30, 300):
        assert _auto_fix(ops, now + minutes * MINUTE) == []
    _ended(ops, session, "idle", now + 301 * MINUTE)
    assert _auto_fix(ops, now + 302 * MINUTE) == ANSWER[way]


@OUT
def test_an_undelivered_conflict_job_holds_auto_fix_back_for_nothing(ops: Ops, way: str) -> None:
    task, _session_id, _repo, now = _conflict(ops, delivered=False)
    _out_of(ops, task, way)
    assert _jobs(ops) == []
    assert _auto_fix(ops, now + MINUTE) == ANSWER[way]


@pytest.mark.parametrize("end", ["stopped", "failed"])
def test_a_conflict_job_ends_with_its_session(ops: Ops, end: str) -> None:
    task, session, _repo, now = _conflict(ops)
    _leave(ops, task, "person")
    _job_turn(ops, session, now + SECOND)
    assert _auto_fix(ops, now + MINUTE) == []
    _ended(ops, session, end, now + MINUTE)
    assert _auto_fix(ops, now + 2 * MINUTE) == ["ordered"]


def test_a_conflict_job_holds_only_its_own_head(ops: Ops) -> None:
    task, session, repo, now = _conflict(ops)
    _leave(ops, task, "setting")
    _job_turn(ops, session, now + SECOND)
    assert _auto_fix(ops, now + MINUTE) == []
    _set(ops, repo, head_sha=NEXT_HEAD)
    assert _auto_fix(ops, now + MINUTE) == ["ordered"]


@pytest.mark.parametrize(
    ("state", "rested", "bound"),
    [
        ("working", 0, machine.CHECKS_WAIT),  # a turn whose end never came
        ("idle", 0, machine.REVIEW_IDLE),  # the hub saw no turn of the job
        ("suspended", 0, machine.REVIEW_IDLE),
        ("idle", 1, 2 * machine.REVIEW_IDLE),  # a job the machine had given again
    ],
)
def test_a_conflict_job_never_holds_auto_fix_for_good(ops: Ops, state: str, rested: int, bound: timedelta) -> None:
    task, session, _repo, now = _conflict(ops)
    _leave(ops, task, "setting")
    _session(ops, session, state)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,rested}', %s) WHERE task_id = %s",
        Jsonb(rested),
        task,
    )
    assert _auto_fix(ops, now + bound - SECOND) == []
    assert _auto_fix(ops, now + bound) == ["ordered"]


@pytest.mark.parametrize("work", ["subagent", "operation", "wait"])
def test_a_conflict_job_lasts_while_its_work_goes_on(ops: Ops, work: str) -> None:
    """The job's turn ended, but a subagent or an operation works for it, or the session waits for a known time."""
    task, session, _repo, now = _conflict(ops)
    _leave(ops, task, "person")
    _job_turn(ops, session, now + SECOND, now + 2 * SECOND)
    later, released = now + 20 * MINUTE, now + 21 * MINUTE
    if work == "subagent":
        helper = _helper(ops, session, now + SECOND)
    elif work == "operation":
        operation = str(uuid7())
        ops.desk.execute(
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            " created_at) SELECT %s, s.org_id, s.wg_id, s.task_id, s.id, %s, s.owner_id, 'github.push', 'executing', %s"
            " FROM hub.session s WHERE s.id = %s",
            operation,
            ops.device.id,
            now + SECOND,
            session,
        )
    else:
        ops.desk.execute("UPDATE hub.session SET wait_until = %s WHERE id = %s", later + SECOND, session)
    assert _auto_fix(ops, later) == []
    if work == "subagent":
        _session(ops, helper, "idle")
    elif work == "operation":
        ops.desk.execute(
            "UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE id = %s", later, operation
        )
        assert _auto_fix(ops, released) == []  # the hub may not have read the head it pushed yet
        released = later + machine.REVIEW_IDLE
    assert _auto_fix(ops, released) == ["ordered"]


def test_a_turn_from_before_the_conflict_job_is_not_its_end(ops: Ops) -> None:
    """Another platform prompt's turn ended seconds before the machine gave the job."""
    task, session, _repo, now = _conflict(ops)
    _job_turn(ops, session, now - 30 * SECOND, now - 10 * SECOND)
    _leave(ops, task, "person")
    assert _auto_fix(ops, now + MINUTE) == []


def test_a_conflict_job_kept_beside_the_newest_pull_request_counts_too(ops: Ops) -> None:
    task, session, _repo, now = _conflict(ops)
    _leave(ops, task, "person")
    kept = _driver(ops, task)
    newest = {**kept, "number": NUMBER + 1, "head": NEXT_HEAD, "order": None}
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s",
        Jsonb({**newest, store.OTHERS: {store.key_of(REPO, NUMBER): kept}}),
        task,
    )
    _job_turn(ops, session, now + SECOND)
    assert _auto_fix(ops, now + MINUTE) == []
    _ended(ops, session, "idle", now + MINUTE)
    assert _auto_fix(ops, now + 2 * MINUTE) == ["ordered"]


def test_a_conflict_job_counts_beside_another_driving_task(ops: Ops, shared: tuple[str, str, str]) -> None:
    """The task with the job left the mode, and the other task in the mode drives the pull request in a workgroup whose
    setting is off: its conflicts are auto-fix's, but not this one yet."""
    _other, driving, repo = shared
    _created(ops, driving, repo)
    _set(ops, repo, responsible_task=driving)
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], job["session_id"]).status_code == 200
    _off(ops, driving)
    lead(ops.desk, enabled=False)
    _job_turn(ops, job["session_id"], now + SECOND)
    assert _auto_fix(ops, now + MINUTE) == []
    _ended(ops, job["session_id"], "idle", now + MINUTE)
    assert _auto_fix(ops, now + 2 * MINUTE) == ["ordered"]


# ------------------------------------------------------------------------------------------------- the rows and figures


def _hub_ends(ops: Ops, task: str, reason: str) -> None:
    with transaction(ops.hub.pool) as connection:
        row = lock_task(connection, UUID(task))
        assert row is not None
        assert modes.switch_off(connection, row, store.MODE, actor=HUB, now=_now(ops), reason=reason)


def _ends(ops: Ops) -> list[tuple[str, dict[str, Any]]]:
    """The rows without a job or a reason that name a head: those of the mode's end."""
    rows = [(row[0], row[3]) for row in audit_rows(ops.desk, "task.mode_driver")]
    return [(actor, detail) for actor, detail in rows if "head" in detail and not {"job", "reason"} & detail.keys()]


def _figures(ops: Ops, task: str, hours: int) -> dict[str, Any]:
    """The figures of the task from yesterday until `hours` from now, its pull requests opened at the hub's time: the
    scene writes them with the time of the database, which is later than the whole period."""
    now = _now(ops)
    ops.desk.execute(
        "UPDATE hub.core_pull p SET created_at = %s FROM hub.core_pull_task ct"
        " WHERE ct.repo_id = p.repo_id AND ct.number = p.number AND ct.task_id = %s",
        now,
        task,
    )
    period = figurestore.Period(UUID(ops.desk.wg), now - timedelta(days=1), now + timedelta(hours=hours))
    found: dict[str, Any] = figurestore.compute(ops.hub.pool, period, [UUID(task)])["all"]["figures"]
    return found


def _counts(figures: dict[str, Any], *names: str) -> tuple[int | None, ...]:
    return tuple(figures[name]["count"] for name in names)


@pytest.mark.parametrize("reason", [*modes.ENDED_BY_HUB, modes.PERSON, modes.SESSION])
def test_the_end_of_the_mode_is_one_row_of_each_kept_pull_request(ops: Ops, reason: str) -> None:
    """The task's newest one without its number, as in every row of it, and the end itself behind them. Red on the old
    state: no such row after a person's or a session's switch-off."""
    lead(ops.desk)
    task, session = ops.session()
    repo = _pull(ops, task)
    _another(ops, task, repo, NUMBER + 1, NEXT_HEAD)
    _session(ops, session, "idle")
    _sweep(ops, _now(ops))
    _hub_ends(ops, task, reason)
    row: dict[str, Any] = {"mode": store.MODE, "step": machine.OBSERVE}
    assert _ends(ops) == [("hub", {**row, "head": NEXT_HEAD}), ("hub", {**row, "head": HEAD, "number": NUMBER})]
    last = ops.desk.rows("SELECT action, detail ->> 'reason' FROM hub.audit ORDER BY seq DESC LIMIT 1")
    assert last == [("task.mode_off", reason)]


def test_the_end_of_another_mode_names_no_pull_request(ops: Ops) -> None:
    task, _session_id, _repo, _at = _driven(ops)
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/test", json={}).status_code == 200
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/test").status_code == 200
    assert _ends(ops) == []


def test_a_state_that_cannot_be_read_stops_no_end(ops: Ops) -> None:
    task, _session_id, _repo, _at = _driven(ops)
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = driver_state - 'since' WHERE task_id = %s", task)
    _leave(ops, task, "setting")
    assert _ends(ops) == []
    assert _reason(ops, task)[:3] == ("off", "hub", "hub_leads_off")


@pytest.mark.parametrize("reason", [modes.HUB_LEADS_OFF, modes.PERSON, modes.SESSION])
@pytest.mark.parametrize("others", ["no object", ["a", "list"], 7, {"a": "no state"}, {"b": None}])
def test_malformed_others_stop_no_end_and_hide_no_other_row(ops: Ops, others: object, reason: str) -> None:
    """Red before: `others` of another form than an object raised while the rows of the end were made, so the whole
    switch-off was undone. The state that can be read has its row, and the end of the mode its own."""
    task, _session_id, _repo, _at = _driven(ops)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{others}', %s) WHERE task_id = %s",
        Jsonb(others),
        task,
    )
    _hub_ends(ops, task, reason)
    assert _ends(ops) == [("hub", {"mode": store.MODE, "step": machine.OBSERVE, "head": HEAD})]
    last = ops.desk.rows("SELECT action, detail ->> 'reason' FROM hub.audit ORDER BY seq DESC LIMIT 1")
    assert last == [("task.mode_off", reason)]


@pytest.mark.parametrize("reason", [modes.PERSON, modes.SESSION])
@pytest.mark.parametrize(
    "fields",
    [{"head": ["x"]}, {"head": "no\u00b7sha"}, {"number": 2**53}],
    ids=["a list", "no SHA", "a number above the audit's bound"],
)
def test_a_pull_request_no_row_can_name_stops_no_end(ops: Ops, fields: dict[str, Any], reason: str) -> None:
    """Red before: the audit refused the row of a kept head or number of another form, which undid the switch-off."""
    task, _session_id, _repo, _at = _driven(ops)
    broken = {**_driver(ops, task), **fields}
    others = Jsonb({store.OTHERS: {store.key_of(REPO, NUMBER + 1): broken}})
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = driver_state || %s WHERE task_id = %s", others, task)
    _hub_ends(ops, task, reason)
    assert _ends(ops) == [("hub", {"mode": store.MODE, "step": machine.OBSERVE, "head": HEAD})]
    last = ops.desk.rows("SELECT action, detail ->> 'reason' FROM hub.audit ORDER BY seq DESC LIMIT 1")
    assert last == [("task.mode_off", reason)]


@WAYS
def test_a_withdrawn_job_is_not_lost_and_a_standstill_after_the_end_counts(ops: Ops, way: str) -> None:
    """Red on the old state: the job counted as lost, and its row named the standstill, so no wait was counted."""
    task, _session_id, _repo, _at = _driven(ops)
    ops.hub.clock.advance(1)  # the end follows the job, never in the same instant
    _leave(ops, task, way)
    found = _figures(ops, task, 3)
    assert _counts(found, "lost", "doubled", "repeated", "waits") == (0, 0, 0, 1)
    assert found["waits"]["max"] > timedelta(hours=2).total_seconds()


def test_the_job_given_anew_after_off_and_on_is_repeated_and_not_doubled(ops: Ops) -> None:
    """Red on the old state: the same job twice in a row counted as doubled."""
    task, _session_id, _repo, _at = _driven(ops)
    _leave(ops, task, "setting")
    lead(ops.desk)
    assert _enrol(ops) == 1
    _sweep(ops, _now(ops) + timedelta(minutes=1))
    assert _ordered(ops) == 2
    assert _counts(_figures(ops, task, 1), "lost", "doubled", "repeated", "waits") == (0, 0, 1, 0)


def test_a_reason_that_still_stands_is_named_again_after_off_and_on(ops: Ops) -> None:
    """The delivered review goes on, and no decision writes its unchanged reason again: without the row of the start the
    whole time after it would count as a wait nobody named."""
    task, session, _repo, _at = _driven(ops)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    reason = Jsonb({"wait_reason": machine.REVIEW_RUNNING})
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = driver_state || %s WHERE task_id = %s", reason, task)
    ops.hub.clock.advance(1)  # the end follows the job, never in the same instant
    _leave(ops, task, "setting")
    lead(ops.desk)
    assert _enrol(ops) == 1
    last = audit_rows(ops.desk, "task.mode_driver")[-1]
    assert (last[0], last[3]) == (
        "hub",
        {"mode": store.MODE, "step": machine.REVIEW_1, "reason": machine.REVIEW_RUNNING},
    )
    assert _counts(_figures(ops, task, 3), "lost", "doubled", "repeated", "waits") == (0, 0, 0, 0)


@pytest.mark.parametrize("change", [{"state": "merged"}, {"state": "closed"}, {"head_sha": NEXT_HEAD}, {}])
def test_only_a_wait_that_still_stands_is_named_again(ops: Ops, change: dict[str, str]) -> None:
    """The pull request ended or got a new head while the mode was off. Red on the old state: the reason of the old
    head was written once more, so a wait of the new one looked named."""
    task, session, repo, _at = _driven(ops)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200  # a job no session got would be withdrawn with its reason
    reason = Jsonb({"wait_reason": machine.REVIEW_RUNNING})
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = driver_state || %s WHERE task_id = %s", reason, task)
    _hub_ends(ops, task, modes.CHOOSER_LEFT)
    if change:
        _set(ops, repo, **change)
    before = len(audit_rows(ops.desk, "task.mode_driver"))
    _mode_on(ops, task)
    added = [row[3].get("reason") for row in audit_rows(ops.desk, "task.mode_driver")[before:]]
    assert added == ([] if change else [machine.REVIEW_RUNNING])


# ------------------------------------------------------------------------------------------------- the guard


@WAYS
@pytest.mark.parametrize("supervised", [False, True])
def test_the_session_learns_at_once_that_it_leads_again(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, way: str, *, supervised: bool
) -> None:
    """Red on the old state: after the setting went off the guard never took the pull request, and after a person's
    switch-off its first notice came ten minutes later and said nothing of the mode - none at all for a head the
    supervision had woken a session for."""
    monkeypatch.setattr(guard, "supervised", lambda *_args: supervised)
    task, session, _repo, _at = _driven(ops)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    now = _now(ops) + 3 * SECOND
    assert _guard(ops, now) == {"left": 1}  # the hub leads
    _leave(ops, task, way)
    at = _now(ops) + 3 * SECOND
    _session(ops, session, "working")
    assert _guard(ops, at) == {"left": 1}  # a turn that runs is never broken into
    _session(ops, session, "idle")
    assert _guard(ops, at) == {"notice": 1}
    [notice] = _notices(ops)
    assert notice["session_id"] == session
    assert notice["text"] == pull_notice.text("notice", REPO, NUMBER, HEAD, recorded=True, left=True)
    assert pull_notice.LEFT_BY_HUB in notice["text"]
    assert _guard(ops, at + SECOND) == {"left": 1}  # once per switch-off; from now on the guard's own times
    assert _guard(ops, at + LATER) == {"told": 1}


def _told(ops: Ops, session: str) -> None:
    """Exactly one notice waits, for `session`, and it says that the hub leads the pull request no more."""
    [notice] = _notices(ops)
    assert notice["session_id"] == session
    assert pull_notice.LEFT_BY_HUB in notice["text"]


@WAYS
def test_a_session_at_work_learns_it_with_the_end_of_its_turn(
    ops: Ops, woken: list[tuple[str, float]], published: MemoryPublisher, way: str
) -> None:
    """Through the signals alone, without a pass of the guard. Red on the old state: only the switch-off woke the guard,
    which left the session at work, and the end of the turn woke nobody, so the word came up to a minute later."""
    task, session, _repo, _at = _driven(ops)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _session(ops, session, "working")
    _fresh(woken)
    _leave(ops, task, way)
    assert STEP in woken
    _pass(ops)
    assert _notices(ops) == []  # a turn that runs is never broken into
    assert jobs._waiting == {}
    _fresh(woken)
    published.clear()
    ops.desk.transition(session, "idle")  # the hub's own transition: it signals `session.rested`
    assert woken == [STEP]
    _pass(ops)
    _told(ops, session)
    assert _hinted(published) == [ops.device.id]
    noted.note_task(UUID(task))
    _pass(ops)
    assert len(_notices(ops)) == 1  # once per switch-off


def test_a_busy_audit_lock_costs_the_word_one_more_try(ops: Ops) -> None:
    """Every writer of an audit row holds the global audit lock until its commit, and the guard only tries it."""
    task, session, _repo, _at = _driven(ops)
    _off(ops, task)
    with transaction(ops.hub.pool) as holder:
        wait_audit_lock(holder)
        _pass(ops)
        assert _notices(ops) == []
        assert set(jobs._waiting) == {UUID(task)}
    jobs._waiting[UUID(task)] = 0.0  # its time has come
    _pass(ops)
    _told(ops, session)
    assert jobs._waiting == {}


def test_a_task_the_hub_never_led_waits_as_before(ops: Ops) -> None:
    """The mode on and off before the machine saw the pull request: nothing was left, so the ten minutes hold."""
    task, session = _on(ops)
    _pull(ops, task)
    _off(ops, task)
    now = _now(ops)
    _ended(ops, session, "idle", now)
    assert _guard(ops, now + SECOND) == {"left": 1}
    assert _guard(ops, now + LATER) == {"notice": 1}


def test_a_kept_older_pull_request_is_told_too(ops: Ops) -> None:
    """The machine keeps every open pull request of the task but the newest among the others of its state."""
    lead(ops.desk)
    task, session = ops.session()
    repo = _pull(ops, task)
    _another(ops, task, repo, NUMBER + 1, NEXT_HEAD)
    _session(ops, session, "idle")
    _sweep(ops, _now(ops))
    assert set(_driver(ops, task)[store.OTHERS]) == {store.key_of(REPO, NUMBER)}
    _leave(ops, task, "setting")
    assert _guard(ops, _now(ops) + SECOND) == {"notice": 2}


def test_an_open_pull_request_of_a_closed_task_in_the_mode_gets_a_session(ops: Ops) -> None:
    """Red on the old state: the mode's row of the closed task stayed on, so the guard left its pull request to a hub
    that drives none of a closed task."""
    task, session, _repo, _at = _driven(ops)
    now = _now(ops)
    _ended(ops, session, "stopped", now)
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert _guard(ops, now + LATER) == {"start": 1}
    assert ops.desk.rows("SELECT state <> 'closed' FROM hub.task WHERE id = %s", task) == [(True,)]
    assert _modes(ops, task) == [("coordinator", "on", "hub")]  # open again, so the hub leads it again
    assert _guard(ops, now + LATER) == {"left": 1}


def test_an_ended_session_of_a_left_pull_request_is_replaced_without_the_hour(ops: Ops) -> None:
    """The guard started a session for the head, the hub then led it, and stopped: the next start does not wait until
    the one before is an hour old. Red on the old state: `told`."""
    task, session = ops.session()
    _pull(ops, task)
    now = _now(ops)
    _ended(ops, session, "stopped", now - LATER)
    assert _guard(ops, now) == {"start": 1}
    started = _main_sessions(ops, task)[-1][0]
    lead(ops.desk)
    _sweep(ops, now)
    assert _modes(ops, task) == [("coordinator", "on", "hub")]
    _ended(ops, started, "stopped", _now(ops))
    ops.hub.clock.advance(1)  # the mode ends after the start the guard ordered, never in the same instant
    _leave(ops, task, "setting")
    at = _now(ops) + LATER
    assert _guard(ops, at) == {"gave_up": 1}
    assert _guard(ops, at) == {"start": 1}
    _ended(ops, _main_sessions(ops, task)[-1][0], "stopped", at)
    assert "start" not in _guard(ops, at + LATER)  # once per switch-off


# ------------------------------------------------------------------------------------------------- a new driving task


@pytest.fixture
def shared(ops: Ops) -> tuple[str, str, str]:
    """Two tasks in the mode with the same pull request, in a workgroup the hub leads: the tasks and the repository."""
    lead(ops.desk)
    return _shared(ops)


def _hand_over(ops: Ops, how: str, *, driving: str, taking: str, repo: str) -> None:
    if how == "responsible":
        _set(ops, repo, responsible_task=taking)
    elif how == "off":
        _off(ops, driving)
    else:
        ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", driving)


@pytest.mark.parametrize("how", ["responsible", "off", "closed"])
@pytest.mark.parametrize("first", [True, False], ids=["the older task drives", "the newer task drives"])
def test_the_new_driving_task_orders_no_second_review_of_the_head(
    ops: Ops, shared: tuple[str, str, str], how: str, *, first: bool
) -> None:
    """Whichever of the two the sweep takes first. Red on the old state: the new task started from an empty state and
    ordered a second Review 1 of the same head."""
    older, newer, repo = shared
    driving, taking = (older, newer) if first else (newer, older)
    _set(ops, repo, responsible_task=driving)
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], job["session_id"]).status_code == 200
    _turn(ops, job["session_id"])
    given = _state(ops, driving).order
    _hand_over(ops, how, driving=driving, taking=taking, repo=repo)
    for minutes in (0, 1):
        _sweep(ops, now + timedelta(minutes=minutes))
    taken = _state(ops, taking)
    assert given is not None
    assert (taken.step, taken.order, taken.head) == ("review_1", given, HEAD)
    assert _jobs(ops) == []
    assert _ordered(ops) == 1
    if how == "responsible":
        left = _driver(ops, driving)
        assert (left["step"], left.get(store.OTHERS)) == ("start", None)  # dropped once the new task holds it


def test_a_job_no_session_got_is_ordered_for_the_new_task(ops: Ops, shared: tuple[str, str, str]) -> None:
    older, newer, repo = shared
    _set(ops, repo, responsible_task=older)
    now = _now(ops)
    _sweep(ops, now)
    [before] = _jobs(ops)
    _set(ops, repo, responsible_task=newer)
    _sweep(ops, now + timedelta(minutes=1))
    [after] = _jobs(ops)
    assert after["id"] != before["id"]
    assert after["session_id"] != before["session_id"]
    assert _post(ops, before["id"], before["session_id"]).status_code == 404


def test_the_state_of_another_head_is_not_taken_over(ops: Ops, shared: tuple[str, str, str]) -> None:
    older, newer, repo = shared
    _set(ops, repo, responsible_task=older)
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], job["session_id"]).status_code == 200
    _turn(ops, job["session_id"])
    _set(ops, repo, responsible_task=newer, head_sha=NEXT_HEAD)
    _sweep(ops, now + timedelta(minutes=1))
    order = _state(ops, newer).order
    assert order is not None
    assert (order.kind, order.head, str(order.id) != job["id"]) == ("review_1", NEXT_HEAD, True)
    assert _driver(ops, older).get(store.OTHERS) is None  # nobody waits for the state of an old head


def test_a_pull_request_beside_the_task_s_newest_is_taken_over_too(ops: Ops, shared: tuple[str, str, str]) -> None:
    """The new task keeps it among the others of its state."""
    older, newer, repo = shared
    _set(ops, repo, responsible_task=older)
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], job["session_id"]).status_code == 200
    _turn(ops, job["session_id"])
    _another(ops, newer, repo, NUMBER + 1, NEXT_HEAD)
    _set_one(ops, repo, NUMBER, newer)
    for minutes in (1, 2):
        _sweep(ops, now + timedelta(minutes=minutes))
    state = _driver(ops, newer)
    assert state["number"] == NUMBER + 1
    assert state[store.OTHERS][store.key_of(REPO, NUMBER)]["order"]["id"] == job["id"]


def test_a_state_to_take_over_that_cannot_be_read_stops_no_other_pull_request(
    ops: Ops, shared: tuple[str, str, str]
) -> None:
    """The takeover belongs to its own pull request (`failing`): the new task's other one gets its job, both tasks keep
    what they hold, and after `failing.UNREAD_WAIT` the new task waits for the review that may be running."""
    older, newer, repo = shared
    now, _job = _first_review(ops, older, repo)
    broken = {name: value for name, value in _driver(ops, older).items() if name != "since"}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(broken), older)
    _another(ops, newer, repo, NUMBER + 1, NEXT_HEAD)
    _set_one(ops, repo, NUMBER, newer)
    failed, key = now + timedelta(minutes=1), store.key_of(REPO, NUMBER)
    _sweep(ops, failed)
    state = _driver(ops, newer)
    assert (state["number"], state["order"]["kind"], state.get(store.OTHERS)) == (NUMBER + 1, "review_1", None)
    assert {name: entry["error"] for name, entry in state[failing.FAILED].items()} == {key: "KeyError"}
    assert _driver(ops, older)[store.OTHERS] == {key: broken}
    given_up = failed + failing.UNREAD_WAIT + SECOND
    _sweep(ops, given_up)
    taken = machine.State.of(_driver(ops, newer)[store.OTHERS][key])
    assert (taken.step, taken.order, taken.head, taken.tries) == ("review_1", None, HEAD, 1)
    _sweep(ops, given_up + SECOND)
    assert _driver(ops, older).get(store.OTHERS) is None  # dropped once the new task holds it


def test_a_state_to_take_over_that_was_given_up_stays_given_up(
    ops: Ops, shared: tuple[str, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its wait is over, and the pass that would go on without it fails in another way. Red on the old state: that
    failure dropped since when the state cannot be read, so the new task waited the whole time once more."""
    older, newer, repo = shared
    now, _job = _first_review(ops, older, repo)
    broken = {name: value for name, value in _driver(ops, older).items() if name != "since"}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(broken), older)
    _set(ops, repo, responsible_task=newer)
    failed, key, real = now + timedelta(minutes=1), store.key_of(REPO, NUMBER), store._facts_of
    _sweep(ops, failed)
    since = _driver(ops, newer)[failing.FAILED][key][failing.UNREAD_SINCE]

    def fails(connection: Any, task_id: Any, *args: Any, **values: Any) -> Any:
        if str(task_id) == newer:
            raise RuntimeError("an invented failure")
        return real(connection, task_id, *args, **values)

    given_up = failed + failing.UNREAD_WAIT + SECOND
    with monkeypatch.context() as patched:
        patched.setattr(store, "_facts_of", fails)
        _sweep(ops, given_up)
    entry = _driver(ops, newer)[failing.FAILED][key]
    assert (entry["error"], entry.get(failing.UNREAD_SINCE)) == ("RuntimeError", since)
    _sweep(ops, given_up + SECOND)
    taken = _state(ops, newer)
    assert (taken.step, taken.order, taken.head) == ("review_1", None, HEAD)


def test_a_parked_state_nobody_took_over_is_gone_on_from(
    ops: Ops, shared: tuple[str, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One task parks the pull request, the takeover of the other one fails, and that one leaves the mode. Red on the
    old state: the first task's own state named no pull request then, so the parked one was ignored and the review of
    the same head ordered a second time."""
    parking, taking, repo = shared
    now, job = _first_review(ops, parking, repo)
    given, real, key = _state(ops, parking).order, store._facts_of, store.key_of(REPO, NUMBER)

    def broken(connection: Any, task_id: Any, *args: Any, **values: Any) -> Any:
        if str(task_id) == taking:
            raise RuntimeError("an invented failure")
        return real(connection, task_id, *args, **values)

    _set(ops, repo, responsible_task=taking)
    with monkeypatch.context() as patched:
        patched.setattr(store, "_facts_of", broken)
        _sweep(ops, now + timedelta(minutes=1))
    parked = _driver(ops, parking)
    assert (parked["step"], parked[store.OTHERS][key]["order"]["id"]) == ("start", job["id"])
    _off(ops, taking)
    for minutes in (2, 3):
        _sweep(ops, now + timedelta(minutes=minutes))
    state = _state(ops, parking)
    assert given is not None
    assert (state.step, state.order, state.head) == ("review_1", given, HEAD)
    assert _driver(ops, parking).get(store.OTHERS) is None
    assert _jobs(ops) == []
    assert _ordered(ops) == 1


def _first_review(ops: Ops, driving: str, repo: str) -> tuple[datetime, dict[str, Any]]:
    """The machine drives the pull request for `driving`, whose session got Review 1: the pass's time and the job."""
    _set(ops, repo, responsible_task=driving)
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], job["session_id"]).status_code == 200
    _turn(ops, job["session_id"])
    return now, job


def _reopened(ops: Ops, task: str, repo: str) -> None:
    ops.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", task)
    _set(ops, repo, responsible_task=task)


@pytest.mark.parametrize("first", [True, False], ids=["the older task reopened", "the newer task reopened"])
def test_a_reopened_task_goes_on_from_the_newest_state(ops: Ops, shared: tuple[str, str, str], *, first: bool) -> None:
    """The other task drove the head to Review 2 while this one was closed. Red on the old state: the reopened task went
    on from its own old state and ordered a second Review 2 of the same head."""
    older, newer, repo = shared
    driving, taking = (older, newer) if first else (newer, older)
    now, _job = _first_review(ops, driving, repo)
    _hand_over(ops, "closed", driving=driving, taking=taking, repo=repo)
    later = now + timedelta(minutes=1)
    [(session,)] = ops.desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s", taking)
    _review(ops, repo, 1, "no_defect", comment=None, at=now + SECOND, record=(taking, session))
    _checks(ops, repo, "success", built=later)
    _sweep(ops, later)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    given = _state(ops, taking).order
    assert given is not None
    assert (given.kind, str(given.id)) == ("review_2", job["id"])
    _reopened(ops, driving, repo)
    for seconds in (1, 2):
        _sweep(ops, later + seconds * SECOND)
    assert _state(ops, driving).order == given
    assert _state(ops, taking).order is None
    assert _jobs(ops) == []
    assert (_ordered(ops), _ordered(ops, "review_2")) == (1, 1)


@pytest.mark.parametrize("how", ["off", "setting", "closed"])
def test_the_guard_leaves_a_pull_request_the_hub_drives_for_another_task(
    ops: Ops, shared: tuple[str, str, str], how: str
) -> None:
    """The responsible task left the mode or is closed, and the hub drives its pull request for the other one. Red on
    the old state: the guard told the first task that it leads the pull request itself, or opened it again, beside the
    jobs of the hub. Once the other task leaves the mode too, the guard answers."""
    other, responsible, repo = shared  # the guard reads the responsible task from the links: the newest title's
    _first_review(ops, responsible, repo)
    _out(ops, how, responsible, other, repo)
    later = _now(ops) + LATER
    for at in (_now(ops) + 3 * SECOND, later, later + guard.REPEAT_AFTER):
        assert _guard(ops, at) == {"left": 1}
    assert _notices(ops) == []
    closed = "SELECT state = 'closed' FROM hub.task WHERE id = %s"
    assert ops.desk.rows(closed, responsible) == [(how == "closed",)]
    _off(ops, other)
    at = later if how == "closed" else _now(ops) + 3 * SECOND
    assert _guard(ops, at) == ({"start": 1} if how == "closed" else {"notice": 1})


def _out(ops: Ops, how: str, driving: str, taking: str, repo: str) -> None:
    """The task leaves the machine: a person or the setting ends its mode, or it is closed."""
    if how == "setting":
        ops.desk.execute("UPDATE hub.task_mode SET way = 'hub' WHERE task_id = %s", driving)
        _leave(ops, driving, "setting")
    else:
        _hand_over(ops, how, driving=driving, taking=taking, repo=repo)


def _close(ops: Ops, task: str) -> None:
    """A person closes the task, which signals `task.state`."""
    answer = ops.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert answer.status_code == 200, answer.text


def test_the_end_of_the_other_driving_task_tells_the_responsible_session(
    ops: Ops, shared: tuple[str, str, str], woken: list[tuple[str, float]]
) -> None:
    """Through the signal alone. Red on the old state: the closed task woke nobody, so the pull request had no leader
    until the guard's next pass."""
    other, responsible, repo = shared
    _at, job = _first_review(ops, responsible, repo)
    _off(ops, responsible)
    _pass(ops)
    assert _notices(ops) == []  # the hub drives it for the other task
    _fresh(woken)
    _close(ops, other)
    assert STEP in woken
    _pass(ops)
    _told(ops, job["session_id"])


@pytest.mark.parametrize("how", ["off", "closed"])
def test_the_other_task_drives_on_at_once(ops: Ops, shared: tuple[str, str, str], how: str) -> None:
    """The driving task leaves the mode or is closed: the note of it steps the other task in the mode, which goes on
    from the same job. Red on the old state: it waited for the next sweep."""
    other, driving, repo = shared
    _first_review(ops, driving, repo)
    given = _state(ops, driving).order
    assert given is not None
    noted.NOTED.take()
    if how == "off":
        _off(ops, driving)
    else:
        _close(ops, driving)
    _pass(ops)
    assert _state(ops, other).order == given
    assert _notices(ops) == []


def test_a_notice_that_waited_is_told_once_the_hub_stops_driving(
    ops: Ops, shared: tuple[str, str, str], published: MemoryPublisher
) -> None:
    """Ordered before the hub led the pull request for the other task: its device is told again. Red on the old state:
    the device asked only with its own interval."""
    other, responsible, repo = shared
    _first_review(ops, responsible, repo)
    _off(ops, other)
    _off(ops, responsible)
    _pass(ops)
    [notice] = _notices(ops)
    _mode_on(ops, other)
    assert _notices(ops) == []
    published.clear()
    _off(ops, other)
    _pass(ops)
    assert _hinted(published) == [ops.device.id]
    assert [item["id"] for item in _notices(ops)] == [notice["id"]]


def test_a_notice_waits_while_the_hub_drives_for_another_task(ops: Ops, shared: tuple[str, str, str]) -> None:
    """Ordered while nobody was in the mode, and not handed yet when the hub leads the pull request for the other."""
    other, responsible, repo = shared
    _first_review(ops, responsible, repo)
    _off(ops, other)
    _off(ops, responsible)
    assert _guard(ops, _now(ops) + 3 * SECOND) == {"notice": 1}
    [notice] = _notices(ops)
    _mode_on(ops, other)
    assert _notices(ops) == []
    _off(ops, other)
    assert [item["id"] for item in _notices(ops)] == [notice["id"]]


@pytest.mark.parametrize(
    ("own", "other", "guarded", "reviews"),
    [
        ("on", True, "left", 1),
        ("on", False, "left", 1),
        ("off", True, "left", 1),
        ("off", False, "notice", 2),  # a person's switch-off and on starts the machine over
        ("setting", True, "left", 1),
        ("setting", False, "notice", 1),
        ("closed", True, "left", 1),
        ("closed", False, "start", 1),
    ],
)
def test_exactly_one_leads_whatever_happens_to_the_responsible_task(
    ops: Ops, shared: tuple[str, str, str], own: str, guarded: str, reviews: int, *, other: bool
) -> None:
    """The responsible task stays in the mode, leaves it by a person or the setting, or is closed, with another task in
    the mode for the pull request or without one; then it comes back. The machine leads for one task or the guard does,
    never both and never nobody, and Review 1 is ordered once."""
    second, task, repo = shared
    if not other:
        _off(ops, second)
    now, job = _first_review(ops, task, repo)
    given = _state(ops, task).order
    if own != "on":
        _out(ops, own, task, second, repo)
    _sweep(ops, now + timedelta(minutes=1))
    taken = other and own != "on"
    assert _state(ops, second).order == (given if taken else None)
    assert _guard(ops, _now(ops) + LATER) == {guarded: 1}
    assert _ordered(ops) == 1
    if own == "off":
        _mode_on(ops, task)
    elif own == "setting":
        lead(ops.desk)
    elif own == "closed":
        _reopened(ops, task, repo)
    for minutes in (2, 3):
        _sweep(ops, now + timedelta(minutes=minutes))
    back = _state(ops, task).order
    assert back is not None
    assert (back.kind, str(back.id) == job["id"]) == ("review_1", reviews == 1)
    assert _state(ops, second).order is None
    assert _ordered(ops) == reviews
    assert _guard(ops, _now(ops) + 2 * LATER) == {"left": 1}


def _set_one(ops: Ops, repo: str, number: int, task: str) -> None:
    ops.desk.execute(
        "UPDATE hub.core_pull SET responsible_task = %s WHERE repo_id = %s AND number = %s", task, repo, number
    )


def _held(kind: str, *, delivered: bool) -> machine.State:
    at = datetime.fromisoformat("2026-12-31T08:00:00+00:00")
    order = machine.Order(
        id=UUID(uuid7()), kind=kind, head=HEAD, at=at, delivered_at=at if delivered else None, leads=True
    )
    return machine.State(
        step=kind, repo=REPO, number=NUMBER, head=HEAD, rounds=2, order=order, conflict_given=True, since=at
    )


@pytest.mark.parametrize(
    ("kind", "delivered", "kept", "rounds"),
    [
        (machine.REVIEW_1, True, True, 2),
        (machine.REVIEW_2, True, True, 2),
        (machine.CLOSING, True, True, 2),
        (machine.REVIEW_1, False, False, 2),
        (machine.FIX_REVIEW, True, False, 2),
        (machine.CONFLICT, True, False, 2),
        (machine.FIX_REVIEW, False, False, 1),  # no session got it, so it was no round
    ],
)
def test_what_the_machine_hands_over(kind: str, *, delivered: bool, kept: bool, rounds: int) -> None:
    state = _held(kind, delivered=delivered)
    now = datetime.fromisoformat("2026-12-31T09:00:00+00:00")
    after = machine.handed_over(state, now)
    if kept:
        assert after == state
    else:
        assert (after.step, after.order, after.conflict_given) == (machine.OBSERVE, None, False)
    assert (after.head, after.rounds) == (HEAD, rounds)
    assert machine.handed_over(after, now + SECOND) == after  # kept and taken over: decided twice, changed once


@pytest.mark.parametrize(
    ("kind", "delivered", "kept", "conflict"),
    [
        (machine.REVIEW_1, True, True, True),
        (machine.FIX_REVIEW, True, True, True),  # the same session may still work on it
        (machine.CONFLICT, True, True, True),
        (machine.REVIEW_1, False, False, True),  # the conflict had a job of its own before
        (machine.CONFLICT, False, False, False),  # no session got it: the head's conflict is to be ordered
    ],
)
def test_what_the_hub_goes_on_from(kind: str, *, delivered: bool, kept: bool, conflict: bool) -> None:
    """`store.resumed`: the task's own pull request, one kept beside it and a hand-back."""
    before, now = (datetime.fromisoformat(f"2026-12-31T0{hour}:00:00+00:00") for hour in (8, 9))
    state = _held(kind, delivered=delivered)
    stored, back = state.json(before), {"step": "handed_back", "order": None}
    key = store.key_of(REPO, NUMBER + 1)
    after = store.resumed({**stored, store.OTHERS: {key: stored, "link:1:tag": back}}, now)
    others = after.pop(store.OTHERS)
    assert others == {key: after, "link:1:tag": back}
    assert after["at"] == stored["at"]  # it never looks newer than what another task did since
    assert (after == stored) is kept
    found = machine.State.of(after)
    assert (found.order == (state.order if kept else None), found.conflict_given) == (True, conflict)
    assert store.resumed({}, now) == {}


def test_a_state_that_cannot_be_read_stops_no_mode() -> None:
    """`store.resumed`: it stays as it is stored, the other one goes on, and the failures are counted anew."""
    now = datetime.fromisoformat("2026-12-31T09:00:00+00:00")
    good, key = _held(machine.REVIEW_1, delivered=True).json(now), store.key_of(REPO, NUMBER + 1)
    broken = {name: value for name, value in good.items() if name != "since"}
    stored = {**broken, store.OTHERS: {key: good}}
    assert store.resumed({**stored, failing.FAILED: {key: {"count": 1}}}, now) == stored


SWITCHED = datetime.fromisoformat("2026-12-31T08:00:00+00:00")
WAITS = {"wait_reason": machine.CHECKS_PENDING}
UNGIVEN = _held(machine.REVIEW_1, delivered=False).json(SWITCHED)["order"]
BROKEN, BROKEN_HEAD = NUMBER + 2, "e" * 40
"""The pull request whose kept state is malformed, beside `NUMBER` and `NUMBER + 1`, whose states are whole."""


def _checking(number: int, head: str) -> dict[str, Any]:
    """The kept state of a pull request that waits for its checks."""
    state = machine.State(step=machine.CHECKS, repo=REPO, number=number, head=head, since=SWITCHED)
    return {**state.json(SWITCHED), **WAITS}


def _keep(ops: Ops, fields: dict[str, Any], *, own: bool) -> str:
    """A task in the mode with three open pull requests, whose kept states are written to its row: the one with the
    malformed `fields` is the task's `own` newest or stands among the others."""
    task, _session_id = _on(ops)
    repo = _pull(ops, task)
    _another(ops, task, repo, NUMBER + 1, NEXT_HEAD)
    _another(ops, task, repo, BROKEN, BROKEN_HEAD)
    broken = {**_checking(BROKEN, BROKEN_HEAD), **fields}
    first, second = _checking(NUMBER, HEAD), _checking(NUMBER + 1, NEXT_HEAD)
    beside = {store.key_of(REPO, NUMBER): first}
    beside |= {store.key_of(REPO, NUMBER + 1): second} if own else {store.key_of(REPO, BROKEN): broken}
    state = {**(broken if own else second), store.OTHERS: beside}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)
    return task


def _expected(row: dict[str, Any], *, own: bool, broken: bool, heads: bool) -> list[dict[str, Any]]:
    """The rows of `_keep`'s pull requests in their order, `row` with the head of each (`heads`) and the number of each
    but the task's newest; the one of the malformed state only when `broken`."""
    kept = [(NUMBER, HEAD), (NUMBER + 1, NEXT_HEAD), (BROKEN, BROKEN_HEAD)]
    newest = kept.pop(2 if own else 1)
    return [
        {**row, **({"head": head} if heads else {}), **({} if number == newest[0] else {"number": number})}
        for number, head in [newest, *kept]
        if broken or number != BROKEN
    ]


def _off_and_on(ops: Ops, task: str, *, own: bool, ended: bool, waits: bool) -> None:
    """The hub ends the mode and a person switches it on: both hold, every whole state has its row of the end and of its
    wait, and the malformed one those the audit takes."""
    _hub_ends(ops, task, modes.CHOOSER_LEFT)
    assert _reason(ops, task)[:3] == ("off", "web", modes.CHOOSER_LEFT)
    row = {"mode": store.MODE, "step": machine.OBSERVE}
    assert [detail for _actor, detail in _ends(ops)] == _expected(row, own=own, broken=ended, heads=True)
    before = len(audit_rows(ops.desk, "task.mode_driver"))
    _mode_on(ops, task)
    assert _modes(ops, task) == [("coordinator", "on", "web")]
    row = {"mode": store.MODE, "step": machine.CHECKS, "reason": machine.CHECKS_PENDING}
    added = [item[3] for item in audit_rows(ops.desk, "task.mode_driver")[before:]]
    assert added == _expected(row, own=own, broken=waits, heads=False)


NO_PULL: list[dict[str, Any]] = [
    *({"number": value} for value in (2**53, 10**400, 0, -1, 1.5, True, "7", None, [7])),
    *({"head": value} for value in (["x"], {"a": 1}, 7, True, None, "E" * 40, "e" * 41, "no\u00b7sha")),
    *({"repo": value} for value in (["x"], {"a": 1}, 7, True)),
]
"""Fields by which no row can name the pull request: it has no row at all."""
NO_WAIT: list[dict[str, Any]] = [
    *({"step": value} for value in ({"a": 1}, ["x"], 7, True, None, "No step", "s" * 33)),
    *({"wait_reason": value} for value in ("reason_of_a_newer_hub", "r" * 300, ["x"], {"a": 1}, 7, True)),
    *({"wait_code": value} for value in ("No code", "c" * 33, ["x"], {"a": 1}, 7, True)),
    *({"wait_read": {"read_status": value}} for value in (99, 2**53, True, "200")),
    *({"wait_read": value} for value in ({"read_remaining": 2**53}, {"read_at": "today"}, {"of_a_newer_hub": 1})),
]
"""Fields that only the row of the wait takes: the one of the end stays."""
NO_COUNT: list[dict[str, Any]] = [
    {"rounds": "3", "order": UNGIVEN},
    {"rounds": ["3"], "total": 3, "order": UNGIVEN},
    {"rounds": None, "total": 3, "order": UNGIVEN},
]
"""Rounds nobody can count back when the job no session got is withdrawn; no row names them."""


def _named(fields: dict[str, Any]) -> str:
    return " ".join(f"{name}={str(value)[:24]}" for name, value in fields.items())


@pytest.mark.parametrize("own", [True, False], ids=["the newest", "beside"])
@pytest.mark.parametrize(
    ("fields", "ended", "waits"),
    [
        pytest.param({}, True, True, id="whole"),
        *(pytest.param(fields, False, False, id=_named(fields)) for fields in NO_PULL),
        *(pytest.param(fields, True, False, id=_named(fields)) for fields in NO_WAIT),
        *(pytest.param(fields, True, False, id=_named(fields)) for fields in NO_COUNT),
    ],
)
def test_a_malformed_kept_state_undoes_no_switch_and_hides_no_other_row(
    ops: Ops, fields: dict[str, Any], *, own: bool, ended: bool, waits: bool
) -> None:
    """Red before: the audit refused a row such a state gave, or the state raised where it was compared or counted, so
    the whole switch was undone."""
    _off_and_on(ops, _keep(ops, fields, own=own), own=own, ended=ended, waits=waits)


@pytest.mark.parametrize("fields", NO_COUNT, ids=_named)
def test_a_job_no_session_got_ends_although_its_round_cannot_be_counted_back(fields: dict[str, Any]) -> None:
    """`store.resumed`: red before, the job stayed on offer as it was ordered before the end. A delivered one stays."""
    stored, key = {**_checking(BROKEN, BROKEN_HEAD), **fields}, store.key_of(REPO, BROKEN)
    after = store.resumed({**stored, store.OTHERS: {key: stored}}, SWITCHED)
    assert after.pop(store.OTHERS) == {key: after}
    assert after == {**stored, "step": machine.OBSERVE, "order": None, "wait_reason": None}
    given = {**stored, "order": {**UNGIVEN, "delivered_at": format_time(SWITCHED)}}
    assert store.resumed(given, SWITCHED) == given


DEEP = "[" * 5000 + "]" * 5000


@pytest.mark.parametrize("own", [True, False], ids=["the newest", "beside"])
@pytest.mark.parametrize(
    "value",
    ["1e5000", "1" + "0" * 400 + ".5", DEEP],
    ids=["too many digits", "no finite fraction", "too deep"],
)
def test_a_value_python_cannot_read_or_keep_undoes_no_switch(ops: Ops, value: str, *, own: bool) -> None:
    """Red before: `jsonb` takes all three, but reading the first and the last one failed, and the second one came back
    as infinity, which the database refuses."""
    task = _keep(ops, {}, own=own)
    path = ["rounds"] if own else [store.OTHERS, store.key_of(REPO, BROKEN), "rounds"]
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, %s::text[], %s::jsonb) WHERE task_id = %s",
        path,
        value,
        task,
    )
    _off_and_on(ops, task, own=own, ended=False, waits=False)


def test_only_what_lies_too_deep_is_left_out() -> None:
    """`store.stored_of`: brackets and quotes inside a text are none, and what stands beside a deep value stays."""
    deepest: Any = None
    for _level in range(store._DEEPEST - 1):
        deepest = [deepest]
    state = {"text": 'a "[{\\" ]}', "deepest": deepest, "after": {"a": [1, 2.5, None, True]}}
    text = json.dumps(state)
    assert store.stored_of(text) == state
    assert store.stored_of(f'{{"deep": {DEEP}, {text[1:]}') == {**store.stored_of(f'{{"deep": {DEEP}}}'), **state}
    assert store.stored_of(f'{{"deep": [1, [{"[" * 60}{"]" * 60}, 2]]}}')["deep"][0] == 1
    assert store.stored_of(f'{{"deep": [1, [{"[" * 60}{"]" * 60}, 2]]}}')["deep"][1][1] == 2


@pytest.mark.parametrize("others", ["no object", ["a", "list"], 7, {"a": "no state"}, {"b": None}])
def test_malformed_others_stop_no_start_and_hide_no_wait(ops: Ops, others: object) -> None:
    """The switch-on beside `test_malformed_others_stop_no_end_and_hide_no_other_row`."""
    task, _session_id = _on(ops)
    _pull(ops, task)
    state = {**_checking(NUMBER, HEAD), store.OTHERS: others}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)
    _hub_ends(ops, task, modes.CHOOSER_LEFT)
    before = len(audit_rows(ops.desk, "task.mode_driver"))
    _mode_on(ops, task)
    added = [item[3] for item in audit_rows(ops.desk, "task.mode_driver")[before:]]
    assert added == [{"mode": store.MODE, "step": machine.CHECKS, "reason": machine.CHECKS_PENDING}]
    assert _driver(ops, task) == _checking(NUMBER, HEAD)


def test_the_newest_state_of_a_pull_request_counts() -> None:
    """`store._of_other` and `store._kept_as`, for a pull request beside the task's newest."""
    early, late, now = (datetime.fromisoformat(f"2026-12-31T{hour:02d}:00:00+00:00") for hour in (8, 9, 10))
    key, head = store.key_of(REPO, NUMBER), SimpleNamespace(repo=REPO, number=NUMBER, head=HEAD)
    first, second = _held(machine.REVIEW_1, delivered=True), _held(machine.REVIEW_2, delivered=True)
    found: Any = head
    old, new = {key: first.json(early)}, {key: second.json(late)}
    assert store._of_other(found, old, new, now) == (second, True, True)
    assert store._of_other(found, new, old, now) == (second, True, False)
    assert store._of_other(found, old, old, now) == (first, True, False)  # as old: the task's own
    assert store._of_other(found, {}, old, now) == (first, True, True)
    assert store._of_other(found, {}, {}, now) == (machine.State(), False, False)
    found = SimpleNamespace(repo=REPO, number=NUMBER, head=NEXT_HEAD)
    assert store._of_other(found, old, new, now) == (first, True, False)  # a state of another head
    taken = store.Decision(key, {}, second, second, taken=True)
    assert store._kept_as(taken, old, now) == second.json(now)
    assert store._kept_as(store.Decision(key, {}, first, first), old, now) == old[key]
    waits = store.Decision(key, {}, first, second, at=format_time(early))
    assert store._kept_as(waits, old, now) == {**second.json(now), "at": format_time(early)}
