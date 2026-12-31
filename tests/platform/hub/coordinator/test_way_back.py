"""U-HUB-coordinator: the way back when the hub stops leading, and a pull request whose task changes (ADR-1417, addendum
"The way back"; `agent_hub.coordinator.withdraw`, `store._taken_over`, `machine.handed_over`, and the guard of ADR-1517,
`agent_hub.openpulls.store`, "Left by the hub"), against a real PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY
from uuid import UUID

import pytest

from agent_hub.coordinator import machine, routes, store, withdraw
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.modes import routes as mode_routes
from agent_hub.modes import store as modes
from agent_hub.notices import pull as pull_notice
from agent_hub.openpulls import SWEEP_JOB
from agent_hub.openpulls import jobs as guard_jobs
from agent_hub.openpulls import store as guard
from agent_hub.sessions.effects import Effects
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _driver,
    _ended,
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


@pytest.fixture(autouse=True)
def _first_pass() -> None:
    """The guard starts at the first pull request (the position is the process's own)."""
    guard_jobs._after[0] = guard.FIRST


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """The jobs the setting's route, the mode's route and the withdrawal wake, with their delay."""
    found: list[tuple[str, float]] = []
    for module in (routes, mode_routes, withdraw):
        monkeypatch.setattr(module, "wake", lambda name, after=0.0: found.append((name, after)))
    return found


def _context(ops: Ops, now: datetime | None = None) -> Any:
    hub = ops.hub.app.state.hub
    return SimpleNamespace(pool=ops.hub.pool, clock=hub.clock if now is None else lambda: now, config=hub.config)


def _withdraw(ops: Ops) -> int:
    return withdraw.run(_context(ops))


def _guard(ops: Ops, now: datetime) -> dict[str, int]:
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
    assert _withdraw(ops) == 1
    assert _reason(ops, led) == ("off", "hub", "hub_leads_off", None)
    assert _modes(ops, chosen) == [("coordinator", "on", "web")]
    assert _modes(ops, elsewhere) == [("coordinator", "on", "hub")]
    assert woken == [(SWEEP_JOB, 0.0)]  # the guard answers for the task's pull request at once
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
    assert woken == [(SWEEP_JOB, 0.0), (withdraw.JOB, withdraw.RETRY_SECONDS)]
    assert f"coordinator.withdraw task={broken} failed" in caplog.text
    assert _withdraw(ops) == 2


def test_a_setting_that_is_on_again_under_the_task_s_row_withdraws_nothing(ops: Ops) -> None:
    task, _session_id = ops.session()
    _pull(ops, task)
    lead(ops.desk)
    assert _enrol(ops) == 1
    assert withdraw._switch_off(_context(ops), UUID(task), Effects()) is False
    assert _modes(ops, task) == [("coordinator", "on", "hub")]


def test_the_switches_wake_the_jobs_that_follow_them(ops: Ops, woken: list[tuple[str, float]]) -> None:
    """Red on the old state: the setting off woke nothing, since nothing followed it."""
    assert _put(ops, True)[0] == 200
    assert woken == []
    assert _put(ops, False, actor=ops.scene.writer)[0] == 403
    assert woken == []  # refused: nothing changed
    assert _put(ops, False)[0] == 200
    assert _put(ops, False)[0] == 200  # whoever repeats the way back gets it at once
    assert woken == [(withdraw.JOB, 0.0)] * 2
    woken.clear()
    task, _session_id = _on(ops)
    _off(ops, task)
    assert woken == [(SWEEP_JOB, 0.0)]
    _off(ops, task)
    assert len(woken) == 1  # off already
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/test", json={}).status_code == 200
    assert ops.scene.writer.browser.delete(f"/v1/tasks/{task}/modes/test").status_code == 200
    assert len(woken) == 1  # another mode leads no pull request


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


def test_a_task_the_hub_never_led_waits_as_before(ops: Ops) -> None:
    """The mode on and off before the machine saw the pull request: nothing was left, so the guard's ten minutes hold."""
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
    ordered = [row for row in audit_rows(ops.desk, "task.mode_driver") if row[3].get("job") == "review_1"]
    assert len(ordered) == 1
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
